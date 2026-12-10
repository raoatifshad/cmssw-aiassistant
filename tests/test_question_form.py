"""The form read from a PR/issue question: every value must be allowed and come from the question."""
import json
import unittest
from unittest.mock import MagicMock

from server import question_form as qf


def reply(entity="pr", **fields):
    return {"entity": entity, "operation": "list", "order": "newest", "amount": "several", "state": None, "number": None,
            "author": None, "topic": None, "period": None, "follow_up": False, **fields}


class CheckTests(unittest.TestCase):
    def form(self, question, **fields):
        reading = qf.check(reply(**fields), question)
        self.assertEqual(reading.kind, "form", reading.reason)
        return {k: v for k, v in reading.form.items() if v != qf.DEFAULTS[k]}

    def refused(self, question, kind="rejected", **fields):
        reading = qf.check(reply(**fields), question)
        self.assertEqual(reading.kind, kind, f"{question}: {reading}")
        return reading

    def test_the_place_is_no_topic_but_a_topic_stays(self):
        self.assertEqual(self.form("what is the latest PR in the database?", amount="one", topic="database"), {"entity": "pr", "limit": 1})
        self.assertEqual(self.form("PRs mentioning database", topic="database"), {"entity": "pr", "topic": "database"})
        self.assertEqual(self.form("PRs in the database about the database", topic="database"), {"entity": "pr", "topic": "database"})

    def test_invented_values_are_refused(self):
        self.refused("is PR 52004 merged?", operation="show", number=52744)
        self.refused("latest PRs", author="someone")
        self.refused("latest PRs", topic="tracking")
        self.refused("latest PRs", state="open")
        self.refused("show me PRs", amount=7)
        self.refused("PRs from the last 7 days", period="last 30 days")
        self.refused("PRs merged in 2026", period="2025-11")
        self.refused("PRs merged recently", period="recently")
        self.refused("PRs merged recently", period="this week")
        self.refused("PRs merged in October 2026", period="2026-11")
        self.form("PRs merged in the last two weeks, so 14 days", period="last 14 days")

    def test_values_outside_the_form_are_refused(self):
        self.refused("and the closed PRs?", kind="other", state="closed")
        self.refused("latest PRs", operation="delete")
        self.refused("latest PRs", state="reverted")
        self.refused("latest PRs", topic=["a"])
        self.refused("latest PRs", entity=["pr"])
        self.refused("latest merged issue", entity="issue", state="merged")

    def test_a_pr_question_never_becomes_an_issue_question(self):
        self.refused("what is the latest PR?", entity="issue", amount="one")
        self.refused("what is the latest issue?", entity="pr", amount="one")
        self.assertEqual(self.form("was 140.051 reported?", entity="issue", topic="140.051")["entity"], "both")

    def test_topic_words(self):
        self.assertEqual(self.form("any memeory leaks issue?", entity="issue", topic="memory leak")["topic"], "memory leak")
        self.refused("PRs about the tracker", topic="tracking")
        self.assertEqual(self.form("PRs for workflow 12.5", topic="workflow 12.5")["topic"], "12.5")
        self.assertEqual(self.form("database-related PRs", topic="database-related")["topic"], "database")
        self.assertEqual(self.form("any PR with ns::Type::call_()", topic="ns::Type::call_")["topic"], "ns::Type::call_")

    def test_amounts_and_periods(self):
        self.assertEqual(self.form("show the five newest PRs", amount="five")["limit"], 5)
        self.assertEqual(self.form("show 500 PRs", amount=500)["limit"], qf.MAX_ITEMS)
        self.assertEqual(self.form("issues of the last 7 days", entity="issue", period="last 7 days")["period"], "last 7 days")
        self.assertEqual(self.form("PRs merged in November 2026", state="merged", period="2026-11")["period"], "2026-11")
        self.assertEqual(self.form("PRs merged in Nov 2026", state="merged", period="november 2026")["period"], "2026-11")

    def test_a_name_the_ai_left_out_is_noticed(self):
        self.refused("how many PRs did cmsbuild open", operation="count")
        for question in ("any PRs/issues for 12.5 and 13.5?", "any PRs/issues for ns::Type?", "PRs or issues for myTestName", 'PRs or issues about "two words"', "show 5 PRs or issues"):
            self.refused(question, entity="both")
        self.assertEqual(self.form("PRs or issues for 37834.0", entity="both", operation="show"), {"entity": "both", "topic": "37834.0"})
        self.refused("when was it merged?", kind="other", entity="both", operation="show")

    def test_the_question_decides_what_the_ai_left_out(self):
        self.assertEqual(self.form("issues about muons open?", entity="issue", topic="muons")["state"], "open")
        self.assertNotIn("state", self.form("did ann open any issue about muons", entity="issue", topic="muons", author="ann"))
        self.assertNotIn("operation", self.form("PRs merged last week", operation="count", state="merged", period="last week"))
        self.assertEqual(self.form("how many PRs are there", operation="list")["operation"], "count")
        self.assertNotIn("limit", self.form("do we have a ticket on muons", entity="issue", topic="muons", amount="one"))
        self.assertEqual(self.form("open PRs so I can link one in a ticket", state="open")["entity"], "pr")
        self.assertEqual(self.form("are there open PRs, and which ones?", state="open")["state"], "open")
        self.refused("which PR broke workflow 12.5?", kind="other", topic="12.5")
        self.refused("which PR exposed this failure?", kind="other", operation="show")
        self.refused("which PR is it?", kind="other", operation="show")
        self.refused("is there a problem with the build", kind="other", entity="both", topic="build")

    def test_a_label_is_no_topic(self):
        for question, label in (("open issues with the root label", "root"), ("PRs labelled hlt", "hlt"), ('issues with the label "generators-pending"', "generators-pending")):
            form = self.form(question, entity="pr" if "PR" in question else "issue", topic=label, other_condition=True)
            self.assertEqual((form["label"], form.get("topic")), (label, None), question)
        self.assertEqual(self.form("issues about muons with the label bug", entity="issue", topic="muons")["topic"], "muons")

    def test_actions_and_loose_words_are_left_alone(self):
        for question, fields in (("please close issue 51793", {"entity": "issue", "operation": "show", "number": 51793}), ("can you merge PR 5", {"operation": "show", "number": 5}),
                                 ("give me the morning report", {"entity": "both"}), ("was the Geant4 update merged?", {"topic": "Geant4 update", "state": "merged"})):
            self.refused(question, kind="other", **fields)
        self.form("open issues about muons", entity="issue", state="open", topic="muons")
        self.form("what has ann merged lately?", state="merged", author="ann")

    def test_a_topic_the_ai_dropped_is_noticed(self):
        self.refused("Which Pythia8 pull requests by ann were merged?", state="merged", author="ann")
        self.refused("closed issues about database ann has written", entity="issue", state="closed", author="ann")
        self.form("closed issues about database ann has written", entity="issue", state="closed", author="ann", topic="database")
        self.assertEqual(self.form("Which pull request fixes issue 34013?", topic="issue 34013", operation="fixes")["number"], 34013)
        self.assertEqual(self.form("newest issue about Tau trigger", entity="issue", topic="Tau trigger", amount="one")["topic"], "Tau trigger")

    def test_conditions_the_form_lacks(self):
        for question in ("what labels does PR 5 have", "PRs without a label", "which PRs touched FWCore?", "most commented PR", "most recent PR merged in 20_1", "PRs merged since 2026-10-01", "backports of PR 5"):
            self.refused(question, kind="other", topic=None)
        self.refused("PRs for somebody special", kind="other", other_condition=True)

    def test_what_stays_with_the_current_chatbot(self):
        self.refused("which PRs are in CMSSW_20_1_X_2026-08-12-1100?", kind="other")
        self.refused("any issues in the latest IB?", kind="other", entity="issue")
        self.refused("is there an issue open for it?", kind="other", entity="issue", state="open")
        self.refused("and the open ones?", kind="other", follow_up=True)
        self.form("last PR that got imported", amount="one")
        self.form("issues this month", entity="issue", period="this month")


class FollowUpTests(unittest.TestCase):
    BEFORE = {"form": {**qf.DEFAULTS, "entity": "issue", "author": "ann", "topic": "muon"}, "items": [("Issue", "11"), ("Issue", "12"), ("Issue", "13")]}

    def follow(self, message, before=None, **reply):
        return qf.check_follow_up({"about": "list", "place": None, "change": {}, "other_condition": False, **reply}, message, before or self.BEFORE)

    def test_only_what_changes_is_changed(self):
        form = self.follow("and only the open ones?", change={"state": "open"}).form
        self.assertEqual((form["state"], form["author"], form["topic"], form["entity"]), ("open", "ann", "muon", "issue"))
        form = self.follow("what about PRs?", change={}).form
        self.assertEqual((form["entity"], form["author"], form["topic"]), ("pr", "ann", "muon"))
        form = self.follow("the 3 oldest ones", change={"order": "oldest", "amount": 3}).form
        self.assertEqual((form["order"], form["limit"], form["author"]), ("oldest", 3, "ann"))
        self.assertEqual(self.follow("how many?", change={"operation": "count"}).form["operation"], "count")

    def test_a_name_after_someones_items_is_a_person(self):
        before = {"form": {**qf.DEFAULTS, "entity": "pr", "author": "ann"}, "items": []}
        form = self.follow("what about bob?", before, change={"topic": "bob"}).form
        self.assertEqual((form["author"], form["topic"]), ("bob", None))

    def test_a_selection_stays_within_the_items_shown(self):
        self.assertEqual(self.follow("which of those are open?", about="shown", change={"state": "open"}).form["among"], [11, 12, 13])

    def test_the_item_is_written_out(self):
        for message, place, expected in (("who wrote the second one?", 2, "who wrote Issue 12?"), ("is it closed?", 1, "is Issue 11 closed?"),
                                         ("show me the last one", -1, "show me Issue 13"), ("author?", 3, "Issue 13: author?")):
            self.assertEqual(self.follow(message, about="item", place=place).question, expected)
        self.assertEqual(self.follow("why did 539.0 fail", about="item", place=1).kind, "other")
        for place in (None, 0, 4, "2"):
            self.assertEqual(self.follow("is it closed?", about="item", place=place).kind, "other")

    def test_test_results_are_not_github(self):
        for message in ("how many known errors?", "and DAS errors?", "and the failing workflows?"):
            self.assertEqual(self.follow(message, change={"topic": message.split()[-2]}).kind, "other", message)
        form = self.follow("show the newest one", about="shown", change={}).form
        self.assertEqual((form["limit"], form["order"]), (1, "newest"))

    def test_invented_changes_are_refused(self):
        self.assertEqual(self.follow("and the open ones?", change={"author": "bob"}).kind, "rejected")
        self.assertEqual(self.follow("and the open ones?", change={"state": "lost"}).kind, "rejected")
        self.assertEqual(self.follow("and for 12.5?", change={"state": "open"}).kind, "rejected")
        self.assertEqual(self.follow("and with the label bug?", change={"topic": "bug"}).kind, "other")
        self.assertEqual(self.follow("thanks", change={}).kind, "other")
        self.assertEqual(self.follow("which relvals fail?", about="new").kind, "other")


class ReadTests(unittest.TestCase):
    def client(self, content=None, error=None):
        client = MagicMock()
        create = client.with_options.return_value.chat.completions.create
        create.side_effect = error
        create.return_value.choices = [MagicMock(message=MagicMock(content=content))]
        return client

    def test_failures_mean_no_form(self):
        self.assertEqual(qf.read(self.client(error=TimeoutError()), "m", "latest PR").kind, "no_reply")
        self.assertEqual(qf.read(self.client("no idea"), "m", "latest PR").kind, "no_reply")
        self.assertEqual(qf.read(self.client(json.dumps(reply(amount="one"))), "m", "latest PR").form["limit"], 1)

    def test_a_quick_error_is_tried_once_more(self):
        client = self.client()
        good = MagicMock(choices=[MagicMock(message=MagicMock(content=json.dumps(reply(amount="one"))))])
        client.with_options.return_value.chat.completions.create.side_effect = [RuntimeError("500"), good]
        self.assertEqual(qf.read(client, "m", "latest PR").kind, "form")

    def test_the_ai_is_asked_only_when_the_form_is_possible(self):
        for question in ("what does 16640 mean?", "who merged PR 52004?", "exit code 65 in 52004?", "why does workflow 539.0 fail", "how is the IB doing", "compare the last two builds", "which PR broke 12.5?", "PRs that touched FWCore", "what does exit code 65 mean", "thanks"):
            client = self.client()
            self.assertEqual(qf.read(client, "m", question).kind, "other", question)
            client.with_options.assert_not_called()
        for question in ("latest PR", "is 52004 merged?", "has the crash been reported?", "what does 52223 change?"):
            self.assertEqual(qf.ruled_out(question), "", question)

    def test_a_pasted_log_is_not_sent(self):
        client = self.client()
        for text in ("Begin Fatal Exception\nis this reported?", "x" * 400):
            self.assertEqual(qf.read(client, "m", text).kind, "other")
        client.with_options.assert_not_called()


class AskBackTests(unittest.TestCase):
    def ask(self):
        reading = qf.check(reply("issue", operation="show"), "show me the issue")
        self.assertEqual(reading.kind, "ask")
        self.assertEqual(qf.ask_back("s", reading), "Which issue number do you mean?")

    def test_the_reply_completes_the_form(self):
        for text in ("52002", "#52002", "issue 52002", "the issue #52002."):
            self.ask()
            form = qf.complete("s", text).form
            self.assertEqual((form["entity"], form["operation"], form["number"]), ("issue", "show", 52002))
            self.assertNotIn("s", qf.pending)

    def test_another_question_ends_the_waiting(self):
        self.ask()
        self.assertIsNone(qf.complete("s", "which relvals fail in the latest IB?"))
        self.assertIsNone(qf.complete("s", "52002"))


class DescribeTests(unittest.TestCase):
    def test_how_it_was_understood(self):
        for fields, text in (({"entity": "pr", "limit": 1}, "newest PR"), ({"entity": "pr", "limit": 5, "state": "open"}, "5 newest open PRs"),
                             ({"entity": "issue", "operation": "count", "topic": "muon"}, 'number of issues about "muon"'),
                             ({"entity": "both", "operation": "show", "number": 7}, "PR or issue #7"), ({"entity": "pr", "operation": "fixes", "number": 7}, "PRs that fix issue #7"),
                             ({"entity": "pr", "state": "merged", "author": "ann", "period": "last week"}, "newest merged PRs by ann (last week)")):
            self.assertEqual(qf.describe({**qf.DEFAULTS, **fields}), text)


if __name__ == "__main__":
    unittest.main()
