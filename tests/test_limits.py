"""Boundary checks: zero / negative / non-numeric limits must be rejected, never misinterpreted."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "trade-lead-hunter" / "scripts"


def run(*args):
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, encoding="utf-8")


class LimitsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.c = Path(self.tmp.name) / "camp"
        self.assertEqual(run(SCRIPTS / "leads.py", "init", self.c).returncode, 0)
        body = "Hi team,\n\n" + "We supply certified LED panels to European wholesalers. " * 3 + "\n\nInterested?\n"
        for i in range(3):
            (self.c / "drafts" / f"d{i}.md").write_text(
                f"---\nto: buyer{i}@x{i}.com\nsubject: Panels {i}\n---\n{body}", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def smtp(self, **over):
        cfg = {"host": "127.0.0.1", "port": 1, "ssl": False, "user": "u", "password": "p",
               "daily_cap": 30, "min_delay": 0, "max_delay": 0}
        cfg.update(over)
        (self.c / "smtp.json").write_text(json.dumps(cfg), encoding="utf-8")

    def test_cli_limits_rejected(self):
        for bad in ("0", "-1", "-5", "abc", "1.5"):
            r = run(SCRIPTS / "send.py", self.c, "--send", "--limit", bad)
            self.assertEqual(r.returncode, 2, f"--limit {bad} should be rejected: {r.stdout}{r.stderr}")
            self.assertNotIn("sent ->", r.stdout)
        self.assertEqual(run(SCRIPTS / "send.py", self.c, "--show", "-1").returncode, 2)
        for script, opt, bad in [("enrich.py", "--workers", "0"), ("enrich.py", "--limit", "-2"),
                                 ("enrich.py", "--max-pages", "0"), ("enrich.py", "--timeout", "-1"),
                                 ("leads.py list", "--limit", "0")]:
            parts = script.split()
            r = run(SCRIPTS / parts[0], *parts[1:], self.c, opt, bad)
            self.assertEqual(r.returncode, 2, f"{script} {opt} {bad}: {r.stderr}")
        r = run(SCRIPTS / "maps_scraper.py", "q", "--max", "0")
        self.assertEqual(r.returncode, 2)

    def test_config_limits_rejected(self):
        bad_cfgs = [{"daily_cap": 0}, {"daily_cap": -3}, {"daily_cap": "abc"}, {"daily_cap": 2.5},
                    {"daily_cap": True}, {"min_delay": -1}, {"max_delay": -1},
                    {"min_delay": 60, "max_delay": 10}, {"port": 0}, {"port": "x"}]
        for bad in bad_cfgs:
            self.smtp(**bad)
            r = run(SCRIPTS / "send.py", self.c, "--send")
            self.assertNotEqual(r.returncode, 0, f"{bad} should be rejected")
            self.assertIn("Invalid smtp.json", r.stdout + r.stderr, f"{bad}: {r.stdout}{r.stderr}")
            self.assertNotIn("sent ->", r.stdout)

    def test_valid_limits_accepted(self):
        self.smtp(daily_cap=2)
        r = run(SCRIPTS / "send.py", self.c, "--limit", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("this run would send 1", r.stdout)
        r = run(SCRIPTS / "send.py", self.c)
        self.assertIn("this run would send 2", r.stdout)  # capped by daily_cap
        r = run(SCRIPTS / "send.py", self.c, "--limit", "10")
        self.assertIn("this run would send 2", r.stdout)


if __name__ == "__main__":
    unittest.main()
