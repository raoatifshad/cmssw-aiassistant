"""GitHub search terms from a pasted CMSSW error: the error's own words, not the text CMSSW writes into every error of its kind
(server/words/cmssw_fixed_message_text.txt) or the "Additional Info" hints after it."""
import importlib.util
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from server import api_server, word_lists

ROOT = Path(__file__).resolve().parents[1]
CATEGORIES = {"FileOpenError", "FallbackFileOpenError", "ProductNotFound", "DictionaryNotFound", "PluginNotFound", "ExternalFailure"}

FALLBACK = ("FallbackFileOpenError: Failed to open the file 'root://xrootd-cms.infn.it//store/data/Run2022A/ZeroBias/RAW/v1/000/353/015/00000/"
            "08ce5b51-a42c-4dbe-809e-5a64a4676045.root?scitag.flow=206' Additional Info: [a] Attempted to open logical file /store/data/Run2022A/"
            "ZeroBias/RAW/v1/000/353/015/00000/08ce5b51-a42c-4dbe-809e-5a64a4676045.root. [b] Failed to open the file with physical name "
            "root://eoscms.cern.ch//eos/cms/store/user/cmsbuild/store/data/Run2022A/ZeroBias/RAW/v1/000/353/015/00000/08ce5b51-a42c-4dbe-809e-"
            "5a64a4676045.root?scitag.flow=206. Will attempt fallback. [e] XrdCl::File::Open(name='root://xrootd-cms.infn.it//store/data/Run2022A/"
            "ZeroBias/RAW/v1/000/353/015/00000/08ce5b51-a42c-4dbe-809e-5a64a4676045.root?scitag.flow=206', flags=0x10, permissions=0660) => error "
            "'[ERROR] Server responded with an error: [3011] No servers are available to read the file. ' (errno=3011, code=400). "
            "No additional data servers were found.")
PRODUCT = ("ProductNotFound: Principal::getByToken: Found zero products matching all criteria Looking for type: std::vector<io_v1::MtdSimLayerCluster> "
           "Looking for module label: mix Looking for productInstanceName: MergedMtdTruthLC Additional Info: [a] If you wish to continue processing "
           "events after a ProductNotFound exception, add \"TryToContinue = cms.untracked.vstring('ProductNotFound')\" to the \"options\" PSet in "
           "the configuration.")
DICTIONARY = ("DictionaryNotFound: No data dictionary found for the following classes: edm::Wrapper<std::vector<std::pair<unsigned long,float> > > "
              "std::vector<std::pair<unsigned long,float> > Most likely each dictionary was never generated, but it may be that it was generated in "
              "the wrong package. Please add (or move) the specification '<class name=\"whatever\"/>' to the appropriate classes_def.xml file along "
              "with any other information needed there. For example, if this class has any transient members, you need to specify them in "
              "classes_def.xml. Also include the class header in classes.h A type listed above might or might not be the same as a type declared "
              "by a producer module with the function 'produces'.")
FILE_OPEN = ("FileOpenError: Input file file:step2.root was not found, could not be opened, or is corrupted. Additional Info: [a] open() failed "
             "with system error 'No such file or directory' (error code 2)")


def terms(paste):
    with patch.object(api_server, "_known_exception_categories", return_value=CATEGORIES):
        return api_server._paste_search_terms(paste)


def searched(found):
    return [t for t in [found["exact"], found["wording"]] + found["names"] if t]


class FourRealErrorsTests(unittest.TestCase):
    def test_fallback_open_error_searches_the_servers_reason(self):
        found = terms(FALLBACK)
        self.assertIn("No servers are available to read the file", found["names"])
        self.assertFalse(any("Attempted to open logical file" in t or "File::Open" in t for t in searched(found)), found)
        self.assertFalse(any("xrootd-cms.infn.it" in t for t in found["names"]), found)

    def test_product_not_found_keeps_its_product_names_only(self):
        found = terms(PRODUCT)
        self.assertEqual(found["names"][:2], ["MtdSimLayerCluster", "MergedMtdTruthLC"])
        for hint in ("options", "TryToContinue", "If you wish to continue"):
            self.assertFalse(any(hint in t for t in searched(found)), (hint, found))

    def test_dictionary_not_found_searches_the_missing_type(self):
        found = terms(DICTIONARY)
        self.assertIn("pair<unsigned long,float>", found["names"])
        self.assertIn("pair<unsigned long, float>", found["names"])  # how GitHub titles write it (PR #52735)
        for word in ("whatever", "produces", "edm::Wrapper"):
            self.assertNotIn(word, found["names"])
        self.assertFalse(any("Most likely each dictionary" in t for t in [found["wording"]] + found["names"]), found)

    def test_file_open_error_has_only_its_own_sentence(self):
        found = terms(FILE_OPEN)
        self.assertEqual(found["exact"], "Input file file:step2.root was not found, could not be opened, or is corrupted")
        self.assertEqual(found["wording"], "")
        self.assertNotIn("No such file or directory", found["names"])  # a system error, not a data server's reason


class AdditionalInfoTests(unittest.TestCase):
    def test_without_additional_info_the_message_is_unchanged(self):
        found = terms("ExternalFailure: TritonService: Starting the fallback server failed with exit code 65280")
        self.assertEqual(found["exact"], "Starting the fallback server failed with exit code 65280")
        self.assertIn("TritonService", found["names"])

    def test_names_in_the_hints_are_not_searched(self):
        found = terms("ProductNotFound: Found zero products matching all criteria Looking for type: reco::BeamSpot Looking for module label: "
                      "offlineBeamSpot Additional Info: [a] Calling method for module SomeAnalyzer/'xyz' [b] If you wish to continue processing "
                      "events after a ProductNotFound exception")
        self.assertIn("offlineBeamSpot", found["names"])
        self.assertNotIn("SomeAnalyzer", " ".join(searched(found)))

    def test_a_server_error_naming_a_file_gives_no_reason(self):
        found = terms("FallbackFileOpenError: Failed to open the file 'root://host.cern.ch//store/x.root' Additional Info: [a] Attempted to open "
                      "logical file /store/x.root. [b] XrdCl::File::Open(name='root://host.cern.ch//store/x.root') => error '[ERROR] Server responded "
                      "with an error: [3011] Unable to open file /eos/cms/store/x.root; No such file or directory'")
        self.assertFalse(any("/eos/" in t or "Unable to open file" in t for t in found["names"]), found)

    def test_several_hint_lines_without_a_server_error(self):
        found = terms("FileOpenError: Input file file:step3.root was not found, could not be opened, or is corrupted. Additional Info: [a] one "
                      "[b] two [c] three")
        self.assertEqual(found["names"], [])


class TemplateTypeTests(unittest.TestCase):
    def test_types_are_read_with_their_brackets_matched(self):
        self.assertEqual(api_server._template_types("x edm::Wrapper<std::vector<std::pair<unsigned long,float> > > y edm::Ref<A<B>> z"),
                         ["edm::Wrapper<std::vector<std::pair<unsigned long,float> > >", "edm::Ref<A<B>>"])

    def test_a_comparison_is_no_type(self):
        self.assertEqual(api_server._template_types("ValueError: x<5 and y>3 failed"), [])

    def test_a_container_of_a_class_leaves_the_class_to_the_names(self):
        self.assertEqual(api_server._template_type_terms("edm::Wrapper<std::vector<reco::Track> >"), [])
        self.assertIn("Track", " ".join(terms("DictionaryNotFound: No data dictionary found for the following classes: "
                                              "edm::Wrapper<std::vector<reco::TrackExtraBase> >")["names"]))

    def test_a_container_of_a_built_in_type_is_kept_whole(self):
        self.assertEqual(api_server._template_type_terms("edm::Wrapper<int>"), ["edm::Wrapper<int>"])

    def test_other_templates_keep_their_arguments(self):
        self.assertEqual(api_server._template_type_terms("edm::Association<std::map<int, float>>"),
                         ["edm::Association<map<int,float>>", "edm::Association<map<int, float>>"])


class FixedTextTests(unittest.TestCase):
    def test_fixed_text_alone_or_with_a_hint_letter_is_fixed(self):
        self.assertTrue(api_server._is_fixed_text("[a] Attempted to open logical file"))
        self.assertTrue(api_server._is_fixed_text("was not found, could not be opened, or is corrupted"))
        self.assertFalse(api_server._is_fixed_text("Input file file:step2.root was not found, could not be opened, or is corrupted"))
        self.assertFalse(api_server._is_fixed_text("MergedMtdTruthLC"))

    def test_a_fixed_text_match_never_makes_an_item_strong(self):
        row = dict(kind="PR", repo="cmssw", number=1, title="t", state="open", merged_at=None, created_at="2026-01-01", author="a",
                   in_title=False, in_body=True, human_comments=0, bot_comments=0)
        with patch.object(api_server, "search_github_mentions", return_value=[row]):
            report = api_server._github_mentions_report({"exact": "", "wording": "Attempted to open logical file", "names": []})
        self.assertFalse(report["items"][0]["strong"])

    def test_no_bank_paste_gets_a_fixed_text_term(self):
        spec = importlib.util.spec_from_file_location("question_bank", ROOT / "scripts" / "question_bank.py")
        bank = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bank)
        pastes = [turn for q in bank.B if q["cat"] in ("PX", "PT", "FU") for turn in q["turns"] if len(turn) > 60]
        self.assertGreater(len(pastes), 20)
        for paste in pastes:
            for term in searched(terms(paste)):
                self.assertFalse(api_server._is_fixed_text(term), (term, paste[:80]))

    @unittest.skipUnless(os.environ.get("CMSSW_SRC"), "set CMSSW_SRC to a cmssw checkout to check the fixed texts against it")
    def test_each_fixed_text_is_still_in_its_cmssw_source(self):
        for path, text in word_lists.pair_list("cmssw_fixed_message_text"):
            source = (Path(os.environ["CMSSW_SRC"]) / path).read_text(encoding="utf-8")
            # the source's string literals joined, as the message prints them
            literals = " ".join(bytes(m, "utf-8").decode("unicode_escape") for m in re.findall(r'"((?:[^"\\]|\\.)*)"', source))
            self.assertIn(" ".join(text.split()).lower(), " ".join(literals.replace("\\n", " ").split()).lower(), path)


if __name__ == "__main__":
    unittest.main()
