# SPDX-License-Identifier: Apache-2.0
"""Repository scanner regressions; all credentials below are synthetic."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCANNER = Path(__file__).resolve().parents[1] / "scripts" / "scan_public.py"


class PublicScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def scan(self):
        return subprocess.run([sys.executable, str(SCANNER), str(self.root)],
                              capture_output=True, text=True)

    def test_clean_tree_is_silent(self):
        (self.root / "README.md").write_text("Use ${API_KEY} and example.com.\n")
        result = self.scan()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_ordinary_policy_prose_is_not_a_key(self):
        (self.root / "README.md").write_text("ask-before-cross-profile-actions is a policy.\n")
        result = self.scan()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_secret_outside_ops_is_rejected_without_value(self):
        value = "gh" + "p_" + "SYNTHETIC_CANARY_" + "x" * 32
        (self.root / "source.py").write_text('value = "' + value + '"\n')
        result = self.scan()
        self.assertEqual(result.returncode, 1)
        self.assertIn("source.py", result.stdout)
        self.assertNotIn(value, result.stdout + result.stderr)
        self.assertNotIn("SYNTHETIC_CANARY", result.stdout + result.stderr)

    def test_tracked_ignored_env_is_rejected_without_reading(self):
        (self.root / ".gitignore").write_text(".env\n")
        (self.root / ".env").write_text("DO_NOT_PRINT=hidden\n")
        subprocess.run(["git", "-C", str(self.root), "add", "-f", ".env"], check=True)
        result = self.scan()
        self.assertEqual(result.returncode, 1)
        self.assertIn(".env", result.stdout)
        self.assertNotIn("hidden", result.stdout + result.stderr)

    def test_tailnet_hostname_is_rejected_without_value(self):
        hostname = "synthetic-hub." + "tailabc123.ts.net"
        (self.root / "notes.md").write_text(hostname)
        result = self.scan()
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(hostname, result.stdout + result.stderr)

    def test_symlink_is_rejected(self):
        (self.root / "linked").symlink_to(self.root / "missing")
        result = self.scan()
        self.assertEqual(result.returncode, 1)
        self.assertIn("linked", result.stdout)

    def test_missing_root_fails_closed(self):
        result = subprocess.run([sys.executable, str(SCANNER), str(self.root / "absent")],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
