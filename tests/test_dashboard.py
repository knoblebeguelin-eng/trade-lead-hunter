"""Dashboard API + security tests (in-process server on a random port)."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "trade-lead-hunter" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import dashboard  # noqa: E402


class DashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name) / "trade-leads"
        c = root / "测试项目"
        py = lambda *a: subprocess.run([sys.executable, *map(str, a)], check=True, capture_output=True)
        py(SCRIPTS / "leads.py", "init", c)
        py(SCRIPTS / "leads.py", "add", c, "--company", "<script>x</script> Co", "--website", "acme.de",
           "--emails", "buyer@acme.de", "--country", "Germany")
        (c / "pages" / "acme.de.txt").write_text("snapshot text", encoding="utf-8")
        (c / "drafts" / "acme.de.md").write_text("---\nto: buyer@acme.de\nlead_id: acme.de\nsubject: Hi\n---\n"
                                                + "word " * 40, encoding="utf-8")
        dashboard.Handler.root = root
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.c = quote("测试项目")

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tmp.cleanup()

    def req(self, path, body=None, csrf=True, host=None):
        h = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
            if csrf:
                h["X-TLH"] = "1"
        if host:
            h["Host"] = host
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, data=data, headers=h)) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode("utf-8")

    def test_read_endpoints(self):
        self.assertIn("外贸猎客", self.req("/")[1])
        self.assertIn("测试项目", json.loads(self.req("/api/meta")[1])["campaigns"])
        self.assertEqual(json.loads(self.req(f"/api/stats?c={self.c}")[1])["total"], 1)
        self.assertEqual(json.loads(self.req(f"/api/page?c={self.c}&id=acme.de")[1])["text"], "snapshot text")
        drafts = json.loads(self.req(f"/api/drafts?c={self.c}")[1])
        self.assertEqual(drafts[0]["errors"], [])
        s, b = self.req(f"/api/export?c={self.c}")
        self.assertTrue(b.startswith("\ufeffid,"))

    def test_edit_validation(self):
        ok = lambda ch: self.req(f"/api/lead?c={self.c}", {"id": "acme.de", "changes": ch})[0]
        self.assertEqual(ok({"grade": "b", "score": "70", "notes": "备注"}), 200)
        for bad in ({"status": "x"}, {"score": "101"}, {"score": "-1"}, {"score": "abc"}, {"grade": "E"},
                    {"id": "z"}, {"created_at": "z"}):
            self.assertEqual(ok(bad), 400, bad)
        self.assertEqual(self.req(f"/api/lead?c={self.c}", {"id": "nope", "changes": {}})[0], 404)

    def test_security(self):
        self.assertEqual(self.req(f"/api/lead?c={self.c}", {"id": "acme.de", "changes": {"grade": "A"}}, csrf=False)[0], 403)
        self.assertEqual(self.req("/api/meta", host="attacker.example")[0], 403)
        self.assertEqual(self.req("/api/leads?c=..%2F..")[0], 404)
        self.assertEqual(self.req(f"/api/draft?c={self.c}&name=..%2Fleads.csv")[0], 404)
        self.assertEqual(self.req(f"/api/reply?c={self.c}&id=..%2Fleads")[0], 404)
        self.assertEqual(self.req("/api/campaign/create", {"name": "../escape"})[0], 400)
        self.assertEqual(json.loads(self.req(f"/api/page?c={self.c}&id=..%2Fleads")[1])["text"], "")
        self.assertEqual(self.req("/api/send")[0], 404)
        self.assertEqual(self.req(f"/api/suppress?c={self.c}", {"item": "bad item"})[0], 400)

    def test_visual_crm_and_inbox_endpoints(self):
        import base64
        # 1) Create new campaign from UI
        s, b = self.req("/api/campaign/create", {"name": "灯具-波兰"})
        self.assertEqual(s, 200, b)
        c2 = quote("灯具-波兰")

        # 2) Add lead & import CSV
        s, b = self.req(f"/api/lead/add?c={c2}", {
            "company": "Warsaw Light Sp. z o.o.", "website": "warsaw-light.pl",
            "country": "Poland", "emails": "info@warsaw-light.pl",
        })
        self.assertEqual(s, 200, b)
        csv_text = "company,website,emails\nKrakow LED,krakow-led.pl,temp@mailinator.com\nWarsaw Dup,warsaw-light.pl,\n"
        s, b = self.req(f"/api/lead/import?c={c2}", {"content": csv_text, "format": "csv", "country": "Poland"})
        self.assertEqual(s, 200, b)
        imp = json.loads(b)
        self.assertEqual(imp["added"], 1)
        self.assertEqual(imp["total"], 2)

        # 3) Verify emails offline via UI endpoint
        s, b = self.req(f"/api/verify?c={c2}", {"offline": True})
        self.assertEqual(s, 200, b)
        vres = json.loads(b)
        self.assertEqual(vres["valid"], 1)
        self.assertEqual(vres["invalid"], 1)

        # 4) Batch update & draft creation & profile save
        s, b = self.req(f"/api/lead/batch?c={c2}", {
            "ids": ["warsaw-light.pl", "krakow-led.pl"], "action": "update", "changes": {"grade": "A"},
        })
        self.assertEqual(s, 200, b)
        s, b = self.req(f"/api/draft/create?c={c2}", {
            "lead_id": "warsaw-light.pl", "subject": "LED Panels", "body": "Hi team,\n\n" + "word " * 35,
        })
        self.assertEqual(s, 200, b)
        self.assertEqual(self.req(f"/api/profile?c={c2}", {"text": "# Updated Profile\nMOQ: 300\n"})[0], 200)
        self.assertIn("MOQ: 300", json.loads(self.req(f"/api/profile?c={c2}")[1])["text"])

        # 5) Import .eml reply & update intent in UI
        eml = (
            "From: Piotr <info@warsaw-light.pl>\r\nTo: me@ factory.com\r\n"
            "Subject: Re: LED Panels\r\nMessage-ID: <r1@warsaw-light.pl>\r\n\r\n"
            "Please send your price list and catalog for 600x600 panels.\r\n"
        ).encode("utf-8")
        s, b = self.req(f"/api/inbox/import?c={c2}", {"files": [{"name": "r1.eml", "b64": base64.b64encode(eml).decode()}]})
        self.assertEqual(s, 200, b)
        self.assertEqual(json.loads(b)["matched"], 1)
        replies = json.loads(self.req(f"/api/replies?c={c2}")[1])
        self.assertEqual(replies[0]["intent"], "interested")
        rid = replies[0]["reply_id"]
        self.assertIn("price list", json.loads(self.req(f"/api/reply?c={c2}&id={rid}")[1])["clean_body"])
        s, b = self.req(f"/api/reply/intent?c={c2}", {
            "reply_id": rid, "intent": "interested", "summary": "索取波兰市场报价单", "status": "meeting",
        })
        self.assertEqual(s, 200, b)

        # 6) Batch delete one lead
        s, b = self.req(f"/api/lead/batch?c={c2}", {"ids": ["krakow-led.pl"], "action": "delete"})
        self.assertEqual(json.loads(b)["affected"], 1)


if __name__ == "__main__":
    unittest.main()
