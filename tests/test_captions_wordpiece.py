"""2.17.7: services.captions.wordpiece, the tokenizer of the Turkish spelling model.

The lines and their pieces are what transformers' BertTokenizer writes with the model's own
vocabulary (dbmdz/bert-base-turkish-cased); the vocabulary here is the part of it those lines
use, with the shorter pieces the greedy cut must pass by."""

from pathlib import Path
import tempfile
import unittest

from services.captions.wordpiece import CLS, MASK, SEP, UNK, WordPiece, parts

_USED = (
    "! ##8 ##k ##m ##süzlük ##ta ##te ##ye ' , - . 192 37 ? Ahmet Kimse Usul arasında da de "
    "değildi geliyor kalemi mu muhtaç sınır te var yaşadı yok İstanbul …"
).split()
_SHORTER = (
    "##s ##sü ##süz ##t ##y 1 19 3 A Ah K Ki Kim Kims U Us [ a ar ara aras arası d değ değil g "
    "ge gel geli k ka kal kale kalem m muh muht s sı sını t v va y ya yaş yaşa yo İ İs İst"
).split()
VOCABULARY = ["[PAD]", UNK, CLS, SEP, MASK, *_USED, *_SHORTER]


class WordPieceTests(unittest.TestCase):
    def setUp(self):
        self.tokenizer = WordPiece(VOCABULARY)
        self.names = dict(enumerate(VOCABULARY))

    def written(self, line):
        ids, owner = self.tokenizer.line(line.split())
        return [self.names[i] for i in ids], owner

    def test_the_special_pieces_are_where_the_vocabulary_has_them(self):
        tokenizer = self.tokenizer
        self.assertEqual(
            (tokenizer.unk, tokenizer.cls, tokenizer.sep, tokenizer.mask), (1, 2, 3, 4)
        )
        self.assertEqual(len(tokenizer), len(VOCABULARY))

    def test_a_line_as_the_model_s_own_tokenizer_writes_it(self):
        pieces, owner = self.written("Kimseye de muhtaçta değildik.")
        self.assertEqual(
            pieces,
            [CLS, "Kimse", "##ye", "de", "muhtaç", "##ta", "değildi", "##k", ".", SEP],
        )
        # each piece's word; the line's two ends belong to none
        self.assertEqual(owner, [-1, 0, 0, 1, 2, 2, 3, 3, 3, -1])

    def test_an_apostrophe_and_other_marks_are_pieces_of_their_own(self):
        pieces, owner = self.written("Ahmet'te kalemim var, Ahmet de geliyor!")
        self.assertEqual(
            pieces,
            [
                CLS,
                "Ahmet",
                "'",
                "te",
                "kalemi",
                "##m",
                "var",
                ",",
                "Ahmet",
                "de",
                "geliyor",
                "!",
                SEP,
            ],
        )
        self.assertEqual(owner, [-1, 0, 0, 0, 1, 1, 2, 2, 3, 4, 5, 5, -1])

    def test_digits_a_hyphen_and_an_ellipsis(self):
        pieces, owner = self.written("1928-37 arasında İstanbul'da yaşadı…")
        self.assertEqual(
            pieces,
            [CLS, "192", "##8", "-", "37", "arasında", "İstanbul", "'", "da", "yaşadı", "…", SEP],
        )
        self.assertEqual(owner, [-1, 0, 0, 0, 0, 1, 2, 2, 2, 3, 3, -1])

    def test_the_longest_piece_is_taken_first(self):
        pieces, _owner = self.written("Usulsüzlükte sınır yok mu?")
        self.assertEqual(pieces, [CLS, "Usul", "##süzlük", "##te", "sınır", "yok", "mu", "?", SEP])

    def test_case_is_kept(self):
        # "ahmet" is not "Ahmet": a ("a") is there, "##hmet" is not, so the word is unknown
        self.assertEqual(self.tokenizer.ids("ahmet"), [self.tokenizer.unk])
        self.assertEqual(self.tokenizer.ids("Ahmet"), [VOCABULARY.index("Ahmet")])

    def test_a_part_no_pieces_cover_is_the_unknown_piece_as_a_whole(self):
        pieces, owner = self.written("var, xyz!")
        self.assertEqual(pieces, [CLS, "var", ",", UNK, "!", SEP])
        self.assertEqual(owner, [-1, 0, 0, 1, 1, -1])
        # a very long part is not cut at all
        self.assertEqual(self.tokenizer.ids("a" * 101), [self.tokenizer.unk])

    def test_a_word_s_parts(self):
        self.assertEqual(parts("Ahmet'te,"), ["Ahmet", "'", "te", ","])
        self.assertEqual(parts("var"), ["var"])
        self.assertEqual(parts("…"), ["…"])
        self.assertEqual(parts("a​b\x00c"), ["abc"])  # (control characters go)
        self.assertEqual(parts(""), [])

    def test_a_decomposed_letter_is_read_as_the_composed_one(self):
        composed = self.tokenizer.ids("İstanbul")
        self.assertEqual(self.tokenizer.ids("İstanbul"), composed)
        self.assertEqual(composed, [VOCABULARY.index("İstanbul")])

    def test_an_empty_line_is_its_two_ends(self):
        self.assertEqual(self.tokenizer.line([]), ([2, 3], [-1, -1]))

    def test_the_vocabulary_is_read_from_a_file_a_piece_a_line(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "vocab.txt"
            path.write_text("\n".join(VOCABULARY) + "\n", encoding="utf-8")
            loaded = WordPiece.load(path)
        self.assertEqual(len(loaded), len(VOCABULARY))
        words = "Kimseye de muhtaçta değildik.".split()
        self.assertEqual(loaded.line(words), self.tokenizer.line(words))

    def test_a_vocabulary_without_its_special_pieces_is_refused(self):
        with self.assertRaises((KeyError, ValueError)):
            WordPiece(["a", "b"])


if __name__ == "__main__":
    unittest.main()
