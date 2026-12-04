"""The built-in pages must use relative paths: behind https://cmssdt.cern.ch/cmsbot/
an absolute "/api/..." would leave the /cmsbot prefix and miss the proxy."""
import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "server" / "static"
ABSOLUTE = re.compile(r"""(fetch\(\s*["'`]|href\s*=\s*["']|location\.href\s*=\s*["'`])/(?!/)""")


class StaticPagesTests(unittest.TestCase):
    def test_pages_use_relative_paths(self):
        pages = sorted(STATIC.glob("*.html"))
        self.assertTrue(pages)
        for page in pages:
            for number, line in enumerate(page.read_text().splitlines(), 1):
                with self.subTest(page=page.name, line=number):
                    self.assertIsNone(ABSOLUTE.search(line), line.strip())


if __name__ == "__main__":
    unittest.main()
