# SPDX-License-Identifier: Apache-2.0
"""Exercise the documented complete synthetic assembly, not pseudocode snippets."""
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DocumentationTests(unittest.TestCase):
    def test_complete_offline_assembly_runs_as_documented(self):
        text = (ROOT / "IMPLEMENTATION.md").read_text()
        section = text.split("## Offline assembly example", 1)[1]
        match = re.search(r"```python\n(.*?)```", section, re.S)
        assert match is not None, "documented assembly block is missing"
        code = match.group(1)
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("synthetic answer", result.stdout)
        self.assertIn("refused: profile_refused", result.stdout)


if __name__ == "__main__":
    unittest.main()
