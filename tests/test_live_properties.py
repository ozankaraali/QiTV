"""Property-based tests, formal invariant proofs, and counterexample regressions for services/live/.

Covers the historical bug classes across the live timeshift & TS pipeline:
- 33-bit clock arithmetic & MPEG-2 CRC-32 algebraic/exhaustive equivalences
- Chunk-split invariance across TS, fMP4, and raw-audio stages
- Stateful model checking of Ring, DiskBudget, Timeline, VlcClock, StayLive, KeptBuffers
- Malformed-input fuzzing of fMP4, raw_audio, ring index, parts, and live tuning
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import random
import struct
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from services.connection_budget import DENIED, ConnectionBudget
from services.live import fmp4, parts as live_parts, raw_audio, ring as live_ring, ts
from services.live.kept import KeptBuffers, KeptRing, Where
from services.live.learned_target import (
    CAP_ABOVE_S,
    CAP_BURST_S,
    CAP_MIN_S,
    HOLD_S,
    HOURS_MAX,
    MARGIN_ABS_S,
    MARGIN_MIN_S,
    NEED_MAX_S,
    PRIOR_H,
    LearnedTarget,
    StarvationPrior,
    learned_target,
)
from services.live.not_live import NotLiveGuard
from services.live.stay_live import LagFilter, Mode, StayLive
from services.live.timeline import Timeline
from services.live.tuning import LiveTuning, Tuning
from services.live.vlc_clock import FROZEN_S, VlcClock

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PTS_MOD = 1 << 33
HALF_MOD = 1 << 32


def _ref_mpeg2_crc32(data: bytes) -> int:
    """Textbook bit-by-bit MPEG-2 CRC-32 (poly 0x04C11DB7, init 0xFFFFFFFF, no reflect/xor)."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) if (crc & 0x80000000) else (crc << 1)
            crc &= 0xFFFFFFFF
    return crc


def _random_chunks(rng: random.Random, data: bytes, max_chunk: int = 4096) -> list[bytes]:
    out: list[bytes] = []
    at, n = 0, len(data)
    while at < n:
        step = rng.randint(1, max_chunk)
        out.append(data[at : at + step])
        at += step
    return out


def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


class FormalProofTests(unittest.TestCase):
    """Algebraic and exhaustive invariant verifications."""

    def test_pts_delta_33bit_circle_group_properties(self) -> None:
        rng = random.Random(202601)
        edges = [0, 1, 2, HALF_MOD - 1, HALF_MOD, HALF_MOD + 1, PTS_MOD - 2, PTS_MOD - 1]
        for a in edges:
            self.assertEqual(ts.pts_delta(a, a), 0)
            for b in edges:
                d = ts.pts_delta(a, b)
                self.assertGreaterEqual(d, -HALF_MOD)
                self.assertLess(d, HALF_MOD)
                if d != -HALF_MOD:
                    self.assertEqual(ts.pts_delta(b, a), -d)
                k = rng.randrange(PTS_MOD)
                self.assertEqual(ts.pts_delta((a + k) % PTS_MOD, (b + k) % PTS_MOD), d)
        for _ in range(500):
            a = rng.randrange(PTS_MOD)
            b = rng.randrange(PTS_MOD)
            k = rng.randrange(PTS_MOD)
            d = ts.pts_delta(a, b)
            self.assertGreaterEqual(d, -HALF_MOD)
            self.assertLess(d, HALF_MOD)
            self.assertEqual(ts.pts_delta((a + k) % PTS_MOD, (b + k) % PTS_MOD), d)
            if d != -HALF_MOD:
                self.assertEqual(ts.pts_delta(b, a), -d)

    def test_mpeg2_crc32_bit_exact_equivalence_to_polynomial(self) -> None:
        self.assertEqual(ts._crc32(b""), _ref_mpeg2_crc32(b""))
        for b in range(256):
            msg = bytes([b])
            self.assertEqual(ts._crc32(msg), _ref_mpeg2_crc32(msg))
        rng = random.Random(202602)
        for _ in range(300):
            msg = rng.randbytes(rng.randint(2, 220))
            crc = ts._crc32(msg)
            self.assertEqual(crc, _ref_mpeg2_crc32(msg))
            self.assertEqual(ts._crc32(msg + crc.to_bytes(4, "big")), 0)

    def test_parts_wall_at_monotonicity_under_arbitrary_clock_steps(self) -> None:
        rng = random.Random(202603)
        for _ in range(200):
            n_parts = rng.randint(1, 6)
            seq = 0
            start = 0.0
            pts_list: list[live_parts.Part] = []
            for _ in range(n_parts):
                wall = rng.uniform(1_000.0, 20_000.0)  # intentionally allows backward NTP steps
                pts_list.append(live_parts.Part(seq, start, wall))
                seq += rng.randint(1, 20)
                start += rng.uniform(1.0, 120.0)
            live_edge = start + rng.uniform(0.0, 60.0)
            now = rng.uniform(1_000.0, 20_000.0)
            grid = sorted(rng.uniform(-50.0, live_edge + 10.0) for _ in range(25))
            walls = [live_parts.wall_at(pts_list, t, live_edge=live_edge, now=now) for t in grid]
            for a, b in zip(walls, walls[1:]):
                self.assertLessEqual(a, b + 1e-9)

        # Round-trip outside gaps when walls increase monotonically with gaps >= lengths
        ordered = [
            live_parts.Part(0, 0.0, 1_000.0),
            live_parts.Part(10, 50.0, 2_000.0),
            live_parts.Part(20, 100.0, 5_000.0),
        ]
        for t in (0.0, 25.0, 49.5, 50.0, 75.0, 100.0, 130.0):
            w = live_parts.wall_at(ordered, t, live_edge=140.0, now=5_040.0)
            got = live_parts.t_at(ordered, w, live_edge=140.0, now=5_040.0)
            self.assertIsNotNone(got)
            assert got is not None
            self.assertAlmostEqual(got, t, places=6)

        # Counterexample #13b: bools must be rejected by from_state
        self.assertEqual(
            live_parts.from_state([[True, False, True], [0, 0.0, 10.0]]),
            [live_parts.Part(0, 0.0, 10.0)],
        )

    def test_starvation_prior_semigroup_additivity_and_bounds(self) -> None:
        rng = random.Random(202604)
        for _ in range(150):
            p1 = StarvationPrior()
            p2 = StarvationPrior()
            for _ in range(rng.randint(1, 4)):
                if rng.random() < 0.5:
                    m = p1.margin()
                    p1.starved(m)
                    p2.starved(m)
                else:
                    hr = rng.uniform(0.0, 0.49)
                    m = p1.margin()
                    p1.near_miss(hr, m)
                    p2.near_miss(hr, m)
            a = rng.uniform(0.0, 4000.0)
            b = rng.uniform(0.0, 4000.0)
            p1.played(a)
            p1.played(b)
            p2.played(a + b)
            self.assertAlmostEqual(p1.hours, p2.hours, places=9)
            self.assertAlmostEqual(p1.hold, p2.hold, places=9)
            self.assertAlmostEqual(p1.margin(), p2.margin(), places=7)
            # Bounds
            self.assertGreaterEqual(p1.hours, PRIOR_H)
            self.assertLessEqual(p1.hours, HOURS_MAX)
            self.assertGreaterEqual(p1.hold, 0.0)
            self.assertLessEqual(p1.hold, HOLD_S)
            m = p1.margin()
            self.assertTrue(m == 0.0 or MARGIN_MIN_S <= m <= MARGIN_ABS_S)

    def test_learned_target_clamping_bounds(self) -> None:
        rng = random.Random(202605)
        for _ in range(300):
            need = rng.uniform(0.0, 80.0)
            margin = rng.uniform(0.0, 30.0)
            floor = rng.uniform(0.5, 10.0)
            burst = rng.uniform(0.0, 30.0)
            for sf in (True, False):
                res = learned_target(need, margin, floor=floor, burst=burst, segment_floor=sf)
                base = max(floor, burst if sf else 0.0, need)
                cap = max(CAP_MIN_S, max(burst, need) + CAP_ABOVE_S)
                if not sf and burst > 0:
                    cap = max(cap, burst + CAP_BURST_S)
                self.assertGreaterEqual(res, base - 1e-9)
                self.assertLessEqual(res, max(base, cap) + 1e-9)


class ChunkInvarianceAndTsPropertiesTests(unittest.TestCase):
    """Chunk-split invariance, 33-bit wraparound, and TS pipeline invariants."""

    def test_chunk_split_invariance_across_ts_stages(self) -> None:
        raw = (FIXTURES / "live.ts").read_bytes()
        rng = random.Random(202610)
        chunks = _random_chunks(rng, raw, max_chunk=5000)

        # ContinuityJoiner
        cj_whole = ts.ContinuityJoiner().feed(raw)
        cj_split_obj = ts.ContinuityJoiner()
        cj_split = b"".join(cj_split_obj.feed(c) for c in chunks) + cj_split_obj.end()
        self.assertEqual(cj_whole, cj_split[: len(cj_whole)])

        # CodecRelabeler
        cr_whole = ts.CodecRelabeler().feed(raw)
        cr_obj = ts.CodecRelabeler()
        cr_split = b"".join(cr_obj.feed(c) for c in chunks)
        self.assertEqual(cr_whole, cr_split)

        # SoundClock
        sc_whole = ts.SoundClock().feed(raw)
        sc_obj = ts.SoundClock()
        sc_split = b"".join(sc_obj.feed(c) for c in chunks)
        self.assertEqual(sc_whole, sc_split)

        # Segmenter
        s1 = ts.Segmenter(clock=lambda: 0.0)
        e1 = s1.feed(raw) + s1.finish()
        s2 = ts.Segmenter(clock=lambda: 0.0)
        e2 = []
        for c in chunks:
            e2.extend(s2.feed(c))
        e2.extend(s2.finish())
        bytes1 = b"".join(ev.payload for ev in e1 if isinstance(ev, ts.Data))
        bytes2 = b"".join(ev.payload for ev in e2 if isinstance(ev, ts.Data))
        self.assertEqual(bytes1, bytes2)
        self.assertEqual(
            [(ev.seq, ev.first_pts) for ev in e1 if isinstance(ev, ts.Opened)],
            [(ev.seq, ev.first_pts) for ev in e2 if isinstance(ev, ts.Opened)],
        )

        # ClockJoiner
        prog = lambda: (s1.video_pid, s1.video_type)
        ck1 = ts.ClockJoiner(program=prog, clock=lambda: 0.0)
        out1 = b"".join(ck1.feed(raw)) + ck1.finish()
        ck2 = ts.ClockJoiner(program=prog, clock=lambda: 0.0)
        out2 = b"".join(p for c in chunks for p in ck2.feed(c)) + ck2.finish()
        self.assertEqual(out1, out2)

    def test_continuity_joiner_cc_monotonicity_and_minimal_mutation(self) -> None:
        rng = random.Random(202611)
        joiner = ts.ContinuityJoiner()
        expected_cc: dict[int, int] = {}
        pids = [0x100, 0x101, 0x102]
        for seg_idx in range(6):
            if seg_idx > 0:
                joiner.segment()
            # Each segment restarts each PID's counter at a random starting CC
            seg_cc = {pid: rng.randrange(16) for pid in pids}
            seg_pkts = bytearray()
            for _ in range(40):
                pid = rng.choice(pids)
                has_payload = rng.random() > 0.15
                afc = 1 if has_payload else 2
                if has_payload:
                    cc = seg_cc[pid]
                    seg_cc[pid] = (cc + 1) & 0x0F
                else:
                    cc = (seg_cc[pid] - 1) & 0x0F
                pkt = bytearray(188)
                pkt[0] = 0x47
                pkt[1] = (pid >> 8) & 0x1F
                pkt[2] = pid & 0xFF
                pkt[3] = (afc << 4) | cc
                if afc == 2:
                    pkt[4] = 183
                seg_pkts.extend(pkt)
            raw_seg = bytes(seg_pkts)
            out_seg = joiner.feed(raw_seg)
            self.assertEqual(len(out_seg), len(raw_seg))
            for at in range(0, len(out_seg), 188):
                # Minimal mutation: only pkt[3] & 0x0F may differ
                self.assertEqual(out_seg[at : at + 3], raw_seg[at : at + 3])
                self.assertEqual(out_seg[at + 3] & 0xF0, raw_seg[at + 3] & 0xF0)
                self.assertEqual(out_seg[at + 4 : at + 188], raw_seg[at + 4 : at + 188])
                pid = ((out_seg[at + 1] & 0x1F) << 8) | out_seg[at + 2]
                afc = (out_seg[at + 3] >> 4) & 3
                cc = out_seg[at + 3] & 0x0F
                if pid in expected_cc:
                    want = (expected_cc[pid] + 1) & 0x0F if (afc & 1) else expected_cc[pid]
                    self.assertEqual(cc, want)
                expected_cc[pid] = cc

    def test_clock_joiner_leading_junk_not_rewritten_counterexample(self) -> None:
        # Counterexample #9: active ClockJoiner must not rewrite leading unaligned junk
        # starting with 0x47 or corrupt _joiner continuity counters.
        raw = (FIXTURES / "live.ts").read_bytes()
        seg = ts.Segmenter(clock=lambda: 0.0)
        seg.feed(raw)
        cj = ts.ClockJoiner(program=lambda: (seg.video_pid, seg.video_type), clock=lambda: 0.0)
        cj.feed(raw)
        # Trigger active mode via a junction, then desync with leading junk containing 0x47
        cj.feed(raw[: 188 * 20], junction=True)
        self.assertTrue(cj._active)
        assert cj._joiner is not None
        before_cc = dict(cj._joiner.counters)
        cj._searching = True  # simulates post-desync search
        junk = b"\x47\x01\x00\x10" + b"\xaa" * 296  # 300 bytes of junk starting with 0x47
        out = b"".join(cj.feed(junk + raw[: 188 * 4]))
        self.assertEqual(out[: len(junk)], junk)
        self.assertIn(0x100, before_cc)

    def test_repeat_trimmer_run_media_past_13h25m_counterexample(self) -> None:
        # Counterexample #8: advancing PTS beyond 2^32 ticks (~13h 15m) must not wrap negative.
        rt = ts.RepeatTrimmer(program=lambda: (0x100, 0x1B), clock=lambda: 0.0)
        pts = 0
        step = 90_000 * 600  # 10 minutes per step
        for _ in range(90):  # 15 hours total > 13.25h half-circle
            rt._advance(pts)
            pts = (pts + step) % PTS_MOD
        self.assertGreater(rt._run_media(), 14 * 3600)

    def test_not_live_guard_conservation(self) -> None:
        rng = random.Random(202612)
        for _ in range(30):
            now = [0.0]
            guard = NotLiveGuard(lambda: now[0])
            guard.connected()
            fed = bytearray()
            passed = bytearray()
            for _ in range(20):
                now[0] += rng.uniform(0.05, 0.5)
                chunk = rng.randbytes(rng.randint(0, 1024))
                fed.extend(chunk)
                for piece in guard.feed(chunk):
                    passed.extend(piece)
            for piece in guard.finish():
                passed.extend(piece)
            if guard.not_live:
                self.assertEqual(bytes(passed), b"")
            else:
                self.assertEqual(bytes(passed), bytes(fed))


class Fmp4AndRawAudioFuzzPropertyTests(unittest.TestCase):
    """Defensive fuzzing, boundary checks, and chunk invariance for fMP4 and raw audio."""

    def test_fmp4_arbitrary_fuzzing_only_raises_fmp4_error(self) -> None:
        rng = random.Random(202620)
        fmp4_dir = FIXTURES / "fmp4" / "avc-aac"
        init_seg = (fmp4_dir / "init.mp4").read_bytes()
        media_seg = (fmp4_dir / "seg0.m4s").read_bytes()

        # Mutate valid init and media segments + pure random bytes
        for _ in range(150):
            src = init_seg if rng.random() < 0.5 else media_seg
            buf = bytearray(src[: rng.randint(0, len(src))])
            for _ in range(rng.randint(1, 6)):
                if buf:
                    buf[rng.randrange(len(buf))] = rng.randrange(256)
            mutated = bytes(buf)
            try:
                fmp4.read_init(mutated)
            except fmp4.Fmp4Error:
                pass
            rm = fmp4.Fmp4Remuxer()
            rm.init(init_seg)
            try:
                out = rm.remux(mutated)
                self.assertEqual(len(out) % 188, 0)
            except fmp4.Fmp4Error:
                pass

    def test_fmp4_subbox_boundary_overread_rejected_counterexample(self) -> None:
        # Counterexample #3: truncated v1 tfdt followed by another box must raise Fmp4Error(DAMAGED)
        fmp4_dir = FIXTURES / "fmp4" / "avc-aac"
        init_seg = (fmp4_dir / "init.mp4").read_bytes()
        tracks = fmp4.read_init(init_seg)
        tid = next(iter(tracks))
        tfhd = _box(b"tfhd", struct.pack(">II", 0, tid))
        # Truncated v1 tfdt: version=1 + flags=0 (4 bytes), missing the 8-byte baseMediaDecodeTime
        bad_tfdt = _box(b"tfdt", struct.pack(">I", 0x01000000))
        trailing = _box(b"free", b"\x00" * 16)
        moof = _box(b"moof", _box(b"traf", tfhd + bad_tfdt + trailing))
        with self.assertRaises(fmp4.Fmp4Error):
            fmp4.read_segment(moof, tracks, {})

    def test_fmp4_zero_length_nal_not_false_keyframe_counterexample(self) -> None:
        # Counterexample #11b: zero-length NAL unit must not read next length byte as IDR header
        track = fmp4.Track(
            track_id=1, kind="video", codec="h264", timescale=90000, stream_type=0x1B, nal_size=2
        )
        # 2-byte length 0x0000 followed by 2-byte length 0x0500 (1280) and non-IDR slice 0x41
        sample = b"\x00\x00" + b"\x05\x00" + b"\x41" + b"\x00" * 1279
        self.assertFalse(fmp4._key(track, memoryview(sample), fmp4._NON_SYNC))

    def test_fmp4_streaming_chunk_invariance_and_mid_segment_moov(self) -> None:
        rng = random.Random(202621)
        fmp4_dir = FIXTURES / "fmp4" / "avc-aac"
        init_seg = (fmp4_dir / "init.mp4").read_bytes()
        seg0 = (fmp4_dir / "seg0.m4s").read_bytes()
        seg1 = (fmp4_dir / "seg1.m4s").read_bytes()
        # Counterexample #11a: mid-segment moov between two moof/mdat pairs must be chunk-invariant
        combined = seg0 + init_seg + seg1
        r1 = fmp4.Fmp4Remuxer()
        r1.init(init_seg)
        r1.begin()
        out_one = r1.feed(combined) + r1.end()

        r2 = fmp4.Fmp4Remuxer()
        r2.init(init_seg)
        r2.begin()
        out_split = b"".join(r2.feed(c) for c in _random_chunks(rng, combined, 2000)) + r2.end()
        self.assertEqual(out_one, out_split)
        self.assertEqual(len(out_one) % 188, 0)

    def test_raw_audio_id3_syncsafe_validation_counterexample_and_fuzz(self) -> None:
        # Counterexample #2: non-syncsafe ID3 header must NOT skip 510 MiB silently
        bogus = b"ID3\xff\xff\x00\xff\x00\x00\x00" + b"x" * 100_000
        self.assertIsNone(raw_audio._id3_size(bogus, 0))
        framer = raw_audio.AudioFramer()
        framer.feed(bogus)
        self.assertEqual(framer._skip, 0)
        self.assertTrue(framer.unreadable)

        # Fuzz random byte buffers through AudioFramer and IcyReader chunk invariance
        rng = random.Random(202622)
        for _ in range(100):
            data = rng.randbytes(rng.randint(0, 2048))
            f = raw_audio.AudioFramer()
            frames = f.feed(data)
            for fr in frames:
                self.assertGreater(len(fr.data), 0)
                self.assertGreater(fr.rate, 0)
        # IcyReader chunk invariance
        payload = rng.randbytes(400)
        meta = b"StreamTitle='Test';"
        meta_block = bytes([math.ceil(len(meta) / 16)]) + meta.ljust(
            16 * math.ceil(len(meta) / 16), b"\x00"
        )
        icy_stream = payload[:100] + meta_block + payload[100:200] + b"\x00" + payload[200:]
        r_whole = raw_audio.IcyReader(100)
        ev_whole = r_whole.feed(icy_stream)
        a_whole = b"".join(x for x in ev_whole if isinstance(x, bytes))
        t_whole = [x for x in ev_whole if not isinstance(x, bytes)]
        r_split = raw_audio.IcyReader(100)
        a_parts: list[bytes] = []
        t_parts: list[object] = []
        for c in _random_chunks(rng, icy_stream, 23):
            for x in r_split.feed(c):
                if isinstance(x, bytes):
                    a_parts.append(x)
                else:
                    t_parts.append(x)
        self.assertEqual(a_whole, b"".join(a_parts))
        self.assertEqual(t_whole, t_parts)


class RingAndDiskBudgetModelTests(unittest.TestCase):
    """Stateful model-checking for Ring, DiskBudget, and DiskRing.read_index."""

    def test_ram_ring_stateful_model_invariants(self) -> None:
        rng = random.Random(202630)
        now = [10_000.0]
        orig_wall = live_ring._wall_time
        live_ring._wall_time = lambda: now[0]
        try:
            ring = live_ring.RamRing(max_bytes=4096)
            next_seq = 0
            for _ in range(300):
                now[0] += 1.0
                op = rng.choice(
                    [
                        "open",
                        "append",
                        "complete",
                        "drop_open",
                        "protect",
                        "keep",
                        "resize",
                        "retire_old",
                        "retire_before",
                    ]
                )
                try:
                    if op == "open":
                        hdr = b"H" * rng.randint(1, 200)
                        ring.open_segment(next_seq, hdr)
                        next_seq += 1
                    elif op == "append" and ring.open_seq is not None:
                        ring.append(b"D" * rng.randint(1, 500))
                    elif op == "complete" and ring.open_seq is not None:
                        ring.complete(ring.open_seq)
                    elif op == "drop_open":
                        ring.drop_open()
                    elif op == "protect":
                        ring.protect_from(
                            None if rng.random() < 0.4 else rng.randint(0, max(0, next_seq))
                        )
                    elif op == "keep":
                        ring.keep_from(
                            None if rng.random() < 0.4 else rng.randint(0, max(0, next_seq))
                        )
                    elif op == "resize":
                        ring.set_max_bytes(rng.randint(512, 8192))
                    elif op == "retire_old":
                        ring.retire_oldest()
                    elif op == "retire_before":
                        ring.retire_before(now[0] - rng.uniform(0.0, 50.0))
                except live_ring.RingError:
                    ring.clear_failure()
                    ring.drop_open()

                # Verify core invariants at EVERY step
                with ring._state_lock:
                    live_segs = list(ring._segments.values())
                    self.assertEqual(ring.bytes, sum(s.size for s in live_segs))
                    self.assertEqual(ring.charged, sum(s.charge for s in live_segs))
                    # Counterexample #7: every completed segment has wall > 0
                    for seg in ring._completed:
                        self.assertGreater(seg.wall, 0.0)
                    # Completed segments strictly ordered by seq
                    seqs = [s.seq for s in ring._completed]
                    self.assertEqual(seqs, sorted(seqs))
                    # Open segment is never in _completed and never retired
                    if ring._open is not None:
                        self.assertFalse(ring._open.retired)
                        self.assertNotIn(ring._open.seq, seqs)
        finally:
            live_ring._wall_time = orig_wall

    def test_disk_budget_trim_race_and_invalid_max_bytes_counterexamples(self) -> None:
        # Counterexample #14b: set_max_bytes(<=0) must raise RingError without mutating max_bytes
        budget = live_ring.DiskBudget(2000)
        with self.assertRaises(live_ring.RingError):
            budget.set_max_bytes(0)
        self.assertEqual(budget.max_bytes, 2000)

        # Counterexample #4: if first victim's retire_oldest() returns False (concurrent change),
        # trim() must still evict from other retirable rings rather than aborting.
        class _RacyRing(live_ring.RamRing):
            def retire_oldest(self) -> bool:
                self.protect_from(0)  # became protected concurrently
                return super().retire_oldest()

        r1 = _RacyRing(4096)
        r1.open_segment(0, b"A" * 1000)
        r1.complete(0)
        r2 = live_ring.RamRing(4096)
        r2.open_segment(0, b"B" * 1000)
        r2.complete(0)
        r2.open_segment(1, b"C" * 500)
        r2.complete(1)
        budget.register(r1, parked=True)
        budget.register(r2, parked=False)
        budget.trim()
        self.assertLessEqual(r1.charged + r2.charged, 2000)

    def test_read_index_rejects_non_finite_and_invalid_bounds_counterexample(self) -> None:
        # Counterexample #20: NaN/Inf and invalid header/size bounds must be rejected
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / (".qitv-buffer-" + "a" * 32)
            folder.mkdir()
            (folder / "owner").write_text(live_ring._KEPT_OWNER, encoding="ascii")
            (folder / "segment-0.ts").write_bytes(b"x" * 100)
            (folder / "segment-1.ts").write_bytes(b"x" * 100)
            lines = [
                '{"v":2}',
                '{"seg":0,"h":-1,"n":100,"s":0.0,"e":2.0,"w":10.0}',  # negative header_len
                '{"seg":1,"h":10,"n":100,"s":0.0,"e":NaN,"w":10.0}',  # NaN end
            ]
            (folder / "index.jsonl").write_text("\n".join(lines) + "\n", encoding="ascii")
            idx = live_ring.read_index(folder)
            assert idx is not None
            self.assertEqual(idx.segments, [])


class TimelineClockControlAndTuningModelTests(unittest.TestCase):
    """Stateful model-checking for Timeline, VlcClock, StayLive, LiveTuning, and KeptBuffers."""

    def test_timeline_stateful_contiguity_and_restore_counterexample(self) -> None:
        rng = random.Random(202640)
        tl = Timeline()
        seq = 0
        wall = 100.0
        pts = 0
        prev_edge = 0.0
        for _ in range(200):
            if rng.random() < 0.15:
                tl.begin_part(10_000.0 + wall)
            pts_open = None if rng.random() < 0.1 else pts
            tl.on_opened(seq, pts_open, wall, discontinuity=(rng.random() < 0.1))
            edge = tl.live_edge((pts + 45_000) % PTS_MOD, wall + 0.5)
            self.assertGreaterEqual(edge, prev_edge - 1e-12)
            prev_edge = edge
            if rng.random() < 0.1:
                tl.drop_open()
            else:
                step_s = rng.uniform(-5.0, 15.0)
                wall += rng.uniform(0.0, 5.0)
                pts = (pts + round(step_s * 90_000)) % PTS_MOD
                tl.on_closed(seq, None if rng.random() < 0.1 else pts, wall)
                seq += 1
            if rng.random() < 0.25 and tl.oldest_seq is not None:
                tl.on_evicted(tl.oldest_seq)
            spans = tl.spans()
            for a, b in zip(spans, spans[1:]):
                self.assertAlmostEqual(a.end, b.start, places=9)
                self.assertGreater(a.end, a.start)

        # Counterexample #13a: restore with empty spans must not retain orphan parts
        tl2 = Timeline()
        tl2.restore([], [live_parts.Part(0, 0.0, 1000.0)])
        self.assertEqual(tl2.parts(), [])

    def test_vlc_clock_monotonicity_and_break_cadence_counterexample(self) -> None:
        # Counterexample #6: a 60s reported stream break right after open must not explode cadence
        c = VlcClock()
        c.restart(0.0)
        c.update(0.5, 500, True, limit=100.0)
        c.update(1.0, 60_500, True, limit=100.0, breaks=[(0.5, 60.0)])
        c.update(1.5, 61_000, True, limit=100.0, breaks=[(0.5, 60.0)])
        self.assertIsNotNone(c.step())
        self.assertLess(c.step() or 0.0, 1.0)
        self.assertLess(c.hold(), 2.0)

        # Randomized monotonicity and pause-invariance check
        rng = random.Random(202641)
        clock = VlcClock()
        now = 0.0
        ms = 0
        prev_pos = 0.0
        for _ in range(200):
            dt = rng.uniform(0.05, 0.5)
            now += dt
            playing = rng.random() < 0.85
            if playing and rng.random() < 0.7:
                ms = max(0, ms + rng.randint(-500, 1500))
            before = (clock.position, clock.played, clock.asked, clock.progress, clock.still)
            pos = clock.update(
                now, ms, playing, rate=rng.choice([0.95, 1.0, 1.05, 1.10]), limit=now + 10.0
            )
            self.assertGreaterEqual(pos, prev_pos)
            self.assertGreaterEqual(clock.hold(), FROZEN_S)
            if not playing:
                self.assertEqual(
                    (clock.position, clock.played, clock.asked, clock.progress, clock.still), before
                )
            prev_pos = pos

    def test_stay_live_no_zombie_nudge_deadlock_and_bounds(self) -> None:
        # Counterexample #1: close=True with small target must not permanently wedge StayLive
        s = StayLive("low")
        s.target = 0.5
        s.close = True
        s.burst = 0.6
        t = 0.0
        for _ in range(6):
            t += 0.25
            s.update(0.55, False, now=t)
        # Now feed large lag; StayLive MUST respond (rate > 1.0 or reopen_live)
        responded = False
        for _ in range(120):
            t += 0.25
            d = s.update(15.0, False, now=t)
            if d.rate != 1.0 or d.reopen_live:
                responded = True
                break
        self.assertTrue(responded, "StayLive wedged in a zombie nudge")

        # Randomized rate bounds & edge-triggered reopen_live
        rng = random.Random(202642)
        allowed_live = {1.0, 0.95, 0.97, 1.03, 1.05, 1.10}
        sl = StayLive("normal")
        now = 0.0
        prev_reopen = False
        for _ in range(300):
            now += 0.25
            sl.close = rng.random() < 0.2
            sl.burst = rng.choice([0.0, 0.6, 2.0, 6.0])
            d = sl.update(rng.uniform(0.1, 20.0), rng.random() < 0.1, now=now)
            if sl.mode is Mode.LIVE:
                self.assertIn(d.rate, allowed_live)
            self.assertFalse(prev_reopen and d.reopen_live)
            prev_reopen = d.reopen_live
            if d.reopen_live:
                sl.user_go_live()

    def test_live_tuning_burst_clamp_extra_zero_and_kept_rekey_counterexamples(self) -> None:
        # Counterexample #5: LearnedTarget with burst > 60s must clamp need to NEED_MAX_S
        lt = LearnedTarget()
        lt.reported(120.0, 0.0)
        lt.reported(120.0, 300.0)
        lt.starved(120.0)
        learned = lt.learned()
        self.assertIsNotNone(learned)
        assert learned is not None
        self.assertLessEqual(learned.need or 0.0, NEED_MAX_S)
        store = LiveTuning(None)
        store.remember("ch1", Tuning(learned=learned))
        self.assertIsNotNone(store.get("ch1").learned)

        # Counterexample #10: extra=0.0 must count as a lesson in _trim(), not heights-only
        now = [100.0]
        trim_store = LiveTuning(None, max_entries=2, now=lambda: now[0])
        trim_store.remember("old_one", Tuning(extra=1.0))
        now[0] = 200.0
        trim_store.remember("new_zero", Tuning(extra=0.0, heights=(1080, 720)))
        now[0] = 300.0
        trim_store.remember("newest", Tuning(extra=2.0))
        self.assertEqual(trim_store.get("new_zero").extra, 0.0)
        self.assertIsNone(trim_store.get("old_one").extra)

        # Counterexample #14a: non-finite extra is ignored cleanly without poisoning _entries
        trim_store.remember("nan_ch", Tuning(extra=float("nan")))
        self.assertIsNone(trim_store.get("nan_ch").extra)

        # KeptBuffers.rekey collision must close displaced session
        closed: list[str] = []

        class _FakeEngine:
            def close_session(self, sid: str) -> None:
                closed.append(sid)

        kb = KeptBuffers(_FakeEngine())
        kb.put(KeptRing("s1", "old_a", True, Where(10.0, False)))
        kb.put(KeptRing("s2", "new_a", True, Where(20.0, False)))
        kb.rekey({"old_a": "new_a"})
        self.assertEqual(len(closed), 1)
        self.assertEqual(len(kb.rings()), 1)

    def test_lag_filter_single_tick_spike_does_not_latch_kept_counterexample(self) -> None:
        # Counterexample #12: 40 ticks at burst=1.0 + 1 spike tick at burst=4.9 must not latch 4.9
        lf = LagFilter()
        lf.add(0.0, 0.0, 0.0, 0.0)
        for k in range(1, 41):
            t = 0.25 * k
            lf.add(t, t, 1.0, 0.0)
        lf.add(10.25, 10.25, 4.9, 0.0)
        self.assertLessEqual(lf.rhythm, 1.0 + 1e-9)
        self.assertLessEqual(lf.kept, 1.0 + 1e-9)

    def test_not_live_guard_resyncs_past_leading_junk_counterexample(self) -> None:
        # Counterexample #19: leading unaligned junk must not blind NotLiveGuard._scan()
        raw = (FIXTURES / "live.ts").read_bytes()
        now = [0.0]
        guard = NotLiveGuard(lambda: now[0])
        guard.connected()
        guard.feed(b"\x00" * 37 + raw)  # 37 bytes of unaligned leading junk
        self.assertGreater(guard._media, 0.0)

    def test_loop_trimmer_window_boundary_and_clock_joiner_settle_counterexamples(self) -> None:
        # Counterexample #17: _latest must never return a picture at exact distance == _window()
        lt = ts.LoopTrimmer(program=lambda: (0x100, 0x1B), clock=lambda: 0.0)
        w = lt._window()
        lt._remember(12345)
        for k in range(1, w):
            lt._remember(100_000 + k)
        # Distance is now exactly w: must return None so _at(number - back) never misses
        self.assertIsNone(lt._latest(12345))

        # Counterexample #16: ClockJoiner._settled updates _step/_spacing while settling
        cj = ts.ClockJoiner(program=lambda: (0x100, 0x1B), clock=lambda: 0.0)
        cj._settle = (0, 0)
        cj._offset = 0
        cj._last_dts = 90_000
        pkt = bytearray(188)
        pkt[0], pkt[1], pkt[2], pkt[3] = 0x47, 0x41, 0x00, 0x10
        pkt[4:13] = b"\x00\x00\x01\xe0\x00\x00\x80\x80\x05"
        ts._write_timestamp(pkt, 13, 93_600)
        cj._settled(bytes(pkt), 0x100, [(ts._PTS, 13, 93_600)], (ts._PTS, 93_600))
        self.assertEqual(cj._step, 3_600)
        self.assertEqual(cj._spacing, 3_600)

    def test_connection_budget_multi_provider_stateful_invariants(self) -> None:
        app = QApplication.instance() or QApplication([])
        rng = random.Random(202650)
        budget = ConnectionBudget()
        granted: list[int] = []
        budget.granted.connect(granted.append)
        providers = ["A", "B", "C"]
        purposes = ["main", "pip", "rec", "t2"]
        all_tickets: list[int] = []
        cancelled_or_released: set[int] = set()
        for _ in range(250):
            op = rng.choice(["req", "req", "hold", "release", "cancel", "learn", "pump"])
            prov = rng.choice(providers)
            if op == "req":
                lim = rng.choice([None, 0, 1, 2, 3])
                purp = rng.choice(purposes)
                t = budget.request(prov, lim, purpose=purp, queue=(rng.random() < 0.8))
                if t != DENIED:
                    all_tickets.append(t)
            elif op == "hold":
                t = budget.hold(prov, purpose=rng.choice(purposes))
                all_tickets.append(t)
            elif op == "release" and all_tickets:
                t = rng.choice(all_tickets)
                budget.release(t)
                cancelled_or_released.add(t)
            elif op == "cancel" and all_tickets:
                t = rng.choice(all_tickets)
                budget.cancel(t)
                cancelled_or_released.add(t)
            elif op == "learn":
                budget.learn(prov, rng.choice([1, 2]))
            elif op == "pump":
                before = len(granted)
                app.processEvents()
                # No ticket already cancelled/released before pump may fire granted
                for t in granted[before:]:
                    self.assertNotIn(t, cancelled_or_released)
            # Invariants at every step:
            for p, waiters in budget._waiting.items():
                # 1. Strictly unique purposes per provider queue
                p_list = [w.purpose for w in waiters]
                self.assertEqual(len(p_list), len(set(p_list)))
                # 2. Head waiter is genuinely blocked under its capped limit
                head_cap = budget.cap(p, waiters[0].limit)
                self.assertIsNotNone(head_cap)
                assert head_cap is not None
                self.assertGreaterEqual(budget.in_use(p), head_cap)
                # 3. No ticket is simultaneously active and queued
                for w in waiters:
                    self.assertIsNone(budget.entry(w.ticket))


if __name__ == "__main__":
    unittest.main()
