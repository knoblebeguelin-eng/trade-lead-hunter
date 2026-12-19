"""Tests for IMAP inbox fetching, bounce matching, quoted-reply stripping & intent recognition."""
import email.message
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
import inbox  # noqa: E402

QUOTED_OUR_COLD_EMAIL = (
    "\n\nOn Sat, 19 Dec 2026 at 10:00, Lily <sales@bright.example> wrote:\n"
    "> Would a price list for our custom-size panels be useful?\n"
    "> --\n"
    '> If this isn\'t relevant, just reply "no thanks" and I won\'t email you again.\n'
)


def make_eml(from_hdr: str, subject: str, body: str, msgid: str, in_reply_to: str = "", extra_headers: dict | None = None) -> bytes:
    m = email.message.EmailMessage()
    m["From"] = from_hdr
    m["To"] = "sales@bright.example"
    m["Subject"] = subject
    m["Date"] = "Sat, 19 Dec 2026 14:30:00 +0100"
    m["Message-ID"] = msgid
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
    for k, v in (extra_headers or {}).items():
        m[k] = v
    m.set_content(body)
    return m.as_bytes()


class FakeIMAPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, messages: list[bytes]):
        self.messages = messages
        super().__init__(("127.0.0.1", 0), FakeIMAPHandler)


class FakeIMAPHandler(socketserver.StreamRequestHandler):
    def send_line(self, line: str):
        self.wfile.write((line + "\r\n").encode("utf-8"))

    def handle(self):
        self.send_line("* OK Fake IMAP4rev1 ready")
        msgs: list[bytes] = self.server.messages  # type: ignore[attr-defined]
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line:
                continue
            tag, _, rest = line.partition(" ")
            cmd, _, arg = rest.partition(" ")
            cu = cmd.upper()
            if cu == "CAPABILITY":
                self.send_line("* CAPABILITY IMAP4rev1")
                self.send_line(f"{tag} OK CAPABILITY completed")
            elif cu == "LOGIN":
                self.send_line(f"{tag} OK LOGIN completed")
            elif cu == "ID":
                self.send_line("* ID NIL")
                self.send_line(f"{tag} OK ID completed")
            elif cu == "SELECT":
                self.send_line(f"* {len(msgs)} EXISTS")
                self.send_line(f"{tag} OK [READ-ONLY] SELECT completed")
            elif cu == "SEARCH":
                ids = " ".join(str(i) for i in range(1, len(msgs) + 1))
                self.send_line(f"* SEARCH {ids}".rstrip())
                self.send_line(f"{tag} OK SEARCH completed")
            elif cu == "FETCH":
                idx = int(arg.split()[0]) - 1
                payload = msgs[idx]
                self.wfile.write(f"* {idx + 1} FETCH (BODY[] {{{len(payload)}}}\r\n".encode("utf-8"))
                self.wfile.write(payload)
                self.wfile.write(b")\r\n")
                self.send_line(f"{tag} OK FETCH completed")
            elif cu == "LOGOUT":
                self.send_line("* BYE logging out")
                self.send_line(f"{tag} OK LOGOUT completed")
                return
            else:
                self.send_line(f"{tag} OK {cu} completed")


def run(*args):
    r = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise AssertionError(f"{args} failed:\n{r.stdout}\n{r.stderr}")
    return r.stdout


class InboxTest(unittest.TestCase):
    def test_imap_fetch_and_intent_recognition(self):
        emls = [
            # 1) High-intent German/English buyer quoting our email (containing "no thanks" in quote!)
            make_eml("Markus <info@acme-led.de>", "Re: LED panels",
                     "Hello Lily,\nPlease send your price list and MOQ for 600x600 UGR<19 panels." + QUOTED_OUR_COLD_EMAIL,
                     "<m1@acme-led.de>", in_reply_to="<sent1@bright.example>"),
            # 2) Referral to purchasing colleague (quoting our email containing "price list"!)
            make_eml("Reception <info@beta-light.de>", "Re: Panels",
                     "Hi, I am forwarding this. Please contact our purchasing manager klaus.buyer@beta-light.de directly."
                     + QUOTED_OUR_COLD_EMAIL,
                     "<m2@beta-light.de>"),
            # 3) Out-of-office auto-reply (must keep lead status 'sent')
            make_eml("Jan <jan@gamma.de>", "Abwesenheitsnotiz: LED panels",
                     "Ich bin bis Montag außer Haus (out of office).",
                     "<m3@gamma.de>", extra_headers={"Auto-Submitted": "auto-replied"}),
            # 4) Explicit opt-out
            make_eml("No Co <info@delta.de>", "Re: Panels",
                     "Please unsubscribe us from your mailing list." + QUOTED_OUR_COLD_EMAIL,
                     "<m4@delta.de>"),
            # 5) System bounce notification
            make_eml("Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
                     "Delivery Status Notification (Failure)",
                     "550 5.1.1 The email account dead@epsilon.de does not exist.",
                     "<m5@googlemail.com>", extra_headers={"X-Failed-Recipients": "dead@epsilon.de"}),
            # 6) Unrelated newsletter (must be ignored)
            make_eml("News <news@unrelated-media.org>", "Weekly Digest", "Hello world", "<m6@other>"),
        ]
        srv = FakeIMAPServer(emls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                c = Campaign(Path(tmp) / "camp")
                run(SCRIPTS / "leads.py", "init", c.dir)
                for comp, site, addr in [
                    ("ACME LED", "acme-led.de", "info@acme-led.de"),
                    ("Beta Light", "beta-light.de", "info@beta-light.de"),
                    ("Gamma", "gamma.de", "jan@gamma.de"),
                    ("Delta", "delta.de", "info@delta.de"),
                    ("Epsilon", "epsilon.de", "dead@epsilon.de"),
                ]:
                    run(SCRIPTS / "leads.py", "add", c.dir, "--company", comp, "--website", site,
                        "--emails", addr, "--status", "sent")

                (c.imap).write_text(json.dumps({
                    "host": "127.0.0.1", "port": srv.server_address[1], "ssl": False,
                    "user": "sales@bright.example", "password": "secret",
                }), encoding="utf-8")

                out = run(SCRIPTS / "inbox.py", "fetch", c.dir)
                st = json.loads(out)
                self.assertEqual(st["matched"], 5)
                self.assertEqual(st["unmatched"], 1)

                # Re-fetching must deduplicate by Message-ID
                st2 = json.loads(run(SCRIPTS / "inbox.py", "fetch", c.dir))
                self.assertEqual(st2["matched"], 0)
                self.assertEqual(st2["skipped_duplicate"], 5)

                leads = {r["id"]: r for r in c.load()}
                self.assertEqual(leads["acme-led.de"]["reply_intent"], "interested")
                self.assertEqual(leads["acme-led.de"]["status"], "replied")

                self.assertEqual(leads["beta-light.de"]["reply_intent"], "referral")
                # Extracted buyer email prepended to lead emails!
                self.assertTrue(leads["beta-light.de"]["emails"].startswith("klaus.buyer@beta-light.de;"))

                self.assertEqual(leads["gamma.de"]["reply_intent"], "out_of_office")
                self.assertEqual(leads["gamma.de"]["status"], "sent")  # NOT changed to replied

                self.assertEqual(leads["delta.de"]["status"], "unsubscribed")
                self.assertIn("info@delta.de", c.suppressed())

                self.assertEqual(leads["epsilon.de"]["status"], "bounced")
                self.assertIn("dead@epsilon.de", c.suppressed())

                # Host AI refines intent & sets status=meeting
                replies = inbox.load_replies(c)
                acme_rep = next(r for r in replies if r["lead_id"] == "acme-led.de")
                run(SCRIPTS / "inbox.py", "set-intent", c.dir, acme_rep["reply_id"],
                    "--intent", "interested", "--summary", "索取600x600面板灯报价与MOQ，已约周三电话", "--status", "meeting")
                leads = {r["id"]: r for r in c.load()}
                self.assertEqual(leads["acme-led.de"]["status"], "meeting")
                self.assertIn("已约周三电话", leads["acme-led.de"]["reply_summary"])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
