"""Flavour names come from the imported build tags, with the known list when the database can't be read."""
import re
import time
import unittest
from unittest.mock import patch

from server import api_server, build_form, flavours


class FlavourNamesTests(unittest.TestCase):
    def setUp(self):
        flavours._reset()

    def tearDown(self):
        flavours._reset()

    def test_a_new_flavour_in_the_data_is_added_after_the_known_ones(self):
        with patch.object(flavours, "_read", return_value={"ASAN", "ROOT644"}):
            self.assertEqual(flavours.names(), flavours._START + ("ROOT644",))

    def test_flavours_with_a_meaning_stay_when_they_stop(self):
        with patch.object(flavours, "_read", return_value={"ASAN"}):
            self.assertEqual(flavours.names(), flavours._START)

    def test_database_down_gives_the_names_with_a_meaning_and_is_tried_again_only_later(self):
        with patch.object(flavours, "_read", side_effect=RuntimeError("down")) as read:
            self.assertEqual(flavours.names(), flavours._START)
            self.assertEqual(flavours.names(), flavours._START)
        self.assertEqual(read.call_count, 1)

    def test_a_slow_database_does_not_hold_the_answer(self):
        with patch.object(flavours, "READ_LIMIT_S", 0.2), patch.object(flavours, "_read", side_effect=lambda: time.sleep(1) or {"ROOT644"}):
            started = time.monotonic()
            self.assertEqual(flavours.names(), flavours._START)
            self.assertLess(time.monotonic() - started, 0.9)

    def test_read_again_after_ten_minutes(self):
        with patch.object(flavours, "_read", return_value=set()):
            flavours.names()
        flavours._cache["at"] -= flavours.REFRESH_S + 1
        with patch.object(flavours, "_read", return_value={"ROOT644"}):
            self.assertIn("ROOT644", flavours.names())

    def test_only_well_formed_tags_and_queues_give_names(self):
        tags = ["CMSSW_20_1_ROOT644_X_2026-12-10-1100", "CMSSW_20_1_X_2026-12-10-1100", "CMSSW_20_1_A-B_X_2026-12-10-1100", "junk", None]

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def run(self, cypher):
                if "IBQueue" in cypher:
                    return [{"flavour": f} for f in ("CXXMODULE", "A-B", None)]
                return [{"tag": t} for t in tags]

        class Driver:
            def session(self):
                return Session()

            def close(self):
                pass

        with patch("neo4j_conn.get_driver", return_value=Driver()):
            self.assertEqual(flavours._read(), {"ROOT644", "CXXMODULE"})

    def test_word_like_names(self):
        self.assertTrue(flavours.is_word_like("HI"))
        self.assertTrue(flavours.is_word_like("TEST"))       # new, short, no digit
        self.assertFalse(flavours.is_word_like("ROOT644"))
        self.assertFalse(flavours.is_word_like("SANITIZE"))
        self.assertFalse(flavours.is_word_like("ASAN"))


class UsedEverywhereTests(unittest.TestCase):
    def setUp(self):
        flavours._reset()
        self.read = patch.object(flavours, "_read", return_value={"ROOT644", "TEST", "HI"})
        self.read.start()

    def tearDown(self):
        self.read.stop()
        flavours._reset()

    def test_form_reads_a_new_flavour(self):
        self.assertEqual(build_form.scope("relval failures in root644")["flavour"], "ROOT644")
        self.assertEqual(build_form.scope("relval failures in the TEST build")["flavour"], "TEST")
        self.assertIsNone(build_form.scope("relval failures in the test build")["flavour"])
        self.assertIsNone(build_form.scope("hi, what failed?")["flavour"])

    def test_rules_know_a_new_flavour_but_not_ordinary_words(self):
        self.assertIn("ROOT644", api_server._variant_names())
        self.assertNotIn("HI", api_server._variant_names())
        self.assertNotIn("TEST", api_server._variant_names())
        self.assertEqual(api_server._all_variants()["root644"], "ROOT644")
        self.assertIn("HI", api_server._all_variants().values())

    def test_patterns_follow_the_names(self):
        follow_up = api_server._flavour_re(api_server._FOLLOW_UP_FLAVOUR, api_server._variant_names() + ("main",), re.IGNORECASE)
        self.assertTrue(follow_up.match("and what about ROOT644?"))
        self.assertTrue(follow_up.match("and what about ROOT642?"))
        self.assertFalse(follow_up.match("and what about the test?"))


if __name__ == "__main__":
    unittest.main()
