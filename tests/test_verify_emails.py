"""Unit and integration tests for independent email verification (verify_emails.py)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "trade-lead-hunter" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import verify_emails as ve  # noqa: E402
from _common import Campaign  # noqa: E402


def run(*args):
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, encoding="utf-8")


class VerifyEmailsTest(unittest.TestCase):
    def test_syntax_and_policy(self):
        self.assertEqual(ve.check_syntax_and_policy("sales@acme-led.de")["status"], "valid")
        self.assertEqual(ve.check_syntax_and_policy("sales@acme-led.de")["mailbox_type"], "role")
        self.assertEqual(ve.check_syntax_and_policy("max.weber@acme-led.de")["mailbox_type"], "personal")
        self.assertEqual(ve.check_syntax_and_policy("buyer@gmail.com")["domain_type"], "free_mail")
        # IDN / punycode domain
        r = ve.check_syntax_and_policy("info@müller-licht.de")
        self.assertEqual(r["status"], "valid")
        self.assertTrue(r["ascii_domain"].startswith("xn--"))

        # Rejections
        self.assertEqual(ve.check_syntax_and_policy("bad..dots@acme.de")["reason"], "bad_localpart")
        self.assertEqual(ve.check_syntax_and_policy("logo@2x.png")["reason"], "asset_filename")
        self.assertEqual(ve.check_syntax_and_policy("user@mailinator.com")["reason"], "disposable")
        self.assertEqual(ve.check_syntax_and_policy("user@sub.yopmail.com")["reason"], "disposable")
        self.assertEqual(ve.check_syntax_and_policy("noreply@acme.de")["reason"], "blocked_role")
        self.assertEqual(ve.check_syntax_and_policy("datenschutz@acme.de")["reason"], "blocked_role")
        typo = ve.check_syntax_and_policy("john@gmial.com")
        self.assertEqual(typo["status"], "invalid")
        self.assertEqual(typo["suggestion"], "john@gmail.com")

    def test_fake_ip_filter(self):
        self.assertTrue(ve._is_fake_or_unusable_ip("198.18.0.2"))
        self.assertTrue(ve._is_fake_or_unusable_ip("198.19.254.1"))
        self.assertTrue(ve._is_fake_or_unusable_ip("127.0.0.1"))
        self.assertFalse(ve._is_fake_or_unusable_ip("8.8.8.8"))

    def test_campaign_verify_and_send_block(self):
        fake_dns = {
            "good-led.de": {"dns_status": "valid", "reason": "has_mx", "mx": ["mail.good-led.de"]},
            "dead-domain.de": {"dns_status": "invalid", "reason": "nxdomain", "mx": []},
            "aonly-shop.de": {"dns_status": "risky", "reason": "implicit_mx_a_only", "mx": ["aonly-shop.de"]},
        }
        with tempfile.TemporaryDirectory() as tmp:
            c = Campaign(Path(tmp) / "camp")
            self.assertEqual(run(SCRIPTS / "leads.py", "init", c.dir).returncode, 0)
            run(SCRIPTS / "leads.py", "add", c.dir, "--company", "Good LED", "--website", "good-led.de",
                "--emails", "privacy@good-led.de;sales@good-led.de;max@good-led.de")
            run(SCRIPTS / "leads.py", "add", c.dir, "--company", "Dead Co", "--website", "dead-domain.de",
                "--emails", "info@dead-domain.de")
            run(SCRIPTS / "leads.py", "add", c.dir, "--company", "AOnly", "--website", "aonly-shop.de",
                "--emails", "info@aonly-shop.de")

            with mock.patch.object(ve, "check_domain_dns", side_effect=lambda d, timeout=6.0: fake_dns[d]):
                counts = ve.verify_campaign(c, workers=2, prune_invalid=True)

            self.assertEqual(counts["valid"], 1)
            self.assertEqual(counts["invalid"], 1)
            self.assertEqual(counts["risky"], 1)
            self.assertEqual(counts["pruned"], 2)  # privacy@good-led.de + info@dead-domain.de

            rows = {r["id"]: r for r in c.load()}
            # personal corporate email ranked before role corporate email; blocked privacy@ pruned
            self.assertEqual(rows["good-led.de"]["emails"], "max@good-led.de;sales@good-led.de")
            self.assertEqual(rows["good-led.de"]["email_check"], "valid")
            self.assertEqual(rows["dead-domain.de"]["email_check"], "invalid")
            self.assertEqual(rows["dead-domain.de"]["emails"], "")
            self.assertIn("已剔除无效邮箱", rows["dead-domain.de"]["notes"])

            # send.py must block NXDOMAIN, disposable, and typo drafts
            body = "Hi team,\n\n" + "We supply certified LED panels to European wholesalers. " * 3 + "\n\nInterested?\n"
            for fn, addr in [("dead.md", "info@dead-domain.de"),
                             ("disp.md", "temp@mailinator.com"),
                             ("typo.md", "buyer@gmial.com"),
                             ("risk.md", "info@aonly-shop.de"),
                             ("ok.md", "max@good-led.de")]:
                (c.drafts / fn).write_text(f"---\nto: {addr}\nsubject: LED panels\n---\n{body}", encoding="utf-8")
            out = run(SCRIPTS / "send.py", c.dir).stdout
            self.assertIn("email domain cannot receive mail (nxdomain): info@dead-domain.de", out)
            self.assertIn("email verification failed (disposable): temp@mailinator.com", out)
            self.assertIn("did you mean buyer@gmail.com?", out)
            self.assertIn("email domain has no MX record", out)  # warning on risky, still valid
            self.assertIn("2/5 drafts valid", out)  # ok.md + risk.md (warning)


if __name__ == "__main__":
    unittest.main()
