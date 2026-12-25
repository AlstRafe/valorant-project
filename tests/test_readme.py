"""README.md がリポジトリと食い違わないこと: 道具と Python の版は CI が動かす版、名前の出るファイルは実際にある。"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ReadmeTests(unittest.TestCase):
    def setUp(self):
        self.readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    def test_the_tools_are_the_versions_ci_runs(self):
        run = set(re.findall(r"uvx (\w+@[\d.]+)", self.ci))
        self.assertTrue(run)
        self.assertEqual(set(re.findall(r"uvx (\w+@[\d.]+)", self.readme)), run)

    def test_the_python_is_the_one_ci_runs(self):
        (version,) = set(re.findall(r'python-version: "([\d.]+)"', self.ci))
        self.assertEqual(set(re.findall(r"Python (\d\.\d+)", self.readme)), {version})

    def test_every_file_it_names_is_there(self):
        named = set(re.findall(r"`((?:valtracker|tests|docs|\.github)/[\w./-]*)`", self.readme))
        named |= set(re.findall(r"^(?:python|node) ((?:tests|valtracker)/[\w./-]+)", self.readme, re.M))
        named |= set(re.findall(r"\]\((?!https?:|#)([^)#]+)[^)]*\)", self.readme))
        self.assertGreater(len(named), 5)
        for name in sorted(named):
            with self.subTest(name):
                self.assertTrue((ROOT / name).exists())


if __name__ == "__main__":
    unittest.main()
