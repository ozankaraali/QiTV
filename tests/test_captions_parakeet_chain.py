"""The Turkish model read by QiTV's own chain, its attention decoder writing the words
(services.captions.parakeet_chain, and ParakeetReader with it)."""

from __future__ import annotations

from array import array
import ctypes
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Optional
import unittest
from unittest import mock

from services.captions import onnx_c, parakeet_chain
from services.captions.known_words import fold
from services.captions.parakeet_chain import (
    FRAME_S,
    Chain,
    Manifest,
    Reading,
    folder_for,
    interruptions,
    loops,
    rewritten,
    text_of,
)
from services.captions.parakeet_reading import ParakeetReader, _named
from services.captions.streaming import Word


def heard(*words: tuple[str, float, float]) -> list[Word]:
    return [Word(text, i, i, start, end) for i, (text, start, end) in enumerate(words)]


def shown(words: Optional[list[Word]]) -> list[tuple[str, float, float]]:
    assert words is not None
    return [(w.text, round(w.start, 3), round(w.end, 3)) for w in words]


class RewrittenTests(unittest.TestCase):
    def test_the_decoder_s_words_at_the_transducer_s_times(self) -> None:
        was = heard(("haberimi", 1.0, 1.4), ("gördün", 1.5, 1.9), ("sen", 2.0, 2.2))
        new = rewritten(was, ["Haberi", "mi", "gördün", "sen?"])
        # two words for one share its time by their letters; the others keep theirs
        self.assertEqual(
            shown(new),
            [("Haberi", 1.0, 1.3), ("mi", 1.3, 1.4), ("gördün", 1.5, 1.9), ("sen?", 2.0, 2.2)],
        )

    def test_a_word_that_differs_takes_its_word_s_time(self) -> None:
        was = heard(("Bir", 0.0, 0.2), ("ağrızası", 0.3, 0.9), ("var.", 1.0, 1.3))
        self.assertEqual(
            shown(rewritten(was, ["Bir", "arızası", "var."])),
            [("Bir", 0.0, 0.2), ("arızası", 0.3, 0.9), ("var.", 1.0, 1.3)],
        )

    def test_one_word_for_two_takes_both_times(self) -> None:
        was = heard(("ne", 0.0, 0.2), ("ydi", 0.2, 0.5), ("o", 0.6, 0.7), ("ses", 0.8, 1.0))
        self.assertEqual(
            shown(rewritten(was, ["neydi", "o", "ses"])),
            [("neydi", 0.0, 0.5), ("o", 0.6, 0.7), ("ses", 0.8, 1.0)],
        )

    def test_a_word_only_the_transducer_has_goes(self) -> None:
        was = heard(("evet", 0.0, 0.3), ("ıı", 0.4, 0.5), ("geldim", 0.6, 1.0), ("ben", 1.1, 1.3))
        self.assertEqual(
            shown(rewritten(was, ["Evet,", "geldim", "ben."])),
            [("Evet,", 0.0, 0.3), ("geldim", 0.6, 1.0), ("ben.", 1.1, 1.3)],
        )

    def test_a_word_only_the_decoder_has_takes_the_pause_it_falls_in(self) -> None:
        was = heard(("geldim", 0.0, 0.4), ("eve", 1.0, 1.3), ("dün", 1.4, 1.6))
        new = rewritten(was, ["geldim", "ben", "eve", "dün"])
        # 0.6 s of pause, of which a word takes INSERT_S at most
        self.assertEqual(shown(new)[1], ("ben", 0.4, 0.4 + parakeet_chain.INSERT_S))
        self.assertEqual(shown(new)[2], ("eve", 1.0, 1.3))

    def test_with_no_pause_it_shares_the_time_of_the_word_before(self) -> None:
        was = heard(("geldim", 0.0, 0.6), ("eve", 0.6, 0.9), ("dün", 1.0, 1.2))
        self.assertEqual(
            shown(rewritten(was, ["geldim", "ben", "eve", "dün"])),
            [("geldim", 0.0, 0.4), ("ben", 0.4, 0.6), ("eve", 0.6, 0.9), ("dün", 1.0, 1.2)],
        )

    def test_at_the_start_it_shares_the_time_of_the_word_after(self) -> None:
        was = heard(("geldim", 1.0, 1.6), ("eve", 1.7, 1.9), ("dün", 2.0, 2.2))
        new = rewritten(was, ["Ben", "geldim", "eve", "dün"])
        self.assertEqual(shown(new)[:2], [("Ben", 1.0, 1.2), ("geldim", 1.2, 1.6)])
        self.assertEqual(shown(new)[2:], [("eve", 1.7, 1.9), ("dün", 2.0, 2.2)])

    def test_at_the_end_it_shares_the_time_of_the_last_word(self) -> None:
        was = heard(("geldim", 0.0, 0.4), ("eve", 0.5, 0.9))
        self.assertEqual(
            shown(rewritten(was, ["geldim", "eve", "dün"])),
            [("geldim", 0.0, 0.4), ("eve", 0.5, 0.7), ("dün", 0.7, 0.9)],
        )

    def test_the_times_stay_in_order(self) -> None:
        was = heard(*[(f"s{i}", i * 0.5, i * 0.5 + 0.4) for i in range(12)])
        texts = ["önce"] + [f"s{i}" for i in range(5)] + ["x", "y", "z"]
        texts += [f"s{i}" for i in range(7, 12)] + ["sonra"]
        new = rewritten(was, texts)
        assert new is not None
        self.assertEqual([w.text for w in new], texts)
        for before, after in zip(new, new[1:]):
            self.assertLessEqual(before.start, before.end)
            self.assertLessEqual(before.end, after.start + 1e-9)

    def test_a_long_stretch_that_differs_stays_the_transducer_s(self) -> None:
        said = "daha çok düşünüyorum ben mi ileri gidiyorum abla sen de biliyorsun bunu"
        was = heard(*[(w, i * 0.4, i * 0.4 + 0.3) for i, w in enumerate(said.split())])
        # the decoder wrote something else after "düşünüyorum", and a mark further on
        other = "daha çok düşünüyorum yarın akşam bize gelecek misiniz diye sordum"
        new = rewritten(was, (other + " abla sen de biliyorsun bunu.").split())
        assert new is not None
        self.assertEqual(
            [w.text for w in new],
            (said.rsplit(" ", 1)[0] + " bunu.").split(),  # the stretch is not taken; the mark is
        )
        self.assertEqual(shown(new)[3], ("ben", 1.2, 1.5))

    def test_a_decoder_that_goes_round_wrote_nothing(self) -> None:
        said = "daha çok düşünüyorum ben mi ileri gidiyorum abla sen de biliyorsun bunu"
        was = heard(*[(w, i * 0.4, i * 0.4 + 0.3) for i, w in enumerate(said.split())])
        # (41 minutes of TV, once: 28 words nobody said after the ones that were)
        loop = "daha çok düşünüyorum ileri gidiyorsun abla bak ileri gidiyorsun abla bak ileri"
        self.assertIsNone(rewritten(was, (loop + " abla sen de biliyorsun bunu.").split()))
        # ... but words that were said again are words: the transducer heard them twice too
        twice = heard(
            *[(w, i * 0.4, i * 0.4 + 0.3) for i, w in enumerate("gel buraya gel buraya".split())]
        )
        self.assertEqual(
            [w.text for w in rewritten(twice, "Gel buraya, gel buraya!".split()) or []],
            "Gel buraya, gel buraya!".split(),
        )

    def test_going_round(self) -> None:
        self.assertTrue(loops("hey hey hey".split()))
        self.assertTrue(loops("a b c ileri gidiyorsun abla bak ileri gidiyorsun abla bak".split()))
        self.assertFalse(loops("hey hey".split()))
        self.assertFalse(loops("gel buraya sen de gel".split()))
        self.assertFalse(loops([]))

    def test_four_words_for_three_are_taken_five_for_three_are_not(self) -> None:
        said = "a b c d e f g h i j k l".split()
        was = heard(*[(w, i * 0.4, i * 0.4 + 0.3) for i, w in enumerate(said)])

        def texts(written: str) -> list[str]:
            new = rewritten(was, written.split())
            assert new is not None
            return [w.text for w in new]

        self.assertEqual(texts("a b x y z w f g h i j k l"), "a b x y z w f g h i j k l".split())
        self.assertEqual(texts("a b x y z w v f g h i j k l"), said)
        # four of the transducer's words are more than a stretch
        self.assertEqual(texts("a b x y z w g h i j k l"), said)

    def test_a_reading_of_something_else_stays_as_heard(self) -> None:
        said = "bu akşam yağmur var mı".split()
        was = heard(*[(w, i * 0.4, i * 0.4 + 0.3) for i, w in enumerate(said)])
        new = rewritten(was, "teşekkür ederim izlediğiniz için hoşça kalın".split())
        self.assertEqual([w.text for w in new or []], said)
        # ... and one that lost most of what was said
        self.assertEqual([w.text for w in rewritten(was, ["bu"]) or []], said)

    def test_a_word_alone_is_the_decoder_s(self) -> None:
        was = heard(("Tamamdı.", 0.0, 0.5))
        self.assertEqual(shown(rewritten(was, ["Tamamdır."])), [("Tamamdır.", 0.0, 0.5)])

    def test_nothing_gives_nothing(self) -> None:
        self.assertIsNone(rewritten([], ["a"]))
        self.assertIsNone(rewritten(heard(("a", 0.0, 0.1)), []))
        self.assertIsNone(rewritten(heard(("a", 0.0, 0.1)), [""]))


class TextTests(unittest.TestCase):
    PIECES = ["<pad>", "<s>", "</s>", "<unk>", "▁Haber", "i", "▁mi", "▁gördün", "?"]

    def test_pieces_join_into_words_at_their_marks(self) -> None:
        self.assertEqual(text_of(self.PIECES, [4, 5, 6, 7, 8]), "Haberi mi gördün?")

    def test_the_special_pieces_and_unknown_ids_are_left_out(self) -> None:
        self.assertEqual(text_of(self.PIECES, [1, 4, 3, 5, 0, 99, 2]), "Haberi")

    def test_a_speaker_s_break_is_a_dash_on_the_word_before(self) -> None:
        self.assertEqual(interruptions("gitti-- sonra geldi"), "gitti— sonra geldi")
        self.assertEqual(interruptions("ettiyse--"), "ettiyse—")


class FolderTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.turkish = Path(temp.name)
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop(parakeet_chain.SWITCH, None)
        os.environ.pop(parakeet_chain.FOLDER_ENV, None)

    def manifest(self, folder: Path, **changes: Any) -> None:
        body = {
            "version": 1,
            "encoder_size": 5,
            "encoder_sha256": "ab" * 32,
            "features": "features.onnx",
            "frames": "frames.int8.onnx",
            "step": "step.int8.onnx",
            "start": 1,
            "end": 2,
        }
        body.update(changes)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / parakeet_chain.MANIFEST).write_text(json.dumps(body), encoding="utf-8")

    def test_without_the_decoder_s_files_there_is_none(self) -> None:
        self.assertIsNone(folder_for(self.turkish))

    def test_the_decoder_is_in_the_model_s_folder(self) -> None:
        self.manifest(self.turkish / parakeet_chain.FOLDER)
        self.assertEqual(folder_for(self.turkish), self.turkish / parakeet_chain.FOLDER)

    def test_switched_off_there_is_none(self) -> None:
        self.manifest(self.turkish / parakeet_chain.FOLDER)
        os.environ[parakeet_chain.SWITCH] = "off"
        self.assertIsNone(folder_for(self.turkish))

    def test_a_developer_s_folder_elsewhere(self) -> None:
        elsewhere = self.turkish / "elsewhere"
        self.manifest(elsewhere)
        os.environ[parakeet_chain.FOLDER_ENV] = str(elsewhere)
        self.assertEqual(folder_for(self.turkish), elsewhere)

    def test_the_manifest_names_the_encoder_the_decoder_reads(self) -> None:
        folder = self.turkish / parakeet_chain.FOLDER
        self.manifest(folder)
        manifest = Manifest.read(folder)
        self.assertEqual(
            (manifest.frames, manifest.start, manifest.end), ("frames.int8.onnx", 1, 2)
        )
        encoder = self.turkish / "encoder.int8.onnx"
        self.assertFalse(manifest.reads(encoder))  # not there
        encoder.write_bytes(b"12345")
        self.assertTrue(manifest.reads(encoder))
        encoder.write_bytes(b"123456")
        self.assertFalse(manifest.reads(encoder))  # another size: another encoder
        # one of the Hub's newer files is told by its folder, its sha256's first 16
        newer = self.turkish / "hub" / ("cd" * 8) / "encoder.int8.onnx"
        newer.parent.mkdir(parents=True)
        newer.write_bytes(b"12345")
        self.assertFalse(manifest.reads(newer))
        same = self.turkish / "hub" / ("ab" * 8) / "encoder.int8.onnx"
        same.parent.mkdir(parents=True)
        same.write_bytes(b"12345")
        self.assertTrue(manifest.reads(same))

    def test_another_version_s_manifest_or_a_path_in_it_is_refused(self) -> None:
        folder = self.turkish / parakeet_chain.FOLDER
        self.manifest(folder, version=2)
        with self.assertRaises(ValueError):
            Manifest.read(folder)
        self.manifest(folder, step="../step.onnx")
        with self.assertRaises(ValueError):
            Manifest.read(folder)


# ---- the chain itself, on graphs that are scripts ---------------------------------------------

WIDTH, STATE = 3, 5  # an encoder frame's numbers; the predictor's state
VOCABULARY = ["▁a", "b", "▁c", "<blk>"]
BLANK = 3


class _Value:
    """What the binding's Value is to the chain."""

    def __init__(self, shape: tuple = (), data: Any = None, note: str = "") -> None:
        self.shape = shape
        self.data = data
        self.note = note
        self.released = False
        self._cell = ctypes.c_int64(int(data) if isinstance(data, int) else 0)

    def floats(self) -> array:
        return array("f", self.data)

    def address(self) -> int:
        return ctypes.addressof(self._cell)

    def release(self) -> None:
        self.released = True


class _Api:
    def __init__(self) -> None:
        self.made: list[_Value] = []

    def tensor(self, data: Any, shape: tuple, kind: int) -> _Value:
        value = _Value(tuple(shape), data, f"tensor:{kind}")
        self.made.append(value)
        return value


class _Graphs:
    """Six scripted graphs. The encoder gives `frames` frames, frame t's first number t; the
    joiner says at frame t, after n pieces, what `script[(t, n)]` says (a piece, the place in
    DURATIONS), else a blank that stays; the step graph gives `best` one after the other."""

    def __init__(self, frames: int, script: dict, best: list[int]) -> None:
        self.frames, self.script, self.best = frames, script, list(best)
        self.pieces = 0
        self.out: list[_Value] = []
        self.steps: list[tuple] = []
        self.sessions: dict[str, Any] = {}
        self.configs: dict[str, Any] = {}

    def session(self, api: Any, path: Any, threads: int = 2, **kw: Any) -> Any:
        graphs, name = self, Path(path).name
        self.configs[name] = (threads, kw.get("config"))

        class Session:
            inputs = {
                "features.onnx": ["samples"],
                "encoder.int8.onnx": ["audio_signal", "length"],
                "decoder.int8.onnx": ["targets", "target_length", "states.1", "onnx::Slice_3"],
                "joiner.int8.onnx": ["encoder_outputs", "decoder_outputs"],
                "frames.int8.onnx": ["encoded"],
                "step.int8.onnx": ["token", "at", "own_k", "own_v", "mem_k", "mem_v"],
            }[name]
            outputs = {
                "features.onnx": ["features", "length"],
                "encoder.int8.onnx": ["outputs", "encoded_lengths"],
                "decoder.int8.onnx": ["outputs", "prednet_lengths", "states", "162"],
                "joiner.int8.onnx": ["outputs"],
                "frames.int8.onnx": ["mem_k", "mem_v"],
                "step.int8.onnx": ["logits", "best", "new_own_k", "new_own_v"],
            }[name]

            def select(self, names: Any) -> list[str]:
                return list(names)

            def input_shape(self, index: int) -> tuple:
                shapes = {
                    ("joiner.int8.onnx", 0): (-1, WIDTH, -1),
                    ("step.int8.onnx", 2): (2, 2, -1, 4),
                    ("decoder.int8.onnx", 2): (2, -1, STATE),
                }
                return shapes[(name, index)], onnx_c.FLOAT

            def run(self, inputs: Any, outputs: Any = None) -> list[_Value]:
                made = getattr(graphs, "_" + name.split(".")[0])(list(inputs), outputs)
                graphs.out += made
                return made

        self.sessions[name] = Session()
        return self.sessions[name]

    def _features(self, inputs: list, outputs: Any) -> list[_Value]:
        return [_Value(note="features"), _Value(note="length")]

    def _encoder(self, inputs: list, outputs: Any) -> list[_Value]:
        assert [v.note for v in inputs] == ["features", "length"] and outputs == ["outputs"]
        rows = [float(t) for t in range(self.frames)] + [0.0] * (self.frames * (WIDTH - 1))
        return [_Value((1, WIDTH, self.frames), rows, "encoded")]

    def _decoder(self, inputs: list, outputs: Any) -> list[_Value]:
        assert outputs == ["outputs", "states", "162"]
        token = inputs[0].data[0]
        if token != BLANK:
            self.pieces += 1
            # the states of the run before go in again
            assert [v.note for v in inputs[2:]] == [f"h{self.pieces - 1}", f"c{self.pieces - 1}"]
        n = self.pieces
        return [_Value(note=f"said{n}"), _Value(note=f"h{n}"), _Value(note=f"c{n}")]

    def _joiner(self, inputs: list, outputs: Any) -> list[_Value]:
        frame, said = inputs
        assert said.note == f"said{self.pieces}" and not said.released
        t = int(frame.data[0])
        piece, moves = self.script.get((t, self.pieces), (BLANK, 0))
        scores = [0.0] * (len(VOCABULARY) + 5)
        scores[piece] = 1.0
        scores[len(VOCABULARY) + moves] = 1.0
        return [_Value(data=scores, note="scores")]

    def _frames(self, inputs: list, outputs: Any) -> list[_Value]:
        assert [v.note for v in inputs] == ["encoded"]
        return [_Value(note="mem_k"), _Value(note="mem_v")]

    def _step(self, inputs: list, outputs: Any) -> list[_Value]:
        assert outputs == ["best", "new_own_k", "new_own_v"]
        token, at, own_k, own_v, mem_k, mem_v = inputs
        assert not any(v.released for v in inputs)
        self.steps.append((token.data, at.data[0], own_k.note, own_k.shape, mem_k.note))
        n = len(self.steps)
        return [_Value(data=self.best.pop(0)), _Value(note=f"k{n}"), _Value(note=f"v{n}")]


class ChainTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.turkish = Path(temp.name)
        self.folder = self.turkish / parakeet_chain.FOLDER
        self.folder.mkdir()
        (self.turkish / "encoder.int8.onnx").write_bytes(b"12345")
        tokens = "".join(f"{piece} {i}\n" for i, piece in enumerate(VOCABULARY))
        (self.turkish / "tokens.txt").write_text(tokens, encoding="utf-8")
        pieces = ["<pad>", "<s>", "</s>", "<unk>", "▁Ab", "▁c", ".", "--"]
        (self.folder / parakeet_chain.PIECES).write_text("\n".join(pieces) + "\n", encoding="utf-8")
        self.manifest()

    def manifest(self, size: int = 5) -> None:
        body = {
            "version": 1,
            "encoder_size": size,
            "encoder_sha256": "ab" * 32,
            "features": "features.onnx",
            "frames": "frames.int8.onnx",
            "step": "step.int8.onnx",
        }
        (self.folder / parakeet_chain.MANIFEST).write_text(json.dumps(body), encoding="utf-8")

    def chain(self, graphs: _Graphs) -> tuple[Chain, _Api]:
        api = _Api()
        with (
            mock.patch.object(onnx_c, "find_library", return_value=Path("lib")),
            mock.patch.object(onnx_c, "Api", return_value=api),
            mock.patch.object(onnx_c, "Session", graphs.session),
        ):
            chain = Chain(
                self.folder,
                encoder=self.turkish / "encoder.int8.onnx",
                predictor=self.turkish / "decoder.int8.onnx",
                joiner=self.turkish / "joiner.int8.onnx",
                tokens=self.turkish / "tokens.txt",
                threads=2,
            )
        return chain, api

    SCRIPT = {
        (0, 0): (0, 0),  # "▁a" at frame 0, staying there
        (0, 1): (1, 2),  # "b" at frame 0 too, then two frames on
        # frame 2: nothing, and no move said: one frame on
        (3, 2): (2, 4),  # "▁c" at frame 3, four frames on: past the end
    }

    def test_the_transducer_s_pieces_with_their_frames(self) -> None:
        graphs = _Graphs(5, self.SCRIPT, [4, 5, 6, 2])
        chain, _api = self.chain(graphs)
        reading = chain.read(array("f", bytes(4 * 16000)))
        self.assertEqual(reading.tokens, ["▁a", "b", "▁c"])
        self.assertEqual(reading.timestamps, [0.0, 0.0, 3 * FRAME_S])
        self.assertEqual(reading.durations, [0.0, 2 * FRAME_S, 4 * FRAME_S])
        self.assertEqual(reading.text, "ab c")

    def test_the_decoder_writes_until_its_end_piece(self) -> None:
        graphs = _Graphs(5, self.SCRIPT, [4, 5, 6, 2])
        chain, _api = self.chain(graphs)
        reading = chain.read(array("f", bytes(4 * 16000)))
        self.assertEqual(reading.written, "Ab c.")
        # the start piece first, then each step's own choice; the places count up; what a
        # step gave of its own pieces goes into the next
        self.assertEqual([step[1] for step in graphs.steps], [0, 1, 2, 3])
        self.assertEqual(list(graphs.steps[0][0]), [1])
        self.assertEqual([step[0] for step in graphs.steps[1:]], [4, 5, 6])
        self.assertEqual([step[2] for step in graphs.steps[1:]], ["k1", "k2", "k3"])
        self.assertEqual(graphs.steps[0][3], (2, 2, 0, 4))  # none of its own yet

    def test_nothing_of_a_reading_is_left_with_the_runtime(self) -> None:
        graphs = _Graphs(5, self.SCRIPT, [4, 5, 6, 2])
        chain, api = self.chain(graphs)
        made = len(api.made)  # the chain's own tensors: they stay
        chain.read(array("f", bytes(4 * 16000)))
        self.assertTrue(all(value.released for value in graphs.out))
        self.assertTrue(all(value.released for value in api.made[made:]))
        self.assertFalse(any(value.released for value in api.made[:made]))

    def test_a_decoder_that_does_not_end_wrote_nothing(self) -> None:
        graphs = _Graphs(5, self.SCRIPT, [4] * 500)
        chain, _api = self.chain(graphs)
        reading = chain.read(array("f", bytes(4 * 16000)))
        self.assertEqual((reading.text, reading.written), ("ab c", ""))
        # three pieces heard in a second of sound: no more than twice that and PIECES_MORE
        self.assertEqual(len(graphs.steps), 2 * 3 + parakeet_chain.PIECES_MORE)
        self.assertTrue(all(value.released for value in graphs.out))

    def test_where_the_transducer_wrote_nothing_the_decoder_is_not_asked(self) -> None:
        graphs = _Graphs(5, {}, [4, 2])
        chain, _api = self.chain(graphs)
        reading = chain.read(array("f", bytes(4 * 16000)))
        self.assertEqual((reading.tokens, reading.written, graphs.steps), ([], "", []))

    def test_no_more_than_so_many_pieces_at_a_frame(self) -> None:
        script = {(0, n): (1, 0) for n in range(50)}  # "b" for ever, never moving on
        graphs = _Graphs(2, script, [2])
        chain, _api = self.chain(graphs)
        reading = chain.read(array("f", bytes(4 * 16000)))
        self.assertEqual(len(reading.tokens), parakeet_chain.MOST_AT_A_FRAME)

    def test_too_little_sound_is_not_read(self) -> None:
        graphs = _Graphs(5, self.SCRIPT, [2])
        chain, _api = self.chain(graphs)
        self.assertEqual(chain.read(array("f", bytes(4 * 100))), Reading([], [], []))
        self.assertEqual(graphs.out, [])

    def test_warming_runs_the_decoder_s_graphs_too(self) -> None:
        graphs = _Graphs(5, {}, [4, 4])
        chain, _api = self.chain(graphs)
        chain.warm()
        self.assertEqual(len(graphs.steps), 2)

    def test_the_two_thread_graphs_do_not_spin(self) -> None:
        graphs = _Graphs(5, self.SCRIPT, [2])
        self.chain(graphs)
        calm = {"session.intra_op.allow_spinning": "0"}
        self.assertEqual(graphs.configs["encoder.int8.onnx"], (2, calm))
        self.assertEqual(graphs.configs["frames.int8.onnx"], (2, calm))
        self.assertEqual(graphs.configs["step.int8.onnx"], (1, None))

    def test_a_decoder_trained_on_another_encoder_is_refused(self) -> None:
        self.manifest(size=6)
        with self.assertRaises(ValueError):
            self.chain(_Graphs(5, self.SCRIPT, [2]))

    def test_another_graph_in_a_file_s_place_is_refused(self) -> None:
        graphs = _Graphs(5, self.SCRIPT, [2])
        session = graphs.session

        def other(api: Any, path: Any, threads: int = 2, **kw: Any) -> Any:
            made = session(api, path, threads, **kw)
            if Path(path).name == "step.int8.onnx":
                type(made).inputs = ["token", "own_k", "own_v", "mem_k", "mem_v"]
            return made

        graphs.session = other  # type: ignore[method-assign]
        with self.assertRaises(ValueError):
            self.chain(graphs)


# ---- the reader with it -------------------------------------------------------------------------


class _Sherpa:
    """sherpa-onnx as far as the reader asks: counts the recognizers it makes."""

    def __init__(self, result: Any = None) -> None:
        self.loaded = 0
        outer = self

        class Recognizer:
            def create_stream(self) -> Any:
                return mock.Mock(result=result)

            def decode_stream(self, stream: Any) -> None:
                pass

        class OfflineRecognizer:
            @staticmethod
            def from_transducer(**kwargs: Any) -> Any:
                outer.loaded += 1
                return Recognizer()

        self.OfflineRecognizer = OfflineRecognizer


class _FakeChain:
    def __init__(self, reading: Reading) -> None:
        self.reading = reading
        self.warmed = 0
        self.reads = 0
        self.fail = False

    def warm(self) -> None:
        self.warmed += 1

    def read(self, samples: array, **kw: Any) -> Reading:
        if self.fail:
            raise RuntimeError("the runtime said no")
        self.reads += 1
        return self.reading


class _Listed:
    """A word list of the words given (services.captions.known_words.KnownWords' part here)."""

    def __init__(self, *words: str) -> None:
        self.words = set(words)

    def doubtful(self, word: str) -> bool:
        return fold(word) not in self.words

    def common(self, word: str) -> bool:
        return fold(word) in self.words


def _reading(written: str) -> Reading:
    # "haberimi gördün" as the transducer writes it, a piece every 0.4 s
    tokens = ["▁haber", "imi", "▁gördün"]
    return Reading(tokens, [0.4, 0.8, 1.2], [0.32, 0.32, 0.32], "haberimi gördün", written)


class ReaderWithAttentionTests(unittest.TestCase):
    def reader(self, reading: Reading, sherpa: Optional[_Sherpa] = None) -> tuple[Any, Any, Any]:
        sherpa = sherpa or _Sherpa()
        chain = _FakeChain(reading)
        with mock.patch.object(parakeet_chain, "Chain", return_value=chain) as made:
            with self.assertLogs("services.captions.parakeet_reading", "INFO"):
                reader = ParakeetReader(
                    sherpa, Path("/models/tr"), attention=Path("/models/tr/attention")
                )
        self.made = made
        return reader, chain, sherpa

    def test_the_decoder_s_words_come_with_the_transducer_s_times(self) -> None:
        reader, chain, sherpa = self.reader(_reading("Haberi mi gördün?"))
        self.assertTrue(reader.attention)
        self.assertEqual(sherpa.loaded, 0)  # sherpa-onnx holds no second copy of the model
        kwargs = self.made.call_args.kwargs
        self.assertEqual(kwargs["encoder"], Path("/models/tr/encoder.int8.onnx"))
        self.assertEqual(kwargs["predictor"], Path("/models/tr/decoder.int8.onnx"))
        words = reader.transcribe_words(array("f", bytes(4 * 16000)), offset=10.0)
        self.assertEqual([w.text for w in words], ["Haberi", "mi", "gördün?"])
        self.assertAlmostEqual(words[0].start, 10.24)  # the transducer's first piece, as before
        # "haberimi" was said from 10.24 to 11.04: the two words in its place share that
        self.assertAlmostEqual(words[1].start, 10.84)
        self.assertAlmostEqual(words[1].end, 11.04)
        self.assertAlmostEqual(words[2].start, 11.04)
        self.assertEqual((reader.decoded, reader.refused), (1, 0))
        self.assertEqual(reader.transcribe(array("f", bytes(4 * 16000))), "Haberi mi gördün?")

    def test_a_reading_of_something_else_stays_the_transducer_s(self) -> None:
        reader, _chain, _sherpa = self.reader(_reading("Altyazı ekibi teşekkür eder izlediniz"))
        words = reader.transcribe_words(array("f", bytes(4 * 16000)))
        self.assertEqual([w.text for w in words], ["haberimi", "gördün"])
        self.assertEqual((reader.decoded, reader.refused), (1, 0))

    def listed(self, written: str, *words: str) -> tuple[Any, _FakeChain]:
        chain = _FakeChain(_reading(written))
        with mock.patch.object(parakeet_chain, "Chain", return_value=chain):
            with self.assertLogs("services.captions.parakeet_reading", "INFO"):
                reader = ParakeetReader(
                    _Sherpa(),
                    Path("/models/tr"),
                    known=_Listed(*words),
                    attention=Path("/models/tr/attention"),
                )
        return reader, chain

    def test_a_name_with_its_ending_is_not_read_again(self) -> None:
        # 2026-12-14, the owner: a name written right came out another name, read again
        reader, chain = self.listed("Haber'imi gördün.", "gördün")
        words = reader.transcribe_words(array("f", bytes(4 * 16000)))
        self.assertEqual([w.text for w in words], ["Haber'imi", "gördün."])
        self.assertEqual((chain.reads, reader.again), (1, 0))
        self.assertTrue(_named("Ayşe'yim."))
        self.assertTrue(_named("Ali’nin"))
        self.assertFalse(_named("'Tamam'"))  # (said in quotes: no name)
        self.assertFalse(_named("geldi."))

    def test_another_word_the_list_has_not_is_read_again(self) -> None:
        reader, chain = self.listed("Haberimi gördün.", "gördün")
        reader.transcribe_words(array("f", bytes(4 * 16000)))
        self.assertGreater(chain.reads, 1)
        self.assertGreater(reader.again, 0)

    def test_a_decoder_that_goes_round_is_counted(self) -> None:
        reader, _chain, _sherpa = self.reader(_reading("haberi mi haberi mi haberi mi gördün"))
        words = reader.transcribe_words(array("f", bytes(4 * 16000)))
        self.assertEqual([w.text for w in words], ["haberimi", "gördün"])
        self.assertEqual((reader.decoded, reader.refused), (1, 1))

    def test_what_the_guards_drop_stays_the_transducer_s(self) -> None:
        reader, _chain, _sherpa = self.reader(_reading("haberimi gördün"))
        with mock.patch("services.captions.parakeet_reading.guards.clean") as clean:
            clean.side_effect = lambda text: "" if "haberi mi" in text else text
            reader._chain.reading = _reading("haberi mi gördün")
            words = reader.transcribe_words(array("f", bytes(4 * 16000)))
        self.assertEqual([w.text for w in words], ["haberimi", "gördün"])
        self.assertEqual(reader.refused, 1)

    def test_a_reading_again_is_the_decoder_s_too(self) -> None:
        reader, _chain, _sherpa = self.reader(_reading("Haberi mi gördün?"))
        words = reader.read_after(array("f", bytes(4 * 16000)), 0.6)
        self.assertEqual([w.text for w in words], ["Haberi", "mi", "gördün?"])

    def test_a_chain_that_fails_leaves_the_model_to_sherpa(self) -> None:
        result = mock.Mock(tokens=[" haber", "imi"], timestamps=[0.4, 0.8], durations=[0.3, 0.3])
        reader, chain, sherpa = self.reader(_reading("Haberi mi gördün?"), _Sherpa(result))
        chain.fail = True
        with self.assertLogs("services.captions.parakeet_reading", "WARNING") as logs:
            words = reader.transcribe_words(array("f", bytes(4 * 16000)))
        self.assertIn("attention decoder failed", logs.output[-1])
        self.assertEqual([w.text for w in words], ["haberimi"])
        self.assertEqual((reader.attention, sherpa.loaded), (False, 1))
        reader.transcribe_words(array("f", bytes(4 * 16000)))
        self.assertEqual(sherpa.loaded, 1)  # loaded once

    def test_a_decoder_that_does_not_load_leaves_the_model_as_it_was(self) -> None:
        sherpa = _Sherpa()
        with mock.patch.object(parakeet_chain, "Chain", side_effect=ValueError("another encoder")):
            with self.assertLogs("services.captions.parakeet_reading", "WARNING") as logs:
                reader = ParakeetReader(
                    sherpa, Path("/models/tr"), attention=Path("/models/tr/attention")
                )
        self.assertIn("did not load", logs.output[-1])
        self.assertEqual((reader.attention, sherpa.loaded), (False, 1))

    def test_without_the_decoder_nothing_changes(self) -> None:
        sherpa = _Sherpa()
        with mock.patch.object(parakeet_chain, "Chain") as made:
            reader = ParakeetReader(sherpa, Path("/models/tr"))
        made.assert_not_called()
        self.assertEqual((reader.attention, sherpa.loaded), (False, 1))

    def test_warming_warms_the_chain(self) -> None:
        reader, chain, sherpa = self.reader(_reading(""))
        reader.warm()
        self.assertEqual((chain.warmed, sherpa.loaded), (1, 0))


if __name__ == "__main__":
    unittest.main()
