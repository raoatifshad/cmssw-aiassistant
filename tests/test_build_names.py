"""Flavours written the everyday way are read as their names; a build name only the AI can place goes to it with the list
of flavours; one it can't place is said in the answer, never answered quietly about another build."""
import unittest
from unittest.mock import MagicMock, patch

from server import build_names, flavours

LIVE = {"ASAN", "UBSAN", "CLANG", "GEANT4", "G4VECGEOM", "CPP23", "ROCM10", "ROOT6", "ROOT642", "EVTGEN3", "NONLTO",
        "MULTIARCHSV4", "PY314", "HLT", "HeavyIon"}


class _Live(unittest.TestCase):
    def setUp(self):
        flavours._reset()
        build_names._cache.clear()
        for patcher in (patch.object(flavours, "_read", return_value=LIVE), patch.object(flavours, "queues", return_value=[])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(flavours._reset)


class SpelledTests(_Live):
    def test_other_spellings_become_the_flavour_name(self):
        for written, name in [("c++23", "CPP23"), ("C++ 23", "CPP23"), ("cpp 23", "CPP23"), ("rocm 10", "ROCM10"),
                              ("ROOT 6.42", "ROOT642"), ("root 6", "ROOT6"), ("evtgen 3", "EVTGEN3"), ("non-LTO", "NONLTO"),
                              ("multiarchs v4", "MULTIARCHSV4"), ("py 3.14", "PY314")]:
            reading = build_names.spelled(f"what is failing in the latest {written} IB?")
            self.assertEqual(reading.question, f"what is failing in the latest {name} IB?", written)
            self.assertEqual(reading.read_as, [(written, name)])

    def test_anywhere_in_the_question(self):
        self.assertEqual(build_names.spelled("what failures are caused by c++23").question, "what failures are caused by CPP23")

    def test_the_name_as_written_is_left_alone(self):
        for question in ("what is failing in the latest CPP23 IB?", "is the asan build ok", "compare ROOT642 with ROOT6"):
            self.assertEqual(build_names.spelled(question).read_as, [], question)

    def test_ordinary_words_stay_words(self):
        for question in ("heavy ion workflows failing?", "root file not found in step 3", "is geant 4 slow", "what is failing in 20_1?",
                         "tests failing on el9_amd64_gcc14", "workflow 6.42 in CMSSW_20_1_CPP23_X_2026-12-15-1100"):
            self.assertEqual(build_names.spelled(question).question, question, question)

    def test_a_word_like_flavour_only_next_to_ib(self):
        self.assertEqual(build_names.spelled("what failed in the geant 4 IB").question, "what failed in the GEANT4 IB")

    def test_a_new_flavour_needs_no_change(self):
        with patch.object(flavours, "_read", return_value=LIVE | {"CPP26"}):
            flavours._reset()
            self.assertEqual(build_names.spelled("the c++26 IB").question, "the CPP26 IB")


class UnknownBuildNameTests(_Live):
    def test_words_naming_a_build_that_is_no_flavour(self):
        for question, words in [("what is failing in the latest address sanitizer IB?", "address sanitizer"),
                                ("in the x86-64-v4 IB", "x86-64-v4"),
                                ("what is failing in the ROCm IB", "ROCm")]:
            self.assertEqual(build_names.unknown_build_name(question), words, question)

    def test_which_build_of_a_series_is_no_name(self):
        for question in ("what is failing in the latest IB?", "what failed in last week's IBs?", "the 20_1 IB", "did the tuesday IB fail",
                         "show the previous complete build", "what failed in yesterday's nightly IB?", "the el9_amd64_gcc14 build",
                         "latest ASAN and UBSAN builds", "the CPP23 IB", "in the 2300 IB", "the address sanitizer and clang builds", "status of 512.0 in the latest IB", "is CMSSW_20_1_X_2026-12-06-2300 a patch IB?", "relvsl faling in latst CLANG ib", "did it pass on gcc16 in the newest build", "difference between a primary IB and a sub-IB"):
            self.assertIsNone(build_names.unknown_build_name(question), question)


class ReadTests(_Live):
    def test_the_ai_places_a_name_the_rules_cannot(self):
        ask = MagicMock(return_value={"flavour": "asan", "kind_of_build": True})
        reading = build_names.read("what is failing in the latest address sanitizer IB?", ask)
        self.assertEqual(reading.question, "what is failing in the latest ASAN IB?")
        self.assertEqual(build_names.note(reading), '_I read "address sanitizer" as the ASAN build._')
        self.assertIn("CPP23", ask.call_args.args[0])   # the AI gets the live list

    def test_a_name_from_outside_the_list_is_not_taken(self):
        reading = build_names.read("latest address sanitizer IB", MagicMock(return_value={"flavour": "MSAN", "kind_of_build": True}))
        self.assertEqual(reading.question, "latest address sanitizer IB")
        self.assertEqual(reading.unknown, "address sanitizer")

    def test_an_unplaced_kind_of_build_is_said(self):
        reading = build_names.read("what is failing in the latest c++ modules IB?", MagicMock(return_value={"flavour": None, "kind_of_build": True}))
        note = build_names.note(reading)
        self.assertTrue(note.startswith('_I don\'t know an IB flavour called "c++ modules"'), note)
        self.assertIn("CPP23", note)
        self.assertNotIn("HeavyIon", note)

    def test_words_that_are_no_kind_of_build_say_nothing(self):
        reading = build_names.read("what failed in the overnight IB?", MagicMock(return_value={"flavour": None, "kind_of_build": False}))
        self.assertEqual(build_names.note(reading), "")

    def test_without_the_ai_or_when_it_fails_nothing_is_said(self):
        self.assertEqual(build_names.note(build_names.read("latest address sanitizer IB", None)), "")
        self.assertEqual(build_names.note(build_names.read("latest address sanitizer IB", MagicMock(side_effect=TimeoutError))), "")

    def test_the_ai_sees_which_flavours_still_build(self):
        flavours.names()
        flavours._cache["newest"] = {"ROCM10": "2026-12-20"}
        catalog = build_names.catalog()
        self.assertIn("ROCM10: AMD ROCm 10 GPU variant; newest build 2026-12-20", catalog)
        self.assertIn("ROCK: AMD ROCm (TheRock) variant; no build imported", catalog)

    def test_the_ai_is_asked_once_per_name(self):
        ask = MagicMock(return_value={"flavour": "ASAN", "kind_of_build": True})
        build_names.read("latest address sanitizer IB", ask)
        build_names.read("is the Address Sanitizer build ok?", ask)
        self.assertEqual(ask.call_count, 1)

    def test_a_plain_question_never_asks_the_ai(self):
        ask = MagicMock()
        for question in ("what is failing in the latest IB?", "what failures are caused by c++23", "is ASAN failing?"):
            build_names.read(question, ask)
        ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
