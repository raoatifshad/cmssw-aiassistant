"""'in the database' after 'the latest PR' says where the data is kept; it is not a search word."""
import unittest
from unittest.mock import MagicMock, patch

from server import api_server
from server.api_server import ChatRequest, _latest_pr_answer


def read_as(text):
    """The question the rules get from the chat."""
    with patch.object(api_server, "_conversational_response", side_effect=lambda sid, question: question):
        return api_server._chat(ChatRequest(question=text, session_id="data-place"))


class DataPlaceTests(unittest.TestCase):
    def test_the_place_is_dropped(self):
        for text, expected in (("what is the latest PR in the database?", "what is the latest PR?"),
                               ("which is the newest PR you have in your database?", "which is the newest PR?"),
                               ("what is the last PR in your data", "what is the last PR"),
                               ("what is the most recent pull request in the graph?", "what is the most recent pull request?"),
                               ("show me the latest merged PRs stored in our DB", "show me the latest merged PRs"),
                               ("what is the latest issue available in the database?", "what is the latest issue?"),
                               ("what is the latest exception in the database?", "what is the latest exception?")):
            self.assertEqual(read_as(text), expected)

    def test_a_topic_is_kept(self):
        for text in ("PRs about geometry in the database", "latest PR about the database", "is there an issue about the conditions database?",
                     "latest PR in the database code", "any open issue with database access?"):
            self.assertEqual(read_as(text), text)

    def test_no_word_search_without_a_topic(self):
        with patch.object(api_server, "get_driver") as driver:
            for text in ("what is the oldest PR in the database?", "which PR do you have stored last", "list the most PRs"):
                self.assertIsNone(api_server._topic_phrase_answer(text), text)
            driver.assert_not_called()
            api_server._topic_phrase_answer("PRs mentioning database")
            api_server._topic_phrase_answer("is there any memory leak issue?")
            self.assertGreaterEqual(driver.call_count, 2)

    def test_latest_pr_wordings(self):
        row = {"n": 7, "title": "t", "merged": None, "state": "open"}
        driver = MagicMock()
        driver.session.return_value.__enter__.return_value.run.return_value.single.return_value = row
        with patch.object(api_server, "get_driver", return_value=driver), patch.object(api_server, "_github_export_note", return_value="note"):
            for text in ("what is the latest PR?", "which is the newest PR?", "show me the last pull request"):
                self.assertIn("**#7**", _latest_pr_answer(text), text)
            for text in ("latest PR about tracking", "the latest PR by someone", "latest PRs"):
                self.assertIsNone(_latest_pr_answer(text), text)


if __name__ == "__main__":
    unittest.main()
