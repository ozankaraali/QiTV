"""AI captions' downloads, files and tier choice (services/captions/models.py, download.py,
tier.py), against a local HTTP server and temporary folders only."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
import hashlib
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any, Callable, Optional
import unittest
from unittest import mock
import zipfile

from PySide6.QtWidgets import QApplication

from services.captions import download, models, parakeet_chain, tier
from services.captions.download import CANCELLED, CaptionsDownload
from services.captions.models import Download, RemoteFile, Tier
from services.live.server import ThreadingLoopbackHTTPServer
from services.vlc_profile import DEFAULT_USER_AGENT

# 2.13.2: the translation model's graph with the lm head on the last position only
# (scripts/edit_translation_graph.py), and 2.10's, which an install from before it has
NEW_GRAPH_REVISION = "9ce2d29ea7a806c86200b0c2c1eb6cd93a5585e5"
NEW_GRAPH_SHA256 = "40285a45ea7569cbce83217e79d51f3a5c75afb1fac8bcc0ed2193d5f3b32a5f"
OLD_GRAPH_SHA256 = "e8652dbcd810fb2026255996547c64a2e872f32dcdc290f2f478e3806a4eae30"
OLD_GRAPH_SIZE = 295402
DATA_SHA256 = "48ed68e06bc41cd138e7bc5d513b33c1461d735e1dcd5a50d58d057d0eaa6f3d"
GRAPH_KEY = "qitv-mt-milmmt-46-1b/model.onnx"  # its name in verified.json


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def blob(size: int, seed: int = 1) -> bytes:
    """Bytes that differ along the file (a resumed file in the wrong place shows)."""
    out = bytearray()
    counter = 0
    while len(out) < size:
        out += hashlib.sha256(f"{seed}:{counter}".encode()).digest()
        counter += 1
    return bytes(out[:size])


class Route:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.cut_first: Optional[int] = None  # the first answer stops after this many bytes
        self.ignore_range = False
        self.pace_s = 0.0  # a pause between 64 KB pieces


class FileServer:
    """Serves files with Range answers, and records what was asked."""

    def __init__(self) -> None:
        self.routes: dict[str, Route] = {}
        self.requests: list[tuple[str, dict[str, str]]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: Any) -> None:
                pass

            def do_GET(self) -> None:
                owner.requests.append((self.path, dict(self.headers)))
                route = owner.routes.get(self.path)
                if route is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                owner.answer(self, route)

        self.server = ThreadingLoopbackHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self.thread.start()

    @staticmethod
    def answer(handler: BaseHTTPRequestHandler, route: Route) -> None:
        body = route.body
        start = 0
        asked = handler.headers.get("Range", "")
        if asked.startswith("bytes=") and not route.ignore_range:
            start = int(asked[6:].split("-", 1)[0])
            if start >= len(body):
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{len(body)}")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            handler.send_response(206)
            handler.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
        else:
            handler.send_response(200)
        handler.send_header("Content-Length", str(len(body) - start))
        handler.send_header("Accept-Ranges", "bytes")
        handler.end_headers()
        rest = body[start:]
        if route.cut_first is not None:  # then the connection closes
            rest = rest[: route.cut_first]
            route.cut_first = None
            handler.close_connection = True
        try:
            for at in range(0, len(rest), 65536):
                handler.wfile.write(rest[at : at + 65536])
                if route.pace_s:
                    handler.wfile.flush()
                    time.sleep(route.pace_s)
        except OSError:  # the client went away (a cancel)
            handler.close_connection = True

    def add(self, path: str, body: bytes) -> Route:
        self.routes[path] = Route(body)
        return self.routes[path]

    def ranges(self, path: str) -> list[Optional[str]]:
        return [headers.get("Range") for asked, headers in self.requests if asked == path]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)


def tar_bz2(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:bz2") as tar:
        folders = sorted({str(PurePosixPath(name).parent) for name in files})
        for folder in folders:
            info = tarfile.TarInfo(folder)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            tar.addfile(info)
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("top/escape")
        link.type = tarfile.SYMTYPE
        link.linkname = "../../outside"
        tar.addfile(link)
    return out.getvalue()


def wheel(files: dict[str, tuple[bytes, int]]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, (data, mode) in files.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (0o100000 | mode) << 16
            zf.writestr(info, data)
    return out.getvalue()


class _Recorder:
    def __init__(self, job: CaptionsDownload) -> None:
        self.progress: list[tuple[int, int]] = []
        self.preparing = 0
        self.finished = 0
        self.failed: list[str] = []
        job.progress.connect(lambda done, total: self.progress.append((done, total)))
        job.preparing.connect(self._prepared)
        job.finished.connect(self._finished)
        job.failed.connect(self.failed.append)

    def _prepared(self) -> None:
        self.preparing += 1

    def _finished(self) -> None:
        self.finished += 1

    def ended(self) -> bool:
        return bool(self.finished or self.failed)


class DownloadTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.server = FileServer()
        self.addCleanup(self.server.close)
        folder = tempfile.TemporaryDirectory(prefix="qitv-captions-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "ai-captions"
        patch = mock.patch.object(download, "RETRY_WAIT_S", (0.0,))
        patch.start()
        self.addCleanup(patch.stop)

    def wait_until(self, done: Callable[[], bool], timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while not done():
            if time.monotonic() > deadline:
                self.fail("timed out")
            self.app.processEvents()
            time.sleep(0.005)
        for _ in range(3):
            self.app.processEvents()

    def remote(self, path: str, body: bytes, **fields: Any) -> RemoteFile:
        self.server.add("/" + path, body)
        return RemoteFile(f"{self.server.url}/{path}", path, len(body), sha(body), **fields)

    def run_plan(
        self, downloads: list[Download], fails: bool = False
    ) -> tuple[CaptionsDownload, _Recorder]:
        """Download `downloads`; `fails`: the failure is logged as a warning."""
        job = CaptionsDownload(root=self.root, plan=lambda _tier: downloads)
        seen = _Recorder(job)
        with self.assertLogs("services.captions", "WARNING") if fails else nullcontext():
            self.assertTrue(job.start("small"))
            self.wait_until(seen.ended)
        self.assertFalse(job.running())
        self.assertEqual(bool(seen.failed), fails)
        return job, seen


class TransferTests(DownloadTestCase):
    def test_a_dropped_transfer_resumes_with_a_range(self):
        body = blob(700_000)
        file = self.remote("model.onnx", body)
        self.server.routes["/model.onnx"].cut_first = 300_000
        _job, seen = self.run_plan([Download(self.root, file)])
        self.assertEqual(seen.failed, [])
        self.assertEqual(seen.finished, 1)
        self.assertEqual((self.root / "model.onnx").read_bytes(), body)
        self.assertFalse((self.root / "model.onnx.part").exists())
        # From what was written whole (requests drops a piece cut short: 256 KB here).
        first, again = self.server.ranges("/model.onnx")
        self.assertIsNone(first)
        assert again is not None
        resumed_at = int(again.removeprefix("bytes=").removesuffix("-"))
        self.assertTrue(0 < resumed_at <= 300_000, again)
        self.assertEqual(models.read_verified(self.root), {"model.onnx": sha(body)})
        self.assertEqual(seen.progress[-1], (len(body), len(body)))

    def test_a_part_left_by_an_earlier_run_resumes(self):
        body = blob(200_000, seed=2)
        file = self.remote("vad.onnx", body)
        self.root.mkdir(parents=True)
        (self.root / "vad.onnx.part").write_bytes(body[:12345])
        _job, seen = self.run_plan([Download(self.root, file)])
        self.assertEqual(seen.finished, 1)
        self.assertEqual(self.server.ranges("/vad.onnx"), ["bytes=12345-"])
        self.assertEqual((self.root / "vad.onnx").read_bytes(), body)

    def test_a_server_that_ignores_the_range_sends_it_all_again(self):
        body = blob(150_000, seed=3)
        file = self.remote("a.bin", body)
        self.server.routes["/a.bin"].ignore_range = True
        self.root.mkdir(parents=True)
        (self.root / "a.bin.part").write_bytes(body[:5000])
        _job, seen = self.run_plan([Download(self.root, file)])
        self.assertEqual(seen.finished, 1)
        self.assertEqual((self.root / "a.bin").read_bytes(), body)

    def test_a_sha256_mismatch_fails_and_removes_the_file(self):
        body = blob(100_000, seed=4)
        file = replace(self.remote("bad.onnx", body), sha256=sha(b"something else"))
        _job, seen = self.run_plan([Download(self.root, file)], fails=True)
        self.assertEqual(seen.finished, 0)
        self.assertEqual(len(seen.failed), 1)
        self.assertIn("sha256", seen.failed[0])
        self.assertNotEqual(seen.failed[0], CANCELLED)
        self.assertFalse((self.root / "bad.onnx").exists())
        self.assertFalse((self.root / "bad.onnx.part").exists())
        self.assertEqual(models.read_verified(self.root), {})

    def test_a_file_larger_than_pinned_fails_and_is_removed(self):
        body = blob(90_000, seed=5)
        file = replace(self.remote("long.bin", body), size=80_000)
        _job, seen = self.run_plan([Download(self.root, file)], fails=True)
        self.assertEqual(len(seen.failed), 1)
        self.assertFalse((self.root / "long.bin.part").exists())

    def test_a_missing_file_fails(self):
        file = RemoteFile(f"{self.server.url}/gone.onnx", "gone.onnx", 10, sha(b"x"))
        _job, seen = self.run_plan([Download(self.root, file)], fails=True)
        self.assertEqual(len(seen.failed), 1)
        self.assertIn("404", seen.failed[0])

    def test_cancel_keeps_the_part_and_the_next_start_resumes_it(self):
        body = blob(4_000_000, seed=6)
        file = self.remote("big.onnx", body)
        route = self.server.routes["/big.onnx"]
        route.pace_s = 0.01
        job = CaptionsDownload(root=self.root, plan=lambda _tier: [Download(self.root, file)])
        seen = _Recorder(job)
        self.assertTrue(job.start("small"))
        self.assertFalse(job.start("small"))  # one download at a time
        self.wait_until(lambda: bool(seen.progress) and seen.progress[-1][0] >= 600_000)
        job.cancel()
        self.wait_until(seen.ended)
        self.assertEqual(seen.failed, [CANCELLED])
        part = self.root / "big.onnx.part"
        kept = part.stat().st_size
        self.assertTrue(0 < kept < len(body))
        self.assertEqual(part.read_bytes(), body[:kept])
        self.assertFalse((self.root / "big.onnx").exists())

        route.pace_s = 0.0
        self.assertTrue(job.start("small"))
        self.wait_until(lambda: seen.finished == 1)
        self.assertEqual(self.server.ranges("/big.onnx")[-1], f"bytes={kept}-")
        self.assertEqual((self.root / "big.onnx").read_bytes(), body)

    def test_progress_comes_at_most_every_half_megabyte_and_ends_at_the_total(self):
        first = self.remote("one.bin", blob(1_500_000, seed=7))
        second = self.remote("two.bin", blob(1_100_000, seed=8))
        _job, seen = self.run_plan([Download(self.root, first), Download(self.root, second)])
        total = first.size + second.size
        self.assertEqual(seen.finished, 1)
        self.assertTrue(all(reported_total == total for _done, reported_total in seen.progress))
        self.assertEqual(seen.progress[-1], (total, total))
        self.assertLessEqual(len(seen.progress), total // download.PROGRESS_STEP + 4)
        dones = [done for done, _total in seen.progress]
        self.assertEqual(dones, sorted(dones))

    def test_a_size_past_two_gigabytes_reaches_the_gui(self):
        job = CaptionsDownload(root=self.root)
        seen = _Recorder(job)
        job.progress.emit(2_500_000_000, 2_404_230_105 + 30_000_000)
        self.assertEqual(seen.progress, [(2_500_000_000, 2_434_230_105)])

    def test_the_requests_carry_the_app_s_generic_user_agent_only(self):
        file = self.remote("ua.bin", blob(1000))
        self.run_plan([Download(self.root, file)])
        headers = self.server.requests[0][1]
        self.assertEqual(headers.get("User-Agent"), DEFAULT_USER_AGENT)
        self.assertFalse({"Cookie", "Authorization", "Referer"} & set(headers))

    def test_not_enough_disk_space_fails_before_downloading(self):
        file = self.remote("huge.bin", blob(1000))
        usage = mock.Mock(free=1000)
        with mock.patch.object(download.shutil, "disk_usage", return_value=usage):
            _job, seen = self.run_plan([Download(self.root, file)], fails=True)
        self.assertEqual(len(seen.failed), 1)
        self.assertEqual(self.server.requests, [])


class ExtractionTests(DownloadTestCase):
    def test_a_tar_bz2_unpacks_without_its_top_folder_and_samples(self):
        files = {
            "top/conv_frontend.onnx": blob(3000, seed=9),
            "top/tokenizer/vocab.json": b'{"a": 1}',
            "top/test_wavs/sample.wav": blob(500, seed=10),
        }
        archive = self.remote("model.tar.bz2", tar_bz2(files), extract=models.EXTRACT_TAR_BZ2)
        folder = self.root / "qwen3-asr-0.6b"
        contents = (("conv_frontend.onnx", 3000), ("tokenizer/vocab.json", 8))
        _job, seen = self.run_plan([Download(folder, archive, contents)])
        self.assertEqual(seen.failed, [])
        self.assertEqual(seen.preparing, 1)
        self.assertEqual(
            (folder / "conv_frontend.onnx").read_bytes(), files["top/conv_frontend.onnx"]
        )
        self.assertEqual((folder / "tokenizer" / "vocab.json").read_bytes(), b'{"a": 1}')
        self.assertFalse((folder / "test_wavs").exists())
        self.assertFalse((folder / "escape").exists())  # a link is not unpacked
        self.assertFalse((folder / "model.tar.bz2").exists())  # the archive goes once unpacked
        self.assertEqual(
            models.read_verified(self.root), {"qwen3-asr-0.6b/model.tar.bz2": archive.sha256}
        )

    def big_archive(self, size: int = 1_500_000) -> tuple[Path, bytes]:
        """An archive of one file that bzip2 can't shrink (as a model's weights), on disk."""
        body = blob(size, seed=11)
        archive = self.root / "big.tar.bz2"
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(tar_bz2({"top/decoder.int8.onnx": body}))
        return archive, body

    def test_a_tar_bz2_is_read_a_large_block_at_a_time(self):
        # 2.17.1: at tarfile's own 10 KB a read the 880 MB archive took some 230,000 turns
        # with the GUI thread (each one up to 5 ms while it runs Python): minutes for 30 s
        archive, body = self.big_archive()
        size = archive.stat().st_size
        seen: list[tuple[int, int]] = []
        with mock.patch.object(download, "UNPACK_BLOCK", 256 * 1024):
            download.extract_tar_bz2(
                archive, self.root / "out", progress=lambda done, total: seen.append((done, total))
            )
        self.assertEqual((self.root / "out" / "decoder.int8.onnx").read_bytes(), body)
        self.assertEqual(seen[-1], (size, size))
        self.assertEqual([done for done, _total in seen], sorted(done for done, _total in seen))
        self.assertLessEqual(len(seen), size // (256 * 1024) + 2)  # a block a read, no smaller

    def test_cancel_stops_the_unpacking_within_a_file(self):
        # 2.17.1: cancel() was only seen between two files, and the 0.6B's decoder is 756 MB
        archive, _body = self.big_archive()
        size = archive.stat().st_size
        seen: list[int] = []
        with mock.patch.object(download, "UNPACK_BLOCK", 64 * 1024):
            with self.assertRaises(download.Cancelled):
                download.extract_tar_bz2(
                    archive,
                    self.root / "out",
                    cancelled=lambda: bool(seen) and seen[-1] >= 300_000,
                    progress=lambda done, _total: seen.append(done),
                )
        self.assertLess(seen[-1], size // 2)  # stopped there, not at the file's end

    def test_a_cancel_while_unpacking_keeps_the_archive_for_the_next_start(self):
        archive, body = self.big_archive()
        data = archive.read_bytes()
        archive.unlink()
        file = self.remote("model.tar.bz2", data, extract=models.EXTRACT_TAR_BZ2)
        folder = self.root / "qwen3-asr-0.6b"
        plan = [Download(folder, file, (("decoder.int8.onnx", len(body)),))]
        job = CaptionsDownload(root=self.root, plan=lambda _tier: plan)
        seen = _Recorder(job)
        unpack = download.extract_tar_bz2

        def cancelled_two_blocks_in(archive, folder, cancelled, **_more):
            blocks: list[int] = []

            def progress(done: int, _total: int) -> None:
                blocks.append(done)
                if len(blocks) == 2:
                    job.cancel()

            unpack(archive, folder, cancelled, progress=progress)

        with (
            mock.patch.object(download, "UNPACK_BLOCK", 64 * 1024),
            mock.patch.object(download, "extract_tar_bz2", cancelled_two_blocks_in),
        ):
            self.assertTrue(job.start("small"))
            self.wait_until(seen.ended)
        self.assertEqual(seen.failed, [CANCELLED])
        self.assertTrue((folder / "model.tar.bz2").is_file())  # unpacked again, not downloaded
        self.assertEqual(models.read_verified(self.root), {})

        requests = len(self.server.requests)
        self.assertTrue(job.start("small"))
        self.wait_until(lambda: seen.finished == 1)
        self.assertEqual(len(self.server.requests), requests)
        self.assertEqual((folder / "decoder.int8.onnx").read_bytes(), body)

    def test_an_archive_without_the_expected_files_fails(self):
        archive = self.remote(
            "other.tar.bz2", tar_bz2({"top/x.onnx": b"x"}), extract=models.EXTRACT_TAR_BZ2
        )
        folder = self.root / "tier"
        _job, seen = self.run_plan(
            [Download(folder, archive, (("encoder.int8.onnx", 5),))], fails=True
        )
        self.assertEqual(len(seen.failed), 1)
        self.assertEqual(models.read_verified(self.root), {})

    def test_a_wheel_unpacks_as_pip_lays_out_site_packages(self):
        data = wheel(
            {
                "sherpa_onnx/__init__.py": (b"VALUE = 1\n", 0o644),
                "sherpa_onnx/lib/_native.so": (b"\x7fELF", 0o755),
                "sherpa_onnx-2.0.1.dist-info/RECORD": (b"", 0o644),
                "sherpa_onnx_core-2.0.1.data/data/Scripts/native.dll": (b"dll", 0o644),
                "sherpa_onnx_core-2.0.1.data/platlib/extra.py": (b"", 0o644),
                "../escape.txt": (b"no", 0o644),
            }
        )
        runtime = self.root / "runtime-2.0.1-cp314"
        file = self.remote("sherpa.whl", data, extract=models.EXTRACT_WHEEL)
        _job, seen = self.run_plan([Download(runtime, file, (("sherpa_onnx/__init__.py", None),))])
        self.assertEqual(seen.failed, [])
        self.assertEqual((runtime / "sherpa_onnx" / "__init__.py").read_bytes(), b"VALUE = 1\n")
        self.assertTrue((runtime / "sherpa_onnx" / "lib" / "_native.so").is_file())
        self.assertTrue((runtime / "sherpa_onnx-2.0.1.dist-info" / "RECORD").is_file())
        self.assertTrue((runtime / "extra.py").is_file())
        self.assertFalse((runtime / "sherpa_onnx_core-2.0.1.data").exists())
        self.assertFalse((self.root / "escape.txt").exists())
        self.assertFalse((runtime / "sherpa.whl").exists())
        if sys.platform != "win32":
            mode = (runtime / "sherpa_onnx" / "lib" / "_native.so").stat().st_mode
            self.assertTrue(mode & 0o100)

    def test_an_archive_that_arrived_before_is_checked_and_unpacked_without_a_request(self):
        data = wheel({"pkg/__init__.py": (b"", 0o644)})
        file = self.remote("pkg.whl", data, extract=models.EXTRACT_WHEEL)
        runtime = self.root / "runtime"
        runtime.mkdir(parents=True)
        (runtime / "pkg.whl").write_bytes(data)
        _job, seen = self.run_plan([Download(runtime, file, (("pkg/__init__.py", None),))])
        self.assertEqual(seen.failed, [])
        self.assertEqual(self.server.requests, [])
        self.assertTrue((runtime / "pkg" / "__init__.py").is_file())


class InstalledTierTests(DownloadTestCase):
    """A whole tier through models.missing(): runtime wheels, the VAD, the model."""

    def setUp(self) -> None:
        super().setUp()
        self.model = {
            "top/conv_frontend.onnx": blob(1000, seed=11),
            "top/encoder.int8.onnx": blob(2000, seed=12),
            "top/decoder.int8.onnx": blob(3000, seed=13),
            "top/tokenizer/vocab.json": b"{}",
        }
        archive = self.remote("model.tar.bz2", tar_bz2(self.model), extract=models.EXTRACT_TAR_BZ2)
        contents = tuple(
            (name.removeprefix("top/"), len(data)) for name, data in self.model.items()
        )
        tiny = Tier("small", "qwen3-asr-0.6b", (archive,), contents, "0.6B")
        main = self.remote(
            "main.whl",
            wheel({"sherpa_onnx/__init__.py": (b"", 0o644)}),
            extract=models.EXTRACT_WHEEL,
        )
        core = self.remote(
            "core.whl",
            wheel({"sherpa_onnx/lib/libcore.so": (b"lib", 0o755)}),
            extract=models.EXTRACT_WHEEL,
        )
        vad = self.remote("silero_vad.onnx", blob(400, seed=14))
        turkish = (self.remote("tokens.txt", blob(300, seed=15)),)
        # 2.17.7: the Turkish spelling model, which the Turkish model's download brings last
        self.spelling_bodies = {
            "model.int8.onnx": blob(500, seed=18),
            "vocab.txt": blob(120, seed=19),
            "keep.txt": blob(60, seed=20),
        }
        self.spelling = tuple(
            self.remote(name, body) for name, body in self.spelling_bodies.items()
        )
        european = (self.remote("joiner.int8.onnx", blob(300, seed=16)),)  # 2.9.3: Parakeet's
        cohere_files = {"top/tokens.txt": blob(200, seed=17)}  # 2.9.3: Cohere's archive
        cohere = self.remote(
            "cohere.tar.bz2", tar_bz2(cohere_files), extract=models.EXTRACT_TAR_BZ2
        )
        for patch in (
            mock.patch.dict(models.TIERS, {"small": tiny}),
            mock.patch.object(models, "VAD", vad),
            mock.patch.object(models, "TURKISH_FILES", turkish),
            mock.patch.object(models, "TURKISH_SPELLING_FILES", self.spelling),
            mock.patch.object(models, "TURKISH_ATTENTION_FILES", ()),  # (`with_decoder`)
            mock.patch.object(models, "EUROPEAN_FILES", european),
            mock.patch.object(models, "COHERE_FILE", cohere),
            mock.patch.object(models, "COHERE_CONTENTS", (("tokens.txt", 200),)),
            mock.patch.object(models, "runtime_files", return_value=(main, core)),
            mock.patch.object(models, "sherpa_importable", return_value=False),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_tier_downloads_whole_and_is_installed(self):
        self.assertFalse(models.installed("small", self.root))
        self.assertEqual(
            models.download_size("small", self.root),
            sum(d.file.size for d in models.needed("small", self.root)),
        )
        job = CaptionsDownload(root=self.root)
        seen = _Recorder(job)
        job.start("small")
        self.wait_until(seen.ended)
        self.assertEqual(seen.failed, [])
        self.assertTrue(models.installed("small", self.root))
        self.assertEqual(models.download_size("small", self.root), 0)
        paths = models.model_paths("small", self.root)
        self.assertEqual(paths.encoder.read_bytes(), self.model["top/encoder.int8.onnx"])
        self.assertTrue(paths.tokenizer.is_dir())
        self.assertEqual(paths.vad, self.root / "silero_vad.onnx")
        self.assertTrue(paths.vad.is_file())
        runtime = models.runtime_dir(self.root)
        assert runtime is not None
        self.assertTrue((runtime / "sherpa_onnx" / "lib" / "libcore.so").is_file())

        # Nothing left to fetch: a second start asks the server nothing.
        asked = len(self.server.requests)
        job.start("small")
        self.wait_until(lambda: seen.finished == 2)
        self.assertEqual(len(self.server.requests), asked)

    def test_what_is_on_disk_already_is_not_counted_again(self):
        # 2.9: a cancel while unpacking left the whole archive; the question still said 879 MB.
        downloads = models.needed("small", self.root)
        whole, part = downloads[0], downloads[1]
        whole.target.parent.mkdir(parents=True, exist_ok=True)
        whole.target.write_bytes(b"x" * whole.file.size)
        part.target.parent.mkdir(parents=True, exist_ok=True)
        part.target.with_name(part.target.name + ".part").write_bytes(b"x" * 3)
        everything = sum(d.file.size for d in downloads)
        self.assertEqual(models.download_size("small", self.root), everything - whole.file.size - 3)
        self.assertFalse(models.installed("small", self.root))  # still to be unpacked

    def test_installed_needs_every_file_at_its_size_and_its_record(self):
        job = CaptionsDownload(root=self.root)
        seen = _Recorder(job)
        job.start("small")
        self.wait_until(seen.ended)
        self.assertTrue(models.installed("small", self.root))

        encoder = models.model_paths("small", self.root).encoder
        encoder.write_bytes(b"cut")
        self.assertFalse(models.installed("small", self.root))
        self.assertEqual(
            [d.file.path for d in models.missing("small", self.root)], ["model.tar.bz2"]
        )
        encoder.write_bytes(self.model["top/encoder.int8.onnx"])
        self.assertTrue(models.installed("small", self.root))

        record = self.root / models.VERIFIED_FILE
        kept = json.loads(record.read_text())
        del kept["files"]["silero_vad.onnx"]
        record.write_text(json.dumps(kept))
        self.assertFalse(models.installed("small", self.root))
        self.assertEqual(
            [d.file.path for d in models.missing("small", self.root)], ["silero_vad.onnx"]
        )
        record.write_text("{not json")
        with self.assertLogs("services.captions", "WARNING"):
            self.assertFalse(models.installed("small", self.root))

    def test_space_used_and_delete_all(self):
        self.assertEqual(models.space_used(self.root), 0)
        job = CaptionsDownload(root=self.root)
        seen = _Recorder(job)
        job.start("small")
        self.wait_until(seen.ended)
        (self.root / "qwen3-asr-1.7b").mkdir()
        (self.root / "qwen3-asr-1.7b" / "decoder.int8.onnx.part").write_bytes(b"x" * 777)
        used = models.space_used(self.root)
        on_disk = sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())
        self.assertEqual(used, on_disk)
        self.assertGreater(used, sum(len(data) for data in self.model.values()) + 777)

        models.delete_all(self.root)
        self.assertFalse(self.root.exists())
        self.assertEqual(models.space_used(self.root), 0)
        self.assertFalse(models.installed("small", self.root))
        models.delete_all(self.root)  # nothing there: nothing happens

    def test_a_python_with_sherpa_skips_the_runtime(self):
        with mock.patch.object(models, "sherpa_importable", return_value=True):
            self.assertIsNone(models.runtime_dir(self.root))
            names = [d.file.path for d in models.needed("small", self.root)]
            turkish = [d.file.path for d in models.needed("turkish", self.root)]
            cohere = [d.file.path for d in models.needed("cohere", self.root)]
        self.assertEqual(names, ["silero_vad.onnx", "model.tar.bz2"])  # the VAD, the tier's
        # 2.9.6: each language's own model comes once that language is wanted
        spelling = ["model.int8.onnx", "vocab.txt", "keep.txt"]  # 2.17.7: after its own
        self.assertEqual((turkish, cohere), (["tokens.txt", *spelling], ["cohere.tar.bz2"]))

    def test_the_turkish_model_downloads_whole_and_counts_in_full_size(self):
        downloads = models.needed("turkish", self.root)
        self.assertEqual(
            models.download_size("turkish", self.root), sum(d.file.size for d in downloads)
        )
        keys = ("small", *models.SPECIALISTS)
        everything = sum(d.file.size for key in keys for d in models.needed(key, self.root))
        self.assertEqual(models.full_size("small", self.root), everything)
        job = CaptionsDownload(root=self.root)
        seen = _Recorder(job)
        job.start("turkish")
        self.wait_until(seen.ended)
        self.assertEqual(seen.failed, [])
        self.assertTrue(models.installed("turkish", self.root))
        self.assertEqual(models.download_size("turkish", self.root), 0)

    # ---- 2.17.7: the Turkish spelling model comes with the Turkish model ----------------------
    def fetch(self, key: str) -> _Recorder:
        job = CaptionsDownload(root=self.root)
        seen = _Recorder(job)
        job.start(key)
        self.wait_until(seen.ended)
        return seen

    def turkish_without_its_spelling_model(self) -> None:
        """An install from before 2.17.7: the Turkish model's own files, nothing beside."""
        with mock.patch.dict(models.EXTRAS, clear=True):
            self.assertEqual(self.fetch("turkish").failed, [])

    def test_the_turkish_model_downloads_with_its_spelling_model_counted_in_its_size(self):
        # the question's size and what captions may come to count it; it comes last, after the
        # model's own files, into a folder of its own
        downloads = models.needed("turkish", self.root)
        self.assertEqual([d.file for d in downloads[-3:]], list(self.spelling))
        folder = self.root / models.TURKISH_SPELLING_FOLDER
        self.assertEqual([d.folder for d in downloads[-3:]], [folder] * 3)
        self.assertNotEqual(folder, self.root / models.TURKISH_FOLDER)
        own = sum(file.size for file in models.TURKISH_FILES)
        self.assertEqual(models.download_size("turkish", self.root), own + 500 + 120 + 60)
        self.assertEqual(self.fetch("turkish").failed, [])
        self.assertTrue(models.installed("turkish", self.root))
        self.assertTrue(models.installed(models.TURKISH_SPELLING_KEY, self.root))
        self.assertEqual(models.model_paths("small", self.root).turkish_spelling, folder)
        for name, body in self.spelling_bodies.items():
            self.assertEqual((folder / name).read_bytes(), body)

    def test_an_install_from_before_it_is_the_turkish_model_and_gets_only_the_spelling_model(self):
        self.turkish_without_its_spelling_model()
        key = models.TURKISH_SPELLING_KEY
        self.assertTrue(models.installed("turkish", self.root))  # it writes Turkish meanwhile
        self.assertFalse(models.installed(key, self.root))
        self.assertEqual([d.file for d in models.missing(key, self.root)], list(self.spelling))
        self.assertEqual(models.download_size(key, self.root), 500 + 120 + 60)
        asked = len(self.server.requests)
        self.assertEqual(self.fetch(key).failed, [])
        self.assertEqual(
            [path for path, _ in self.server.requests[asked:]],
            ["/model.int8.onnx", "/vocab.txt", "/keep.txt"],
        )
        self.assertTrue(models.installed(key, self.root))
        self.assertEqual(models.download_size("turkish", self.root), 0)

    def test_a_spelling_model_that_does_not_come_leaves_the_turkish_model_in_place(self):
        self.server.routes.pop("/model.int8.onnx")
        with self.assertLogs("services.captions", "WARNING"):
            self.assertEqual(len(self.fetch("turkish").failed), 1)
        self.assertTrue(models.installed("turkish", self.root))
        self.assertFalse(models.installed(models.TURKISH_SPELLING_KEY, self.root))

    def test_a_spelling_file_not_as_pinned_is_not_there_and_the_model_still_is(self):
        self.assertEqual(self.fetch("turkish").failed, [])
        key = models.TURKISH_SPELLING_KEY
        keep = models.model_paths("small", self.root).turkish_spelling / "keep.txt"
        keep.write_bytes(b"cut")
        self.assertFalse(models.installed(key, self.root))
        self.assertTrue(models.installed("turkish", self.root))
        keep.write_bytes(self.spelling_bodies["keep.txt"])
        self.assertTrue(models.installed(key, self.root))
        # checked against another sha256 than the one pinned now
        models.mark_verified(self.root, f"{models.TURKISH_SPELLING_FOLDER}/keep.txt", "ab" * 32)
        self.assertFalse(models.installed(key, self.root))
        self.assertTrue(models.installed("turkish", self.root))

    # ---- 2.17.10: the Turkish model's attention decoder comes with the Turkish model ----------
    DECODER_FILES = ("features.onnx", "frames.int8.onnx", "step.int8.onnx", "pieces.txt")

    def with_decoder(self) -> dict[str, bytes]:
        """The decoder's files are on the server from here on (their bodies, by name)."""
        names = (*self.DECODER_FILES, parakeet_chain.MANIFEST)
        bodies = {name: blob(90 + 10 * i, seed=40 + i) for i, name in enumerate(names)}
        files = tuple(self.remote(f"attention/{name}", body) for name, body in bodies.items())
        patch = mock.patch.object(models, "TURKISH_ATTENTION_FILES", files)
        patch.start()
        self.addCleanup(patch.stop)
        return bodies

    def decoder_folder(self) -> Optional[Path]:
        """Where the captions process finds the decoder (None: it reads without one)."""
        with mock.patch.dict(os.environ):
            os.environ.pop(parakeet_chain.SWITCH, None)
            os.environ.pop(parakeet_chain.FOLDER_ENV, None)
            return parakeet_chain.folder_for(self.root / models.TURKISH_FOLDER)

    def test_the_turkish_model_downloads_with_its_attention_decoder_counted_in_its_size(self):
        without = models.download_size("turkish", self.root)
        bodies = self.with_decoder()
        downloads = models.needed("turkish", self.root)
        # last, after the spelling model, into the model's own folder, the manifest at the end
        self.assertEqual([d.file for d in downloads[-5:]], list(models.TURKISH_ATTENTION_FILES))
        self.assertEqual([d.file for d in downloads[-8:-5]], list(self.spelling))
        folder = self.root / models.TURKISH_FOLDER
        self.assertEqual([d.folder for d in downloads[-5:]], [folder] * 5)
        self.assertEqual(downloads[-1].target, folder / "attention" / parakeet_chain.MANIFEST)
        size = sum(len(body) for body in bodies.values())
        self.assertEqual(models.download_size("turkish", self.root), without + size)
        self.assertIsNone(self.decoder_folder())
        self.assertEqual(self.fetch("turkish").failed, [])
        self.assertTrue(models.installed("turkish", self.root))
        self.assertTrue(models.installed(models.TURKISH_UPDATE_KEY, self.root))
        self.assertEqual(self.decoder_folder(), folder / "attention")
        for name, body in bodies.items():
            self.assertEqual((folder / "attention" / name).read_bytes(), body)

    def test_an_install_from_before_it_fetches_the_decoder_unasked_and_nothing_else(self):
        self.assertEqual(self.fetch("turkish").failed, [])  # (2.17.9: no decoder to fetch)
        key = models.TURKISH_UPDATE_KEY
        self.assertTrue(models.installed(key, self.root))
        self.with_decoder()
        self.assertTrue(models.installed("turkish", self.root))  # it writes Turkish meanwhile
        self.assertFalse(models.installed(key, self.root))  # (what the app fetches unasked)
        decoder = list(models.TURKISH_ATTENTION_FILES)
        self.assertEqual([d.file for d in models.missing(key, self.root)], decoder)
        asked = len(self.server.requests)
        self.assertEqual(self.fetch(key).failed, [])
        self.assertEqual(
            [path for path, _ in self.server.requests[asked:]],
            [f"/attention/{name}" for name in (*self.DECODER_FILES, parakeet_chain.MANIFEST)],
        )
        self.assertTrue(models.installed(key, self.root))
        self.assertEqual(models.download_size("turkish", self.root), 0)
        self.assertIsNotNone(self.decoder_folder())

    def test_the_decoder_is_not_fetched_for_a_turkish_model_that_is_not_here(self):
        self.with_decoder()
        self.assertEqual(models.needed(models.TURKISH_UPDATE_KEY, self.root), [])
        self.assertEqual(models.needed("european", self.root)[0].file, models.EUROPEAN_FILES[0])
        self.assertEqual(len(models.needed("european", self.root)), len(models.EUROPEAN_FILES))

    def test_a_decoder_that_does_not_come_whole_is_not_read_and_the_model_still_is(self):
        self.with_decoder()
        self.server.routes.pop("/attention/step.int8.onnx")
        with self.assertLogs("services.captions", "WARNING"):
            self.assertEqual(len(self.fetch("turkish").failed), 1)
        self.assertTrue(models.installed("turkish", self.root))
        self.assertTrue(models.installed(models.TURKISH_SPELLING_KEY, self.root))
        self.assertFalse(models.installed(models.TURKISH_UPDATE_KEY, self.root))
        # its manifest comes last: without it the captions process reads as before
        self.assertTrue((self.root / models.TURKISH_FOLDER / "attention/features.onnx").is_file())
        self.assertIsNone(self.decoder_folder())

    def test_without_a_runtime_for_this_computer_nothing_is_installed(self):
        with mock.patch.object(models, "runtime_files", side_effect=models.Unsupported("x")):
            self.assertFalse(models.installed("small", self.root))
            self.assertFalse(models.available())
            with self.assertRaises(models.Unsupported):
                models.missing("small", self.root)


class PinnedFilesTests(unittest.TestCase):
    def test_runtime_wheels_for_each_platform(self):
        cases = {
            ("darwin", "x86_64"): "macosx_10_15_x86_64",
            ("darwin", "arm64"): "macosx_11_0_arm64",
            ("win32", "AMD64"): "win_amd64",
            ("linux", "x86_64"): "manylinux2014_x86_64",
        }
        for (system, machine), tag in cases.items():
            with self.subTest(system=system, machine=machine):
                main, core = models.runtime_files(system, machine, "cp314")
                self.assertTrue(main.path.startswith("sherpa_onnx-2.0.1-cp314-cp314-"))
                self.assertTrue(core.path.startswith("sherpa_onnx_core-2.0.1-py3-none-"))
                for file in (main, core):
                    self.assertIn(tag, file.path)
                    self.assertEqual(file.extract, models.EXTRACT_WHEEL)
                    self.assertTrue(file.url.startswith("https://files.pythonhosted.org/"))
                    self.assertTrue(file.url.endswith("/" + file.path))
                    self.assertEqual(len(file.sha256), 64)
                    self.assertGreater(file.size, 1_000_000)

    def test_other_platforms_and_pythons_are_unsupported(self):
        for system, machine, python in (
            ("linux", "aarch64", "cp314"),
            ("win32", "ARM64", "cp314"),
            ("freebsd14", "amd64", "cp314"),
            ("darwin", "x86_64", "cp315"),
        ):
            with self.subTest(system=system, machine=machine, python=python):
                with self.assertRaises(models.Unsupported):
                    models.runtime_files(system, machine, python)

    def test_the_tiers_are_pinned_and_laid_out_alike(self):
        small, large = models.TIERS["small"], models.TIERS["large"]
        self.assertEqual(small.download_bytes, 878702423)
        self.assertEqual(small.files[0].extract, models.EXTRACT_TAR_BZ2)
        self.assertEqual(large.download_bytes, 2404230105)
        self.assertEqual(models.VAD.size, 643854)
        for info in (small, large):
            names = {path for path, _size in info.contents}
            self.assertTrue(
                {"conv_frontend.onnx", "encoder.int8.onnx", "decoder.int8.onnx"} <= names
            )
            self.assertTrue(all(name.startswith("tokenizer/") for name in names if "/" in name))
            for file in info.files:
                self.assertRegex(file.sha256, "^[0-9a-f]{64}$")
                self.assertTrue(file.url.startswith("https://"))
        root = Path("/captions")
        for name in ("small", "large"):
            paths = models.model_paths(name, root)
            folder = root / models.TIERS[name].folder
            self.assertEqual(paths.encoder, folder / "encoder.int8.onnx")
            self.assertEqual(paths.decoder, folder / "decoder.int8.onnx")
            self.assertEqual(paths.conv_frontend, folder / "conv_frontend.onnx")
            self.assertEqual(paths.tokenizer, folder / "tokenizer")
            self.assertEqual(paths.vad, root / "silero_vad.onnx")

    def test_the_folder_is_in_the_config_folder(self):
        with tempfile.TemporaryDirectory() as config:
            with mock.patch.dict(os.environ, {"QITV_CONFIG_DIR": config}):
                os.environ.pop("QITV_CAPTIONS_DIR", None)  # the tests' own folder (run_tests)
                self.assertEqual(models.captions_root(), Path(config) / "ai-captions")
            self.assertEqual(os.listdir(config), [])  # finding it makes nothing

    def test_the_runtime_folder_names_its_version_and_python(self):
        self.assertEqual(models.runtime_folder_name("cp314"), "runtime-2.0.1-cp314")

    def test_the_turkish_spelling_model_is_pinned_at_a_commit_of_its_repository(self):
        # 2.17.7: BERTurk's 8-bit scoring graph, its vocabulary and the forms never split
        repository = "https://huggingface.co/ozankaraali/qitv-mlm-tr-berturk/resolve/"
        files = models.TURKISH_SPELLING_FILES
        self.assertEqual([f.path for f in files], ["model.int8.onnx", "vocab.txt", "keep.txt"])
        self.assertEqual([f.size for f in files], [136129518, 251003, 96677])
        commits = set()
        for file in files:
            self.assertTrue(file.url.startswith(repository), file.url)
            commit, _slash, name = file.url.removeprefix(repository).partition("/")
            self.assertEqual(name, file.path)
            self.assertRegex(commit, r"^[0-9a-f]{40}$")
            self.assertRegex(file.sha256, r"^[0-9a-f]{64}$")
            self.assertEqual(file.extract, "")
            commits.add(commit)
        self.assertEqual(len(commits), 1)
        # the files are uploaded to the repository first, and their commit is written here
        self.assertNotEqual(commits, {"0" * 40}, "the spelling model's commit is not pinned yet")

    def test_the_attention_decoder_is_pinned_at_a_commit_of_the_turkish_models_repository(self):
        # 2.17.10: the sound's features, the decoder's two graphs, its pieces, then its manifest
        repository = "https://huggingface.co/ozankaraali/qitv-asr-tr-parakeet/resolve/"
        files = models.TURKISH_ATTENTION_FILES
        names = ["features.onnx", "frames.int8.onnx", "step.int8.onnx", "pieces.txt"]
        names.append(parakeet_chain.MANIFEST)  # last: with it there the model reads with them
        self.assertEqual(parakeet_chain.PIECES, "pieces.txt")
        self.assertEqual(models.TURKISH_ATTENTION_FOLDER, parakeet_chain.FOLDER)
        self.assertEqual([f.path for f in files], [f"{parakeet_chain.FOLDER}/{n}" for n in names])
        self.assertEqual([f.size for f in files], [1193219, 14257959, 66684040, 105447, 263])
        commits = set()
        for file, name in zip(files, names):
            self.assertTrue(file.url.startswith(repository), file.url)
            commit, _slash, path = file.url.removeprefix(repository).partition("/")
            self.assertEqual(path, f"onnx/attention/{name}")
            self.assertRegex(commit, r"^[0-9a-f]{40}$")
            self.assertRegex(file.sha256, r"^[0-9a-f]{64}$")
            self.assertEqual(file.extract, "")
            commits.add(commit)
        self.assertEqual(len(commits), 1)
        # pinned only: it reads the encoder pinned here and no other (its manifest names it)
        hubbed = {f.path for f in models.HUB_FILES[models.TURKISH_KEY]}
        self.assertFalse(any(path.startswith("onnx/attention/") for path in hubbed))
        self.assertEqual(models.HUB_UPDATES, {models.TURKISH_UPDATE_KEY: (models.TURKISH_KEY,)})

    def test_the_spelling_model_comes_with_the_turkish_model_and_is_never_asked_for_alone(self):
        key = models.TURKISH_SPELLING_KEY
        self.assertEqual(key, "turkish_spelling")
        self.assertEqual(models.EXTRAS, {models.TURKISH_KEY: key})
        self.assertNotIn(key, models.SPECIALISTS)
        self.assertNotIn(key, models.HUB_FILES)  # the pinned files only: a new graph, new code
        self.assertEqual(models.TURKISH_SPELLING_FOLDER, "qitv-mlm-tr-berturk")
        with tempfile.TemporaryDirectory() as root:
            downloads = models.needed(key, Path(root))
            self.assertEqual([d.file for d in downloads], list(models.TURKISH_SPELLING_FILES))
            folder = Path(root) / models.TURKISH_SPELLING_FOLDER
            self.assertEqual([d.folder for d in downloads], [folder] * 3)
            for item in downloads:
                self.assertEqual(item.contents, ((item.file.path, item.file.size),))
            self.assertFalse(models.installed(key, Path(root)))
            # an older layout's reader gets a folder too
            self.assertEqual(models.model_paths("small", Path(root)).turkish_spelling, folder)

    def test_the_turkish_parakeet_is_pinned_in_its_repository(self):
        repository = (
            "https://huggingface.co/ozankaraali/qitv-asr-tr-parakeet/resolve/"
            "a7b708b9776dad18bb00ada4b087a243e99b9544/"
        )
        names = [file.path for file in models.TURKISH_FILES]
        self.assertEqual(
            names,
            [
                "encoder.int8.onnx",
                "decoder.int8.onnx",
                "joiner.int8.onnx",
                "tokens.txt",
                "config.json",
            ],
        )
        for file in models.TURKISH_FILES:
            self.assertTrue(file.url.startswith(repository))
            self.assertRegex(file.sha256, "^[0-9a-f]{64}$")
            self.assertGreater(file.size, 0)
            self.assertEqual(file.extract, "")
        root = Path("/captions")
        paths = models.model_paths("small", root)
        folder = root / "qitv-asr-tr-parakeet"
        self.assertEqual(paths.turkish, folder)
        self.assertEqual(paths.turkish_encoder, folder / "encoder.int8.onnx")
        self.assertEqual(paths.turkish_decoder, folder / "decoder.int8.onnx")
        self.assertEqual(paths.turkish_joiner, folder / "joiner.int8.onnx")


class TranslationDownloadTests(unittest.TestCase):
    """2.10: the translation model (three files) and the tokenizers wheel beside them."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="qitv-captions-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "ai-captions"
        self.folder = self.root / models.TRANSLATION_FOLDER
        self.wheel_file = RemoteFile(
            "https://x/t.whl", "t.whl", 321, "ab" * 32, models.EXTRACT_WHEEL
        )
        for patch in (
            mock.patch.object(models, "tokenizers_importable", return_value=False),
            mock.patch.object(models, "tokenizers_file", return_value=self.wheel_file),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def place_model(self) -> None:
        self.folder.mkdir(parents=True)
        for file in models.TRANSLATION_FILES:
            with open(self.folder / file.path, "wb") as out:
                out.truncate(file.size)  # sparse: the size is what is checked
            models.mark_verified(self.root, f"{models.TRANSLATION_FOLDER}/{file.path}", file.sha256)

    def place_wheel(self) -> None:
        init = self.folder / "site" / "tokenizers" / "__init__.py"
        init.parent.mkdir(parents=True)
        init.write_bytes(b"")
        models.mark_verified(
            self.root, f"{models.TRANSLATION_FOLDER}/site/t.whl", self.wheel_file.sha256
        )

    def test_the_model_is_pinned_to_its_revision(self):
        self.assertEqual(models.TRANSLATION_KEY, "translation")
        self.assertEqual(models.TRANSLATION_FOLDER, "qitv-mt-milmmt-46-1b")
        sizes = {f.path: f.size for f in models.TRANSLATION_FILES}
        self.assertEqual(
            sizes,
            {
                "model.onnx": 295408,  # 2.13.2: the lm head on the last position only
                "model.onnx.data": 692490752,
                "tokenizer.json": 33384567,
                "config.json": 1538,
            },
        )
        repo = "https://huggingface.co/ozankaraali/qitv-mt-milmmt-46-1b/resolve/"
        before = "73356cb2ee11aeb7be2b2bbe14e37126612bc66b"  # 2.10's: unchanged since
        revisions = {
            "model.onnx": NEW_GRAPH_REVISION,
            "model.onnx.data": before,
            "tokenizer.json": before,
            "config.json": before,
        }
        for file in models.TRANSLATION_FILES:
            self.assertEqual(file.url, f"{repo}{revisions[file.path]}/{file.path}")
            self.assertEqual(len(file.sha256), 64)
            self.assertEqual(file.extract, "")
        shas = {f.path: f.sha256 for f in models.TRANSLATION_FILES}
        self.assertEqual(shas["model.onnx"], NEW_GRAPH_SHA256)
        self.assertEqual(shas["model.onnx.data"], DATA_SHA256)  # the weights are 2.10's

    def test_a_fresh_install_downloads_six_bytes_more_than_before(self):
        self.assertEqual(sum(f.size for f in models.TRANSLATION_FILES), 726_172_259 + 6)
        total = models.download_size(models.TRANSLATION_KEY, self.root)
        self.assertEqual(total, 726_172_265 + 321)  # (the tokenizers wheel's 321)

    # ---- 2.13.2: the new graph, for an install from before it --------------------------------
    def place_old_graph(self) -> None:
        """An install from 2.10 to 2.13.1: every file as pinned, but 2.10's model.onnx."""
        self.place_model()
        self.place_wheel()
        with open(self.folder / "model.onnx", "wb") as out:
            out.truncate(OLD_GRAPH_SIZE)
        models.mark_verified(self.root, GRAPH_KEY, OLD_GRAPH_SHA256)

    def test_2_10_s_graph_is_superseded_and_fetched_by_its_own_key(self):
        self.assertEqual(models.SUPERSEDED, {GRAPH_KEY: (OLD_GRAPH_SHA256, OLD_GRAPH_SIZE)})
        self.assertEqual(models.TRANSLATION_UPDATE_KEY, "translation_update")
        self.assertEqual(
            models.UPDATES,
            {
                models.TRANSLATION_KEY: models.TRANSLATION_UPDATE_KEY,
                models.TURKISH_KEY: models.TURKISH_UPDATE_KEY,  # 2.16: the Hub's newer files
            },
        )
        self.assertNotIn(models.TRANSLATION_UPDATE_KEY, models.SPECIALISTS)  # never asked for

    def test_an_install_with_the_old_graph_is_installed_and_gets_only_model_onnx(self):
        self.place_old_graph()
        self.assertTrue(models.installed(models.TRANSLATION_KEY, self.root))  # it translates
        self.assertFalse(models.installed(models.TRANSLATION_UPDATE_KEY, self.root))
        [download] = models.missing(models.TRANSLATION_UPDATE_KEY, self.root)
        self.assertEqual((download.folder, download.file.path), (self.folder, "model.onnx"))
        self.assertEqual(download.file.sha256, NEW_GRAPH_SHA256)
        self.assertEqual(models.download_size(models.TRANSLATION_UPDATE_KEY, self.root), 295408)
        self.assertEqual(models.download_size(models.TRANSLATION_KEY, self.root), 295408)

    def test_the_update_lists_model_onnx_alone_never_the_wheel(self):
        [download] = models.needed(models.TRANSLATION_UPDATE_KEY, self.root)
        self.assertEqual(download.target, self.folder / "model.onnx")
        self.assertEqual(download.contents, (("model.onnx", 295408),))
        with mock.patch.object(models, "tokenizers_file", side_effect=models.Unsupported("x")):
            self.assertEqual(len(models.needed(models.TRANSLATION_UPDATE_KEY, self.root)), 1)

    def test_the_new_graph_in_place_is_the_update_installed(self):
        self.place_model()
        self.place_wheel()
        self.assertTrue(models.installed(models.TRANSLATION_KEY, self.root))
        self.assertTrue(models.installed(models.TRANSLATION_UPDATE_KEY, self.root))
        self.assertEqual(models.download_size(models.TRANSLATION_UPDATE_KEY, self.root), 0)

    def test_the_old_graph_counts_only_as_recorded_and_at_its_size(self):
        self.place_old_graph()
        graph = self.folder / "model.onnx"
        graph.unlink()  # its record alone: not there
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))
        with open(graph, "wb") as out:
            out.truncate(OLD_GRAPH_SIZE - 1)  # cut short
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))
        with open(graph, "wb") as out:
            out.truncate(OLD_GRAPH_SIZE)
        self.assertTrue(models.installed(models.TRANSLATION_KEY, self.root))
        models.mark_verified(self.root, GRAPH_KEY, "ab" * 32)  # checked against another
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))
        models.mark_verified(self.root, GRAPH_KEY, NEW_GRAPH_SHA256)  # the new one's record
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))  # (not its size)

    def test_the_moment_between_the_new_graph_s_swap_and_its_record_is_installed(self):
        self.place_old_graph()
        with open(self.folder / "model.onnx", "wb") as out:
            out.truncate(295408)  # swapped in whole and checked; verified.json not written yet
        self.assertTrue(models.installed(models.TRANSLATION_KEY, self.root))
        self.assertFalse(models.installed(models.TRANSLATION_UPDATE_KEY, self.root))

    def test_a_folder_without_model_onnx_is_not_installed(self):
        self.place_model()
        self.place_wheel()
        (self.folder / "model.onnx").unlink()
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))
        records = models.read_verified(self.root)
        del records[GRAPH_KEY]
        (self.root / models.VERIFIED_FILE).unlink()
        for key, value in records.items():
            models.mark_verified(self.root, key, value)
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))

    def test_needed_lists_the_files_and_the_tokenizers_wheel_into_site(self):
        downloads = models.needed(models.TRANSLATION_KEY, self.root)
        self.assertEqual(
            [(d.folder, d.file.path) for d in downloads],
            [(self.folder, f.path) for f in models.TRANSLATION_FILES]
            + [(self.folder / "site", "t.whl")],
        )
        self.assertEqual(downloads[-1].contents, (("tokenizers/__init__.py", None),))
        self.assertEqual(models.model_paths("small", self.root).translation, self.folder)

    def test_a_python_with_tokenizers_needs_no_wheel(self):
        with mock.patch.object(models, "tokenizers_importable", return_value=True):
            names = [d.file.path for d in models.needed(models.TRANSLATION_KEY, self.root)]
        self.assertEqual(names, [f.path for f in models.TRANSLATION_FILES])

    def test_installed_needs_the_files_verified_and_the_wheel_unpacked(self):
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))
        total = sum(f.size for f in models.TRANSLATION_FILES) + 321
        self.assertEqual(models.download_size(models.TRANSLATION_KEY, self.root), total)
        self.place_model()
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))
        self.assertEqual(models.download_size(models.TRANSLATION_KEY, self.root), 321)
        self.place_wheel()
        self.assertTrue(models.installed(models.TRANSLATION_KEY, self.root))
        self.assertEqual(models.download_size(models.TRANSLATION_KEY, self.root), 0)

    def test_a_file_not_verified_is_not_installed(self):
        self.place_model()
        self.place_wheel()
        (self.root / models.VERIFIED_FILE).unlink()
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))

    def test_speech_tiers_are_unchanged_by_translation(self):
        for key in ("small", *models.SPECIALISTS):
            names = [d.file.path for d in models.needed(key, self.root)]
            self.assertFalse(any("tokenizers" in n or "model.onnx" in n for n in names))

    def test_an_unsupported_computer_has_no_translation(self):
        with mock.patch.object(models, "tokenizers_file", side_effect=models.Unsupported("x")):
            self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))
            with self.assertRaises(models.Unsupported):
                models.needed(models.TRANSLATION_KEY, self.root)

    def test_delete_all_takes_the_translation_folder_too(self):
        self.place_model()
        self.place_wheel()
        self.assertGreater(models.space_used(self.root), 0)
        models.delete_all(self.root)
        self.assertFalse(self.folder.exists())
        self.assertFalse(models.installed(models.TRANSLATION_KEY, self.root))


class TranslationGraphUpdateTests(DownloadTestCase):
    """2.13.2: an install from before it fetches the new model.onnx alone, and translates with
    the old one until the new one is whole, checked and in its place."""

    def setUp(self) -> None:
        super().setUp()
        self.old_body, self.new_body = blob(3000, seed=21), blob(3006, seed=22)
        files = (
            self.remote("model.onnx", self.new_body),
            self.remote("model.onnx.data", blob(5000, seed=23)),
            self.remote("tokenizer.json", blob(800, seed=24)),
            self.remote("config.json", blob(100, seed=25)),
        )
        superseded = {GRAPH_KEY: (sha(self.old_body), len(self.old_body))}
        for patch in (
            mock.patch.object(models, "TRANSLATION_FILES", files),
            mock.patch.dict(models.SUPERSEDED, superseded, clear=True),  # (download's too)
            mock.patch.object(models, "tokenizers_importable", return_value=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        folder = self.root / models.TRANSLATION_FOLDER
        folder.mkdir(parents=True)
        for file in files:  # downloaded and checked before 2.13.2, model.onnx 2.10's
            route = self.server.routes["/" + file.path]
            body = self.old_body if file.path == "model.onnx" else route.body
            (folder / file.path).write_bytes(body)
            models.mark_verified(self.root, f"{models.TRANSLATION_FOLDER}/{file.path}", sha(body))
        self.graph = folder / "model.onnx"

    def fetch(self, fails: bool = False) -> _Recorder:
        job = CaptionsDownload(root=self.root)
        seen = _Recorder(job)
        with self.assertLogs("services.captions", "WARNING") if fails else nullcontext():
            self.assertTrue(job.start(models.TRANSLATION_UPDATE_KEY))
            self.wait_until(seen.ended)
        return seen

    def test_only_model_onnx_comes_and_takes_the_old_one_s_place(self):
        self.assertTrue(models.installed(models.TRANSLATION_KEY, self.root))
        self.assertFalse(models.installed(models.TRANSLATION_UPDATE_KEY, self.root))
        seen = self.fetch()
        self.assertEqual(seen.failed, [])
        self.assertEqual([path for path, _ in self.server.requests], ["/model.onnx"])
        self.assertEqual(self.graph.read_bytes(), self.new_body)
        self.assertEqual(models.read_verified(self.root)[GRAPH_KEY], sha(self.new_body))
        self.assertTrue(models.installed(models.TRANSLATION_UPDATE_KEY, self.root))
        self.assertTrue(models.installed(models.TRANSLATION_KEY, self.root))

    def test_a_fetch_that_fails_leaves_the_old_graph_translating(self):
        route = self.server.routes.pop("/model.onnx")  # not found
        seen = self.fetch(fails=True)
        self.assertEqual(len(seen.failed), 1)
        self.assertEqual(self.graph.read_bytes(), self.old_body)
        self.assertTrue(models.installed(models.TRANSLATION_KEY, self.root))
        self.server.routes["/model.onnx"] = route
        route.body = blob(3006, seed=99)  # damaged on its way: not its sha256
        seen = self.fetch(fails=True)
        self.assertIn("sha256", seen.failed[0])
        self.assertEqual(self.graph.read_bytes(), self.old_body)
        self.assertFalse(self.graph.with_name("model.onnx.part").exists())
        self.assertTrue(models.installed(models.TRANSLATION_KEY, self.root))
        self.assertFalse(models.installed(models.TRANSLATION_UPDATE_KEY, self.root))


REPO = models.TURKISH_REPO_ID
ENCODER, DECODER, JOINER = (
    models.TURKISH_ENCODER,
    models.TURKISH_DECODER,
    models.TURKISH_JOINER,
)


class HubTests(DownloadTestCase):
    """2.16: our own models' newest files, from the Hub's latest commit (services.captions.hub):
    a fresh download fetches them, an install with older ones keeps reading those till all of
    the newer ones are here, the pins never move (an older QiTV beside reads its own)."""

    def setUp(self) -> None:
        super().setUp()
        self.bodies = {
            ENCODER: blob(700, seed=31),
            DECODER: blob(600, seed=32),
            JOINER: blob(500, seed=34),
            "tokens.txt": blob(300, seed=33),
            # 2.17.7: what the Turkish model's download brings beside it (pinned only)
            "model.int8.onnx": blob(520, seed=35),
            "vocab.txt": blob(130, seed=36),
            "keep.txt": blob(70, seed=37),
        }
        pins = {name: self.remote(name, body) for name, body in self.bodies.items()}
        turkish = (pins[ENCODER], pins[DECODER], pins[JOINER], pins["tokens.txt"])
        spelling = (pins["model.int8.onnx"], pins["vocab.txt"], pins["keep.txt"])
        for patch in (
            mock.patch.object(models, "TURKISH_FILES", turkish),
            mock.patch.object(models, "TURKISH_SPELLING_FILES", spelling),
            mock.patch.object(models, "TURKISH_ATTENTION_FILES", ()),  # (`with_decoder`)
            mock.patch.object(models, "HUB_SITE", self.server.url + "/"),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.folder = self.root / models.TURKISH_FOLDER

    def commit(self, seed: int, **bodies: bytes) -> str:
        """A commit on the "Hub" with these files changed (by their names here, the encoder,
        decoder or joiner); the record says so, as hub.check would write it."""
        commit = hashlib.sha1(str(seed).encode()).hexdigest()
        paths = {
            ENCODER: "onnx/" + ENCODER,
            DECODER: "onnx/" + DECODER,
            JOINER: "onnx/" + JOINER,
        }
        files = {}
        for name, body in {**{n: b for n, b in self.bodies.items()}, **bodies}.items():
            if name not in paths:
                continue
            files[paths[name]] = (len(body), sha(body))
            self.server.add(f"/{REPO}/resolve/{commit}/{paths[name]}", body)
        models.record_hub(self.root, time.time(), {REPO: {"commit": commit, "files": files}})
        return commit

    def fetch(self, key: str) -> _Recorder:
        job = CaptionsDownload(root=self.root)
        seen = _Recorder(job)
        job.start(key)
        self.wait_until(seen.ended)
        return seen

    def paths(self) -> tuple[Path, Path, Path]:
        read = models.model_paths("small", self.root)
        return read.turkish_encoder, read.turkish_decoder, read.turkish_joiner

    def test_without_a_record_the_pins_are_read_as_before(self):
        self.assertEqual(self.fetch("turkish").failed, [])
        self.assertEqual(
            self.paths(),
            (self.folder / ENCODER, self.folder / DECODER, self.folder / JOINER),
        )
        self.assertFalse((self.folder / "hub").exists())
        self.assertEqual(models.needed(models.TURKISH_UPDATE_KEY, self.root), [])
        self.assertTrue(models.installed(models.TURKISH_UPDATE_KEY, self.root))

    def test_a_fresh_download_fetches_the_latest_commit_s_files_in_place_of_the_pins(self):
        new_decoder, new_joiner = blob(610, seed=41), blob(520, seed=42)
        commit = self.commit(1, **{DECODER: new_decoder, JOINER: new_joiner})
        self.assertEqual(
            models.download_size("turkish", self.root), sum(map(len, self.bodies.values())) + 30
        )
        self.assertEqual(self.fetch("turkish").failed, [])
        asked = {path for path, _ in self.server.requests}
        self.assertIn(f"/{REPO}/resolve/{commit}/onnx/{DECODER}", asked)
        self.assertIn(f"/{REPO}/resolve/{commit}/onnx/{JOINER}", asked)
        self.assertNotIn("/" + DECODER, asked)  # the pin it replaces: not fetched
        encoder, decoder, joiner = self.paths()
        self.assertEqual(encoder, self.folder / ENCODER)  # unchanged on the Hub: the pin's
        self.assertEqual(decoder, self.folder / "hub" / sha(new_decoder)[:16] / DECODER)
        self.assertEqual((decoder.read_bytes(), joiner.read_bytes()), (new_decoder, new_joiner))
        self.assertTrue(models.installed("turkish", self.root))
        self.assertTrue(models.installed(models.TURKISH_UPDATE_KEY, self.root))
        self.assertEqual(set(models.read_hub(self.root)["kept"]), {"turkish"})

    def test_an_install_with_the_pins_reads_them_till_all_the_newer_files_came(self):
        self.assertEqual(self.fetch("turkish").failed, [])
        before = self.paths()
        new_encoder, new_decoder = blob(720, seed=43), blob(630, seed=44)
        self.commit(2, **{ENCODER: new_encoder, DECODER: new_decoder})
        self.assertTrue(models.installed("turkish", self.root))  # the pins meanwhile
        self.assertEqual(self.paths(), before)
        update = models.needed(models.TURKISH_UPDATE_KEY, self.root)
        self.assertEqual([d.file.size for d in update], [720, 630])  # the joiner didn't change
        self.assertFalse(models.installed(models.TURKISH_UPDATE_KEY, self.root))
        # one of the two came: the encoder alone isn't read with the old decoder
        first = CaptionsDownload(root=self.root, plan=lambda _key: update[:1])
        seen = _Recorder(first)
        first.start(models.TURKISH_UPDATE_KEY)
        self.wait_until(seen.ended)
        self.assertEqual(self.paths(), before)
        self.assertEqual(self.fetch(models.TURKISH_UPDATE_KEY).failed, [])
        encoder, decoder, joiner = self.paths()
        self.assertEqual((encoder.read_bytes(), decoder.read_bytes()), (new_encoder, new_decoder))
        self.assertEqual(joiner, before[2])
        for name in (ENCODER, DECODER):  # the pins stay, as they were, for an older QiTV
            self.assertEqual((self.folder / name).read_bytes(), self.bodies[name])
        self.assertTrue(models.installed(models.TURKISH_UPDATE_KEY, self.root))

    def test_an_install_without_the_decoder_gets_it_with_the_newer_files_in_one_update(self):
        # 2.17.10: the attention decoder comes by the same unasked update, after the newer files
        self.assertEqual(self.fetch("turkish").failed, [])
        decoder = tuple(
            self.remote(f"attention/{name}", blob(80 + i, seed=50 + i))
            for i, name in enumerate(("step.int8.onnx", parakeet_chain.MANIFEST))
        )
        with mock.patch.object(models, "TURKISH_ATTENTION_FILES", decoder):
            key = models.TURKISH_UPDATE_KEY
            self.assertEqual([d.file for d in models.needed(key, self.root)], list(decoder))
            self.commit(2, **{JOINER: blob(510, seed=45)})
            update = models.needed(key, self.root)
            self.assertEqual([d.file.size for d in update], [510, 80, 81])
            self.assertEqual(self.fetch(key).failed, [])
            self.assertTrue(models.installed(key, self.root))
            self.assertEqual(models.needed(key, self.root), [])
            for file in decoder:  # in the model's folder, where the pins are: not in hub/
                self.assertEqual((self.folder / file.path).stat().st_size, file.size)
            self.assertEqual(self.paths()[2].read_bytes(), blob(510, seed=45))
        self.assertTrue(models.installed("turkish", self.root))

    def test_a_newer_commit_keeps_the_last_one_read_till_its_files_came_then_it_goes(self):
        self.assertEqual(self.fetch("turkish").failed, [])
        b_decoder, c_decoder = blob(640, seed=45), blob(650, seed=46)
        self.commit(3, **{DECODER: b_decoder})
        self.assertEqual(self.fetch(models.TURKISH_UPDATE_KEY).failed, [])
        b_path = self.paths()[1]
        self.assertEqual(b_path.read_bytes(), b_decoder)
        self.commit(4, **{DECODER: c_decoder})
        self.assertEqual(self.paths()[1], b_path)  # B's, kept, until C's came
        self.assertTrue(models.installed("turkish", self.root))
        self.assertEqual(self.fetch(models.TURKISH_UPDATE_KEY).failed, [])
        c_path = self.paths()[1]
        self.assertEqual(c_path.read_bytes(), c_decoder)
        # B's stays one download more (a captions process may be starting with it) ...
        self.assertTrue(b_path.exists())
        models.settle_hub(self.root)  # ... and goes at the next
        self.assertFalse(b_path.parent.exists())  # with its record
        verified = models.read_verified(self.root)
        self.assertNotIn(b_path.relative_to(self.root).as_posix(), verified)
        self.assertIn(c_path.relative_to(self.root).as_posix(), verified)
        self.assertEqual((self.folder / DECODER).read_bytes(), self.bodies[DECODER])  # the pin

    def test_a_commit_back_at_the_pins_reads_them_and_hub_s_files_go(self):
        self.assertEqual(self.fetch("turkish").failed, [])
        self.commit(5, **{JOINER: blob(530, seed=47)})
        self.assertEqual(self.fetch(models.TURKISH_UPDATE_KEY).failed, [])
        hubbed = self.paths()[2]
        self.commit(6)  # the Hub's files are the pins again
        self.assertEqual(self.paths()[2], self.folder / JOINER)
        self.assertEqual(models.needed(models.TURKISH_UPDATE_KEY, self.root), [])
        models.settle_hub(self.root)
        self.assertFalse(hubbed.exists())
        self.assertEqual(models.read_hub(self.root)["kept"], {})

    def test_a_fresh_install_whose_spelling_model_failed_keeps_its_files_at_a_newer_commit(self):
        # (2.16's review, the LM then: nothing said C's files were here, so a newer record made
        # the model "not here", its question again, and the next download removed them)
        new_decoder = blob(660, seed=51)
        self.commit(9, **{DECODER: new_decoder})
        self.server.routes.pop("/model.int8.onnx")  # the spelling model doesn't come
        with self.assertLogs("services.captions", "WARNING"):
            self.assertEqual(len(self.fetch("turkish").failed), 1)
        self.assertTrue(models.installed("turkish", self.root))
        self.assertFalse(models.installed(models.TURKISH_SPELLING_KEY, self.root))
        c_decoder = self.paths()[1]
        self.commit(10, **{DECODER: blob(670, seed=53)})  # D
        self.assertTrue(models.installed("turkish", self.root))
        self.assertEqual(self.paths()[1], c_decoder)
        models.settle_hub(self.root)
        models.settle_hub(self.root)
        self.assertEqual(c_decoder.read_bytes(), new_decoder)

    def test_files_that_came_whole_before_a_newer_commit_are_kept_by_theirs(self):
        # a download ended (QiTV closed) after its files landed, before it could say so
        new_encoder = blob(730, seed=54)
        self.commit(11, **{ENCODER: new_encoder})
        for item in models.needed("turkish", self.root):
            item.target.parent.mkdir(parents=True, exist_ok=True)
            body = new_encoder if "hub" in item.file.path else self.bodies[item.file.path]
            item.target.write_bytes(body)
            models.mark_verified(self.root, item.key(self.root), sha(body))
        self.assertEqual(models.read_hub(self.root)["kept"], {})
        self.commit(12, **{ENCODER: blob(740, seed=55)})
        self.assertIn("turkish", models.read_hub(self.root)["kept"])
        self.assertTrue(models.installed("turkish", self.root))
        self.assertEqual(self.paths()[0].read_bytes(), new_encoder)

    def test_a_file_not_as_the_record_says_fails_and_the_pins_still_read(self):
        self.assertEqual(self.fetch("turkish").failed, [])
        before = self.paths()
        commit = self.commit(7, **{JOINER: blob(540, seed=48)})
        self.server.routes[f"/{REPO}/resolve/{commit}/onnx/{JOINER}"].body = blob(540, seed=49)
        with self.assertLogs("services.captions", "WARNING"):
            seen = self.fetch(models.TURKISH_UPDATE_KEY)
        self.assertIn("sha256", seen.failed[0])
        self.assertEqual(self.paths(), before)
        self.assertTrue(models.installed("turkish", self.root))

    def test_a_partly_downloaded_newer_file_is_kept_to_resume(self):
        self.assertEqual(self.fetch("turkish").failed, [])
        self.commit(8, **{JOINER: blob(550, seed=50)})
        [update] = models.needed(models.TURKISH_UPDATE_KEY, self.root)
        update.target.parent.mkdir(parents=True)
        part = update.target.with_name(update.target.name + ".part")
        part.write_bytes(b"half")
        models.settle_hub(self.root)
        self.assertTrue(part.exists())

    def test_a_missing_hub_file_whose_record_stays_in_verified_is_fetched_again(self):
        self.assertEqual(self.fetch("turkish").failed, [])
        new_joiner = blob(555, seed=56)
        self.commit(13, **{JOINER: new_joiner})
        self.assertEqual(self.fetch(models.TURKISH_UPDATE_KEY).failed, [])
        hub_joiner = self.paths()[2]
        self.assertEqual(hub_joiner.read_bytes(), new_joiner)
        hub_joiner.unlink()  # gone from disk while verified.json still names it
        self.assertFalse(models.installed(models.TURKISH_UPDATE_KEY, self.root))
        self.assertEqual(
            [d.target for d in models.needed(models.TURKISH_UPDATE_KEY, self.root)], [hub_joiner]
        )
        self.assertEqual(self.fetch(models.TURKISH_UPDATE_KEY).failed, [])
        self.assertEqual(hub_joiner.read_bytes(), new_joiner)
        self.assertTrue(models.installed(models.TURKISH_UPDATE_KEY, self.root))

    def test_the_record_keeps_only_well_formed_entries_of_known_repositories(self):
        self.assertEqual(models.read_hub(self.root), {"checked": 0, "repos": {}, "kept": {}})
        good = {"commit": "a" * 40, "files": {"onnx/" + JOINER: [5, "b" * 64]}}
        body = {
            "version": 1,
            "checked": 7,
            "repos": {
                REPO: good,
                "someone/else": good,
                "x/y": {"commit": "short", "files": {}},
            },
            "kept": {"turkish": {"commit": "c" * 40, "files": {"a": [0, "d" * 64], "b": [1, "e"]}}},
        }
        self.root.mkdir(parents=True)
        (self.root / models.HUB_FILE).write_text(json.dumps(body))
        hub = models.read_hub(self.root)
        self.assertEqual(hub["checked"], 7)
        self.assertEqual(
            hub["repos"],
            {REPO: {"commit": "a" * 40, "files": {"onnx/" + JOINER: (5, "b" * 64)}}},
        )
        self.assertEqual(hub["kept"], {"turkish": {"commit": "c" * 40, "files": {}}})
        (self.root / models.HUB_FILE).write_text(json.dumps({**body, "version": 2}))
        self.assertEqual(models.read_hub(self.root)["repos"], {})  # a later format: not read
        (self.root / models.HUB_FILE).write_text("{not json")
        with self.assertLogs("services.captions", "WARNING"):
            self.assertEqual(models.read_hub(self.root)["repos"], {})


class HubCheckTests(unittest.TestCase):
    """2.16: services.captions.hub asks the Hub for our repositories' latest commits."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="qitv-hub-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    FILES = {
        "onnx/" + ENCODER: (70, "5" * 64),
        "onnx/" + DECODER: (60, "6" * 64),
        "onnx/" + JOINER: (40, "2" * 64),
    }

    @classmethod
    def answer(cls, commit: str = "1" * 40, **changed: Any) -> dict:
        siblings = [
            {"rfilename": "onnx/tokens.txt", "size": 9, "blobId": "f" * 40},  # not in LFS
            {"rfilename": "README.md", "size": 3, "lfs": {"sha256": "0" * 64, "size": 3}},
        ]
        files = {**cls.FILES, **changed}
        for path, value in files.items():
            if value is None:
                continue
            size, digest = value
            siblings.append(
                {"rfilename": path, "size": size, "lfs": {"sha256": digest, "size": size}}
            )
        return {"sha": commit, "siblings": siblings, "cardData": {"x": 1}}

    def test_only_qitv_s_files_kept_in_lfs_are_recorded(self):
        from services.captions import hub

        answer = self.answer(**{"onnx/other.onnx": (5, "3" * 64)})
        self.assertEqual(hub.parse(REPO, answer), {"commit": "1" * 40, "files": self.FILES})
        for bad in (None, [], {"sha": "nope"}, {"siblings": []}):
            self.assertIsNone(hub.parse(REPO, bad))
        # the review: an answer without a file QiTV reads (moved, not in LFS, a sha that isn't
        # one) is not "back to the pins": it changes nothing
        self.assertIsNone(hub.parse(REPO, self.answer(**{"onnx/" + JOINER: None})))
        self.assertIsNone(hub.parse(REPO, self.answer(**{"onnx/" + JOINER: (40, "not a sha")})))

    def test_a_check_records_the_answer_and_says_when_files_changed(self):
        from services.captions import hub

        asked = []
        answer = self.answer()

        def get(url):
            asked.append(url)
            return answer

        self.assertTrue(hub.due(self.root, now=1000.0))
        self.assertTrue(hub.check(self.root, get=get, now=1000.0))
        self.assertEqual(asked, [f"https://huggingface.co/api/models/{REPO}/revision/main"])
        self.assertFalse(hub.due(self.root, now=1000.0 + 3600))
        self.assertTrue(hub.due(self.root, now=1000.0 + hub.EVERY_S))
        self.assertTrue(hub.due(self.root, now=10.0))  # a clock set back: asked again
        # a new commit with the same files (the card changed): nothing to fetch
        answer["sha"] = "4" * 40
        self.assertFalse(hub.check(self.root, get=get, now=2000.0))
        self.assertEqual(models.read_hub(self.root)["repos"][REPO]["commit"], "4" * 40)

    def test_no_answer_records_nothing_and_keeps_what_was_known(self):
        from services.captions import hub

        def offline(url):
            raise OSError("no network")

        with self.assertLogs("services.captions.hub", "INFO"):
            self.assertFalse(hub.check(self.root, get=offline, now=1000.0))
        self.assertFalse((self.root / models.HUB_FILE).exists())
        self.assertTrue(hub.due(self.root, now=1000.0))
        hub.check(self.root, get=lambda url: self.answer(), now=1000.0)
        with self.assertLogs("services.captions.hub", "WARNING"):
            self.assertFalse(hub.check(self.root, get=lambda url: {"sha": 5}, now=99999.0))
        self.assertEqual(models.read_hub(self.root)["checked"], 1000)

    def test_the_hub_is_asked_with_the_app_s_generic_user_agent_only(self):
        from services.captions import hub

        seen = {}

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {}

        def get(url, **kwargs):
            seen.update(kwargs)
            return Response()

        from types import SimpleNamespace

        with mock.patch.object(hub, "requests", SimpleNamespace(get=get)):
            hub._get("https://huggingface.co/api/models/x/revision/main")
        self.assertEqual(seen["headers"], {"User-Agent": DEFAULT_USER_AGENT})
        self.assertEqual(seen["params"], {"blobs": "true"})


class TokenizersWheelTests(unittest.TestCase):
    def test_tokenizers_wheels_for_each_platform(self):
        cases = {
            ("darwin", "x86_64"): "macosx_10_12_x86_64",
            ("darwin", "arm64"): "macosx_11_0_arm64",
            ("win32", "AMD64"): "win_amd64",
            ("linux", "x86_64"): "manylinux_2_17_x86_64",
        }
        for (system, machine), tag in cases.items():
            with self.subTest(system=system, machine=machine):
                file = models.tokenizers_file(system, machine)
                self.assertTrue(file.path.startswith("tokenizers-0.23.3-cp310-abi3-"))
                self.assertIn(tag, file.path)
                self.assertEqual(file.extract, models.EXTRACT_WHEEL)
                self.assertTrue(file.url.startswith("https://files.pythonhosted.org/"))
                self.assertTrue(file.url.endswith("/" + file.path))
                self.assertEqual(len(file.sha256), 64)
        for system, machine in (("linux", "aarch64"), ("win32", "ARM64"), ("freebsd14", "amd64")):
            with self.subTest(system=system, machine=machine):
                with self.assertRaises(models.Unsupported):
                    models.tokenizers_file(system, machine)


class TierChoiceTests(unittest.TestCase):
    GB = 1024**3

    def setUp(self) -> None:
        # Every value is given: no benchmark runs, no memory is read.
        for name in ("cpu_score", "machine_score", "total_ram_bytes", "is_arm_mac"):
            patch = mock.patch.object(tier, name, side_effect=AssertionError(name))
            patch.start()
            self.addCleanup(patch.stop)

    def choose(self, override: str = "auto", **machine: Any) -> str:
        return tier.choose_tier(override, **machine)

    def test_a_fast_machine_with_the_memory_gets_the_large_tier(self):
        self.assertEqual(self.choose(score=1.0, ram=16 * self.GB, arm_mac=False), "large")
        self.assertEqual(self.choose(score=0.9, ram=16 * self.GB, arm_mac=False), "large")
        self.assertEqual(self.choose(score=0.85, ram=64 * self.GB, arm_mac=False), "small")
        self.assertEqual(self.choose(score=4.0, ram=8 * self.GB, arm_mac=False), "small")

    def test_an_arm_mac_counts_as_fast_but_needs_the_memory_too(self):
        self.assertEqual(self.choose(score=0.5, ram=16 * self.GB, arm_mac=True), "large")
        self.assertEqual(self.choose(score=0.5, ram=8 * self.GB, arm_mac=True), "small")

    def test_a_12_gb_machine_counts_though_it_reports_a_little_less(self):
        reported = int(11.7 * self.GB)
        self.assertEqual(self.choose(score=3.0, ram=reported, arm_mac=False), "large")
        self.assertEqual(self.choose(score=3.0, ram=0, arm_mac=False), "small")  # unknown

    def test_the_viewer_s_choice_wins(self):
        self.assertEqual(self.choose("small", score=9.0, ram=64 * self.GB, arm_mac=True), "small")
        self.assertEqual(self.choose("large", score=0.1, ram=4 * self.GB, arm_mac=False), "large")

    def test_while_translating_the_large_tier_wants_a_faster_machine(self):
        # 2.10: the 1.7B and the translator share the CPU
        self.assertEqual(tier.TRANSLATE_SMALL_BELOW, 1.5)
        machine = {"ram": 16 * self.GB, "arm_mac": False}
        self.assertEqual(self.choose(score=1.2, **machine), "large")
        self.assertEqual(self.choose(score=1.2, translating=True, **machine), "small")
        self.assertEqual(self.choose(score=0.99, translating=True, **machine), "small")
        self.assertEqual(self.choose(score=2.0, translating=True, **machine), "large")
        arm = {"ram": 16 * self.GB, "arm_mac": True}
        self.assertEqual(self.choose(score=0.5, translating=True, **arm), "large")  # as before
        self.assertEqual(self.choose("large", score=1.0, translating=True, **machine), "large")


class MachineTests(unittest.TestCase):
    def test_the_score_is_relative_to_the_reference_machine(self):
        tier.cpu_score.cache_clear()
        self.addCleanup(tier.cpu_score.cache_clear)
        reference = tier.REFERENCE_ROUND_S
        with (
            mock.patch.object(tier.os, "cpu_count", return_value=8),
            mock.patch.object(tier, "single_thread_round_s", return_value=reference),
        ):
            self.assertAlmostEqual(tier.cpu_score(), 1.0)
        tier.cpu_score.cache_clear()
        with (
            mock.patch.object(tier.os, "cpu_count", return_value=16),
            mock.patch.object(tier, "single_thread_round_s", return_value=reference / 2),
        ):
            self.assertAlmostEqual(tier.cpu_score(), 3.0)  # the model takes 6 of the 16
        tier.cpu_score.cache_clear()
        with (
            mock.patch.object(tier.os, "cpu_count", return_value=24),
            mock.patch.object(tier, "single_thread_round_s", return_value=reference / 0.35),
        ):
            # Many slow threads: the model gets 6 of them, about half the reference's speed.
            self.assertAlmostEqual(tier.cpu_score(), 0.525)
        self.assertEqual([tier.model_threads(n) for n in (2, 4, 8, 12, 64)], [2, 2, 4, 6, 6])

    def test_the_best_score_measured_on_this_computer_is_kept(self):
        # 2.9: measured as a film opened, the reference scored 0.81 (1.0 quiet): the small model.
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        env = mock.patch.dict(os.environ, {"QITV_CAPTIONS_DIR": folder})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(tier.machine_score.cache_clear)

        def run(measured):
            tier.machine_score.cache_clear()
            with mock.patch.object(tier, "cpu_score", return_value=measured):
                return tier.machine_score()

        self.assertEqual(run(1.0), 1.0)
        self.assertEqual(run(0.81), 1.0)  # a busy moment: the quiet one stands
        self.assertEqual(run(1.2), 1.2)
        self.assertEqual(run(0.9), 1.2)
        with mock.patch.object(tier, "_this_computer", return_value="another"):
            self.assertEqual(run(0.5), 0.5)  # a profile copied elsewhere measures anew
        self.assertEqual(models.space_used(Path(folder)), 0)  # nothing downloaded to tell
        with open(os.path.join(folder, tier.SPEED_FILE), "w") as f:
            f.write("{not json")
        self.assertEqual(run(0.7), 0.7)

    def test_two_callers_at_once_measure_once_and_the_gui_never_does(self):
        # 2.9, the review: the warm-up thread and the panel measured at once, each at half
        # speed: the reference machine scored 0.49 and was given the 0.6B.
        import threading
        import time

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        env = mock.patch.dict(os.environ, {"QITV_CAPTIONS_DIR": folder})
        env.start()
        self.addCleanup(env.stop)
        tier.machine_score.cache_clear()
        self.addCleanup(tier.machine_score.cache_clear)
        runs = []

        def measure():
            runs.append(1)
            time.sleep(0.1)
            return 1.0

        self.assertIsNone(tier.known_score())
        with mock.patch.object(tier, "cpu_score", side_effect=measure):
            threads = [threading.Thread(target=tier.machine_score) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
        self.assertEqual(len(runs), 1)
        self.assertEqual(tier.known_score(), 1.0)

    def test_linux_memory_is_read_from_meminfo(self):
        with tempfile.NamedTemporaryFile("w", suffix=".meminfo", delete=False) as f:
            f.write("MemFree:  100 kB\nMemTotal:       16303848 kB\n")
        self.addCleanup(os.unlink, f.name)
        self.assertEqual(tier._linux_ram(f.name), 16303848 * 1024)

    def test_this_machine_s_memory_is_known(self):
        self.assertGreater(tier.total_ram_bytes(), 1024**3)


if __name__ == "__main__":
    unittest.main()
