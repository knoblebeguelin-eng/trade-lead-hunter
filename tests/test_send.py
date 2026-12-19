"""Real SMTP send path against a local fake SMTP server (no internet)."""
import json
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "trade-lead-hunter" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from _common import Campaign  # noqa: E402

RECEIVED = []


class FakeSMTP(socketserver.StreamRequestHandler):
    def w(self, line):
        self.wfile.write((line + "\r\n").encode())

    def handle(self):
        self.w("220 fake ESMTP")
        msg = None
        rcpts = []
        while True:
            line = self.rfile.readline().decode(errors="replace").rstrip("\r\n")
            if not line:
                return
            cmd = line.upper()
            if cmd.startswith("EHLO"):
                self.w("250-fake"); self.w("250 AUTH PLAIN")
            elif cmd.startswith("AUTH PLAIN"):
                self.w("235 ok")
            elif cmd.startswith("MAIL FROM"):
                rcpts = []; self.w("250 ok")
            elif cmd.startswith("RCPT TO"):
                if "refuse" in line:
                    self.w("550 no such user")
                else:
                    rcpts.append(line); self.w("250 ok")
            elif cmd == "DATA":
                self.w("354 go")
                buf = []
                while True:
                    l = self.rfile.readline().decode(errors="replace")
                    if l.rstrip("\r\n") == ".":
                        break
                    buf.append(l)
                RECEIVED.append({"rcpts": rcpts, "data": "".join(buf)})
                self.w("250 queued")
            elif cmd == "QUIT":
                self.w("221 bye"); return
            else:
                self.w("250 ok")


def run(*args):
    r = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise AssertionError(f"{args} failed:\n{r.stdout}\n{r.stderr}")
    return r.stdout


class SendTest(unittest.TestCase):
    def test_send(self):
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeSMTP)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory() as tmp:
            c = Path(tmp) / "camp"
            run(SCRIPTS / "leads.py", "init", c)
            run(SCRIPTS / "leads.py", "add", c, "--company", "A", "--website", "a.com")
            run(SCRIPTS / "leads.py", "add", c, "--company", "B", "--website", "b.com")
            (c / "smtp.json").write_text(json.dumps({
                "host": "127.0.0.1", "port": srv.server_address[1], "ssl": False, "starttls": False,
                "user": "u", "password": "p", "from_email": "me@mine.com", "from_name": "Me",
                "daily_cap": 2, "min_delay": 0, "max_delay": 0}), encoding="utf-8")
            body = "Hi team,\n\n" + "We supply certified LED panels to European wholesalers. " * 3 + "\nInterested?\n"
            for name, to, lid in [("a", "buyer@a.com", "a.com"), ("b", "refuse@b.com", "b.com"),
                                  ("c", "x@c.com", ""), ("d", "buyer@a.com", "")]:
                (c / "drafts" / f"{name}.md").write_text(
                    f"---\nto: {to}\nlead_id: {lid}\nsubject: Panels {name}\n---\n{body}", encoding="utf-8")
            out = run(SCRIPTS / "send.py", c)
            self.assertIn("another draft in this batch", out)  # d duplicates a
            out = run(SCRIPTS / "send.py", c, "--test-to", "me@mine.com")
            self.assertEqual(len(RECEIVED), 1)
            self.assertIn("[TEST]", RECEIVED[0]["data"])
            out = run(SCRIPTS / "send.py", c, "--send")
            # a sent, b refused (bounced), cap=2 -> c not attempted
            self.assertIn("sent -> buyer@a.com", out)
            self.assertIn("REFUSED refuse@b.com", out)
            leads = {r["id"]: r for r in Campaign(c).load()}
            self.assertEqual(leads["a.com"]["status"], "sent")
            self.assertEqual(leads["b.com"]["status"], "bounced")
            self.assertTrue((c / "drafts" / "sent").glob("*_a.md"))
            data = RECEIVED[-1]["data"]
            self.assertIn("List-Unsubscribe", data)
            self.assertIn("won't email you again", data)
            # re-run: a must not be re-sent (already emailed), d (same address) blocked too
            out = run(SCRIPTS / "send.py", c, "--send")
            self.assertNotIn("sent -> buyer@a.com", out)
            self.assertIn("already emailed buyer@a.com", out)
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    unittest.main()
