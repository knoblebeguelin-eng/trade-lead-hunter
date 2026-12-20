"""Tests for one-click installer scripts and spam-filter edge cases."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "trade-lead-hunter" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import send as send_mod  # noqa: E402


class InstallerAndPolishTest(unittest.TestCase):
    def test_hyphenated_free_not_flagged_as_spam(self):
        self.assertIsNone(send_mod.SPAMMY.search("UGR<19 flicker-free and lead-free LED panels"))
        self.assertIsNotNone(send_mod.SPAMMY.search("Get 100% FREE samples now!!"))

    @unittest.skipUnless(os.name == "nt", "Windows .bat installer test")
    def test_windows_oneclick_bat_project_install(self):
        bat = ROOT / "一键安装.bat"
        self.assertTrue(bat.exists())
        # Verify .bat has NO UTF-8 BOM (BOM breaks cmd.exe line 1)
        raw = bat.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), ".bat must not start with UTF-8 BOM")

        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run(
                ["cmd.exe", "/c", str(bat), "-Project", tmp],
                stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(r.returncode, 0, f"bat failed:\n{r.stdout}\n{r.stderr}")
            installed = Path(tmp) / ".agents" / "skills" / "trade-lead-hunter" / "scripts"
            for expected in ("leads.py", "enrich.py", "verify_emails.py", "maps_scraper.py",
                             "send.py", "inbox.py", "ai_workbench.py", "dashboard.py", "dashboard.html"):
                self.assertTrue((installed / expected).exists(), f"missing {expected}")


if __name__ == "__main__":
    unittest.main()
