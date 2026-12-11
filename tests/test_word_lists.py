import re
import unittest
from pathlib import Path

from server import word_lists

WORDS = Path(__file__).resolve().parent.parent / "server" / "words"


class WordListFilesTests(unittest.TestCase):
    def test_every_file_reads(self):
        for path in WORDS.glob("*.txt"):
            with self.subTest(path.name):
                self.assertTrue(word_lists.words(path.stem), path.name)

    def test_pairs_keep_file_order_and_reject_a_line_without_colon(self):
        meanings = word_lists.pairs("flavour_meanings")
        self.assertEqual(next(iter(meanings)), "ASAN")
        self.assertEqual(meanings["DBG"], "debug build")
        with self.assertRaises(ValueError):
            word_lists.pairs("build_vocabulary")

    def test_comments_and_blank_lines_are_left_out(self):
        self.assertNotIn("#", word_lists.words("build_vocabulary"))
        self.assertIn("relval", word_lists.words("build_vocabulary"))

    def test_flavour_names_are_upper_case_and_the_written_as_is_ones_have_a_meaning(self):
        meanings = word_lists.pairs("flavour_meanings")
        self.assertTrue(all(re.fullmatch(r"[A-Z][A-Z0-9]+", name) for name in meanings))
        self.assertLessEqual(word_lists.words("flavours_written_as_is"), set(meanings) | {"HI", "HLT"})

    def test_numbers_are_numbers(self):
        self.assertTrue(all(n.isdigit() for n in word_lists.pairs("period_numbers").values()))


if __name__ == "__main__":
    unittest.main()
