"""Offline smoke tests: python -m unittest discover -s tests -v"""
import http.server
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "trade-lead-hunter" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import enrich  # noqa: E402
from _common import Campaign  # noqa: E402

HOME = """<html><head><title>Example Lighting GmbH</title>
<meta name="description" content="Wholesale LED lighting distributor in Munich"></head>
<body><script>var x="fake@sentry.io";</script>
<h1>Example Lighting</h1><p>We import and distribute LED panels.</p>
<a href="/kontakt">Kontakt</a> <a href="/impressum">Impressum</a>
<a href="https://www.linkedin.com/company/example-lighting/">LinkedIn</a>
<a href="https://wa.me/4917612345678">WhatsApp</a></body></html>"""
CONTACT = """<html><body><p>Einkauf: einkauf [at] example-lighting [dot] de</p>
<a href="mailto:info@example-lighting.de">Mail</a> <a href="tel:+49 89 1234567">Call</a>
<a href="/cdn-cgi/l/email-protection#{cf}">[email&#160;protected]</a>
<img src="logo@2x.png"> privacy@example-lighting.de</body></html>"""


def cf_encode(email, key=0x42):
    return f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in email)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        pages = {"/": HOME, "/kontakt": CONTACT.format(cf=cf_encode("sales@example-lighting.de")),
                 "/impressum": "<html><body>Geschäftsführer: Max Weber</body></html>"}
        body = pages.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((body or "not found").encode())

    def log_message(self, *a):
        pass


def run(*args):
    r = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise AssertionError(f"{args} failed:\n{r.stdout}\n{r.stderr}")
    return r.stdout


class SmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.camp = Path(cls.tmp.name) / "trade-leads" / "test"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def test_full_pipeline(self):
        c = self.camp
        run(SCRIPTS / "leads.py", "init", c)
        self.assertTrue((c / "profile.md").exists())
        site = f"http://127.0.0.1:{self.port}/"
        out = run(SCRIPTS / "leads.py", "add", c, "--company", "Example Lighting", "--website", site,
                  "--country", "Germany", "--source", "test")
        self.assertIn("added", out)
        # import with dedupe
        imp = Path(self.tmp.name) / "more.json"
        imp.write_text(json.dumps([{"name": "Example Lighting dup", "url": site},
                                   {"name": "No Site Co", "city": "Berlin"}]), encoding="utf-8")
        out = run(SCRIPTS / "leads.py", "import", c, imp)
        self.assertIn('"added": 1', out)
        self.assertIn('"unchanged": 1', out)  # duplicate domain was not re-added

        run(SCRIPTS / "enrich.py", c, "--workers", "2", "--timeout", "5")
        rows = Campaign(c).load()
        lead = next(r for r in rows if r["id"] == "127.0.0.1")
        emails = lead["emails"].split(";")
        for e in ("einkauf@example-lighting.de", "info@example-lighting.de", "sales@example-lighting.de"):
            self.assertIn(e, emails)
        self.assertNotIn("fake@sentry.io", emails)
        self.assertEqual(emails[-1], "privacy@example-lighting.de")  # low-value ranked last
        self.assertIn("+49 89 1234567", lead["phones"])
        self.assertEqual(lead["whatsapp"], "+4917612345678")
        self.assertIn("linkedin.com/company/example-lighting", lead["linkedin"])
        self.assertEqual(lead["status"], "enriched")
        self.assertTrue((c / "pages" / "127.0.0.1.txt").exists())

        run(SCRIPTS / "leads.py", "update", c, "127.0.0.1", "--set", "score=85", "grade=a", "status=drafted",
            "score_reason=Imports LED panels")
        self.assertEqual(Campaign(c).load()[0]["grade"], "A")

        drafts = c / "drafts"
        (drafts / "good.md").write_text(
            "---\nto: einkauf@example-lighting.de\nlead_id: 127.0.0.1\nsubject: LED panels for Munich\n---\n"
            + "Hi team,\n\n" + "We make certified LED panels for European wholesalers with short lead times. " * 3
            + "\n\nWould a price list help?\n", encoding="utf-8")
        (drafts / "bad.md").write_text("---\nto: privacy@example-lighting.de\nsubject: Hi {name}\n---\nHello\n",
                                       encoding="utf-8")
        run(SCRIPTS / "leads.py", "suppress", c, "@blocked.com")
        (drafts / "supp.md").write_text("---\nto: a@blocked.com\nsubject: Test subject\n---\n" + "word " * 40,
                                        encoding="utf-8")
        out = run(SCRIPTS / "send.py", c)
        self.assertIn("[OK   ] good.md", out)
        self.assertIn("[ERROR] bad.md", out)
        self.assertIn("unfilled template placeholder", out)
        self.assertIn("suppressed: a@blocked.com", out)
        self.assertIn("1/3 drafts valid", out)
        self.assertIn("DRY RUN", out)
        self.assertIn("List-Unsubscribe", out)

        out = run(SCRIPTS / "leads.py", "export", c, "--out", Path(self.tmp.name) / "x.csv", "--grade", "A")
        self.assertIn("exported 1 rows", out)

    def test_obfuscation_and_cf(self):
        self.assertEqual(enrich.decode_cfemail(cf_encode("a.b@c.com")), "a.b@c.com")
        found = enrich.extract_emails("", "write to john (at) acme (dot) co (dot) uk please", [])
        self.assertIn("john@acme.co.uk", found)
        self.assertEqual(enrich.clean_email("logo@2x.png"), "")


if __name__ == "__main__":
    unittest.main()
