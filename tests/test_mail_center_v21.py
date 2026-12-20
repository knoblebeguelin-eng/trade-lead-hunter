"""Comprehensive v2.1.0 acceptance test suite covering Scenarios 01 through 07 (100% local mock servers)."""
from __future__ import annotations

import datetime as _dt
import json
import os
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "trade-lead-hunter" / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SCRIPTS))

import _common as common  # noqa: E402
import _credentials as creds  # noqa: E402
import ai_workbench as wb  # noqa: E402
import dashboard as dashboard_mod  # noqa: E402
import enrich as enrich_mod  # noqa: E402
import inbox as inbox_mod  # noqa: E402
import mail_center as mail_mod  # noqa: E402
import send as send_mod  # noqa: E402
import verify_emails as verify_mod  # noqa: E402
from _common import Campaign  # noqa: E402
from test_acceptance_v12 import make_eml, run_cmd  # noqa: E402
from test_regression_v13 import _DashboardServer  # noqa: E402


class _ControllableMockSMTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, expected_password: str = "SmtpSecretCode!2026"):
        super().__init__(("127.0.0.1", 0), _ControllableMockSMTPHandler)
        self.expected_password = expected_password
        self.received: list[dict] = []
        self.lock = threading.Lock()
        self.first_send_gate: threading.Event | None = None
        self.first_send_entered = threading.Event()


class _ControllableMockSMTPHandler(socketserver.StreamRequestHandler):
    def _w(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode("utf-8"))
        self.wfile.flush()

    def handle(self):
        srv: _ControllableMockSMTPServer = self.server  # type: ignore[assignment]
        self._w("220 mock.local ESMTP")
        rcpts: list[str] = []
        mail_from = ""
        authed = False
        while True:
            raw_line = self.rfile.readline()
            if not raw_line:
                return
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            up = line.upper()
            if up.startswith(("EHLO", "HELO")):
                self._w("250-mock.local")
                self._w("250 AUTH PLAIN LOGIN")
            elif up.startswith("AUTH PLAIN"):
                parts = line.split(" ", 2)
                b64 = parts[2].strip() if len(parts) >= 3 else ""
                if not b64:
                    self._w("334 ")
                    b64 = self.rfile.readline().decode("utf-8", errors="replace").strip()
                import base64
                raw_auth = base64.b64decode(b64).decode("utf-8", errors="replace")
                pw = raw_auth.split("\x00")[-1]
                if pw != srv.expected_password:
                    self._w(f"535 5.7.8 Authentication failed for secret {pw}")
                else:
                    authed = True
                    self._w("235 2.7.0 Authentication successful")
            elif up.startswith("AUTH LOGIN"):
                import base64
                self._w("334 VXNlcm5hbWU6")
                _ = self.rfile.readline()
                self._w("334 UGFzc3dvcmQ6")
                pw_b64 = self.rfile.readline().decode("utf-8", errors="replace").strip()
                pw = base64.b64decode(pw_b64).decode("utf-8", errors="replace")
                if pw != srv.expected_password:
                    self._w(f"535 5.7.8 Authentication failed for secret {pw}")
                else:
                    authed = True
                    self._w("235 2.7.0 Authentication successful")
            elif up.startswith("NOOP"):
                self._w("250 2.0.0 OK")
            elif up.startswith("RSET"):
                rcpts = []
                self._w("250 2.0.0 OK")
            elif up.startswith("MAIL FROM:"):
                if not authed:
                    self._w("530 5.7.0 Authentication required")
                    continue
                mail_from = line.split(":", 1)[1].strip()
                rcpts = []
                self._w("250 2.1.0 OK")
            elif up.startswith("RCPT TO:"):
                addr = line.split(":", 1)[1].strip().strip("<>")
                if "reject550@" in addr.lower():
                    self._w("550 5.1.1 User unknown")
                else:
                    rcpts.append(addr)
                    self._w("250 2.1.5 OK")
            elif up == "DATA":
                self._w("354 End data with <CR><LF>.<CR><LF>")
                buf = []
                while True:
                    dl = self.rfile.readline()
                    if not dl:
                        return
                    s_dl = dl.decode("utf-8", errors="replace")
                    if s_dl.rstrip("\r\n") == ".":
                        break
                    buf.append(s_dl)
                if any("dropmid@" in r.lower() for r in rcpts):
                    # Simulate sudden connection drop AFTER DATA '.' before 250 OK -> ambiguous / 待核实!
                    try:
                        self.connection.close()
                    except Exception:
                        pass
                    return
                if srv.first_send_gate is not None and not srv.first_send_entered.is_set():
                    srv.first_send_entered.set()
                    srv.first_send_gate.wait(timeout=5.0)
                with srv.lock:
                    srv.received.append({
                        "mail_from": mail_from,
                        "rcpts": list(rcpts),
                        "data": "".join(buf),
                    })
                self._w("250 2.0.0 Queued as MOCK123")
            elif up == "QUIT":
                self._w("221 2.0.0 Bye")
                return
            else:
                self._w("250 OK")


class _FailingMockIMAPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, fail_auth: bool = True):
        super().__init__(("127.0.0.1", 0), _FailingMockIMAPHandler)
        self.fail_auth = fail_auth


class _FailingMockIMAPHandler(socketserver.StreamRequestHandler):
    def _w(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode("utf-8"))
        self.wfile.flush()

    def handle(self):
        srv: _FailingMockIMAPServer = self.server  # type: ignore[assignment]
        self._w("* OK Mock IMAP4rev1 Ready")
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line:
                continue
            parts = line.split(" ", 2)
            tag = parts[0]
            cmd = parts[1].upper() if len(parts) > 1 else ""
            if cmd == "CAPABILITY":
                self._w("* CAPABILITY IMAP4rev1 AUTH=PLAIN")
                self._w(f"{tag} OK CAPABILITY completed")
            elif cmd == "LOGIN":
                if srv.fail_auth:
                    # Echo the rest of line (which includes password!) to prove sanitizer scrubs it!
                    self._w(f"{tag} NO [AUTHENTICATIONFAILED] IMAP disabled or bad credentials: {parts[2] if len(parts)>2 else ''}")
                else:
                    self._w(f"{tag} OK LOGIN completed")
            elif cmd == "ID":
                self._w('* ID ("name" "MockIMAP")')
                self._w(f"{tag} OK ID completed")
            elif cmd == "SELECT":
                self._w("* 0 EXISTS")
                self._w(f"{tag} OK [READ-ONLY] SELECT completed")
            elif cmd == "LOGOUT":
                self._w("* BYE Logging out")
                self._w(f"{tag} OK LOGOUT completed")
                return
            else:
                self._w(f"{tag} OK {cmd} completed")


class MailCenterV21AcceptanceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self._old_home = os.environ.get("TLH_HOME")
        os.environ["TLH_HOME"] = str(self.base / "tlh_home")
        self.leads_root = common.set_data_root(self.base / "leads_root")
        self.smtp_srv = _ControllableMockSMTPServer()
        threading.Thread(target=self.smtp_srv.serve_forever, daemon=True).start()
        self.api = _DashboardServer(self.leads_root)

    def tearDown(self):
        self.api.close()
        self.smtp_srv.shutdown()
        self.smtp_srv.server_close()
        if self._old_home is None:
            os.environ.pop("TLH_HOME", None)
        else:
            os.environ["TLH_HOME"] = self._old_home
        self._tmp.cleanup()

    def _bind_mock_smtp(self, camp: str, daily_cap: int = 30, min_delay: float = 0.0, max_delay: float = 0.0):
        s, b = self.api.call(f"/api/mail/account?c={quote(camp)}", {
            "preset": "custom",
            "host": "127.0.0.1",
            "port": self.smtp_srv.server_address[1],
            "ssl": False,
            "starttls": False,
            "imap_host": "127.0.0.1",
            "imap_port": 993,
            "imap_ssl": False,
            "user": "owner@exporter-test.de",
            "from_email": "owner@exporter-test.de",
            "from_name": "Alice Wang",
            "password": self.smtp_srv.expected_password,
            "signature": "Alice Wang | Export Sales\nShenzhen Starlight Co., Ltd.",
            "daily_cap": daily_cap,
            "min_delay": min_delay,
            "max_delay": max_delay,
        })
        self.assertEqual(s, 200, b)
        return json.loads(b)

    def _wait_mail_job_terminal(self, camp: str, timeout: float = 12.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            s, b = self.api.call(f"/api/mail/overview?c={quote(camp)}")
            self.assertEqual(s, 200, b)
            ov = json.loads(b)
            jobs = ov.get("jobs") or []
            if jobs and jobs[0]["status"] in ("done", "cancelled", "paused", "missed_schedule"):
                return ov
            time.sleep(0.06)
        self.fail(f"Mail job in {camp} did not reach terminal/resting state within {timeout}s")

    # =========================================================================
    # Scenario 01: 19 封模拟草稿复现 16 / 1 / 2 分组；全选只选 16 封；取消发 0 封；改选 3 封仅发 3 封
    # =========================================================================
    def test_01_19_drafts_16_1_2_grouping_select_all_cancel_and_send_3(self):
        camp = "验收01-十九封筛选"
        self.api.call("/api/campaign/create", {"name": camp})
        c = Campaign(self.leads_root / camp)
        self._bind_mock_smtp(camp, daily_cap=30, min_delay=0.0, max_delay=0.0)

        body = (
            "Hi purchasing team,\n\n"
            "I noticed your wholesale catalog supplies commercial UGR<19 LED panel luminaires to regional electrical contractors.\n\n"
            "We manufacture ENEC and CE certified flicker-free panels at a 300-piece MOQ with 25-day lead time.\n\n"
            "Would our 2026 specification sheet and FOB price list be useful for your upcoming review?"
        )
        ver_map = {}
        rows = []
        ts = common.now()

        # 16 pass drafts (valid MX)
        for i in range(1, 17):
            dom = f"buyer-pass-{i:02d}.de"
            addr = f"purchasing@{dom}"
            r = {k: "" for k in common.FIELDS}
            r.update({
                "id": dom, "company": f"Pass Buyer {i:02d} GmbH", "website": f"https://{dom}",
                "domain": dom, "country": "Germany", "emails": addr, "email_check": "valid",
                "email_source": f"{addr} (mailto @ https://{dom}/kontakt)",
                "contact_page": f"https://{dom}/kontakt", "status": "drafted",
                "created_at": ts, "updated_at": ts,
            })
            rows.append(r)
            ver_map[addr] = {"status": "valid", "reason": "has_mx", "mx": [f"mx.{dom}"]}
            (c.drafts / f"pass_{i:02d}.md").write_text(
                f"---\nto: {addr}\nlead_id: {dom}\nsubject: Commercial LED panels for Buyer {i:02d}\nfollowup: 0\n---\n{body}\n",
                encoding="utf-8",
            )

        # 1 risky draft (no MX record -> implicit_mx_a_only)
        r_dom = "buyer-nomx-01.de"
        r_addr = f"info@{r_dom}"
        r_row = {k: "" for k in common.FIELDS}
        r_row.update({
            "id": r_dom, "company": "Risky NoMX GmbH", "website": f"https://{r_dom}",
            "domain": r_dom, "country": "Germany", "emails": r_addr, "email_check": "risky",
            "status": "drafted", "created_at": ts, "updated_at": ts,
        })
        rows.append(r_row)
        ver_map[r_addr] = {"status": "risky", "reason": "implicit_mx_a_only", "mx": []}
        (c.drafts / "risky_01.md").write_text(
            f"---\nto: {r_addr}\nlead_id: {r_dom}\nsubject: LED panels for Risky NoMX\nfollowup: 0\n---\n{body}\n",
            encoding="utf-8",
        )

        # 2 blocked drafts (recipient domain does not exist -> nxdomain)
        for j in (1, 2):
            b_dom = f"dead-nxdomain-{j:02d}.invalidtld"
            b_addr = f"info@{b_dom}"
            b_row = {k: "" for k in common.FIELDS}
            b_row.update({
                "id": b_dom, "company": f"Dead Domain {j}", "website": f"https://{b_dom}",
                "domain": b_dom, "country": "Germany", "emails": b_addr, "email_check": "invalid",
                "status": "drafted", "created_at": ts, "updated_at": ts,
            })
            rows.append(b_row)
            ver_map[b_addr] = {"status": "invalid", "reason": "nxdomain", "mx": []}
            (c.drafts / f"blocked_{j:02d}.md").write_text(
                f"---\nto: {b_addr}\nlead_id: {b_dom}\nsubject: LED panels for Dead {j}\nfollowup: 0\n---\n{body}\n",
                encoding="utf-8",
            )

        c.save(rows)
        c.email_verify_json.write_text(json.dumps(ver_map, indent=2), encoding="utf-8")

        # 1) Check Dashboard queue: exact 16 / 1 / 2 grouping, 0 default selected, Select-All selects ONLY 16!
        s_q, b_q = self.api.call(f"/api/mail/queue?c={quote(camp)}&kind=cold")
        self.assertEqual(s_q, 200, b_q)
        q_data = json.loads(b_q)
        self.assertEqual(q_data["counts"], {"total": 19, "pass": 16, "risky": 1, "blocked": 2})
        self.assertEqual(q_data["default_selected"], [])  # 首次进入时不勾选
        self.assertEqual(len(q_data["select_all_pass_names"]), 16)
        self.assertNotIn("risky_01.md", q_data["select_all_pass_names"])
        self.assertNotIn("blocked_01.md", q_data["select_all_pass_names"])
        self.assertIn("检查通过不代表对方一定能收到", q_data["disclaimer"])

        # Verify CLI send.py dry run shares the exact same judgment (16 OK + 1 WARN = 17 non-error, 2 ERROR)
        cli_dry = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--show", "0"])
        self.assertIn("17/19 drafts valid", cli_dry.stdout)
        self.assertEqual(len(self.smtp_srv.received), 0)

        # Verify blocked draft is forbidden from confirmation, and risky draft without individual ack is rejected
        self.assertEqual(self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold", "selected_names": ["blocked_01.md"],
        })[0], 400)
        self.assertEqual(self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold", "selected_names": ["risky_01.md"], "risk_ack_names": [],
        })[0], 400)

        # 2) Ordinary preview + prepare 16 + Cancel -> sends 0 emails!
        s_prev, b_prev = self.api.call(f"/api/mail/preview?c={quote(camp)}&name=pass_01.md")
        self.assertEqual(s_prev, 200, b_prev)
        prev = json.loads(b_prev)
        self.assertIn("won't email you again", prev["rendered_body"])  # 包含退订说明
        self.assertIn("Alice Wang | Export Sales", prev["rendered_body"])  # 包含发件人署名
        self.assertIn("mailto @ https://buyer-pass-01.de/kontakt", prev["check"]["email_source"])

        s_p16, b_p16 = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold", "selected_names": q_data["select_all_pass_names"],
        })
        self.assertEqual(s_p16, 200, b_p16)
        tok16 = json.loads(b_p16)["confirm_token"]
        self.api.call(f"/api/mail/cancel_confirm?c={quote(camp)}", {"confirm_token": tok16})
        self.assertEqual(len(self.smtp_srv.received), 0)  # 取消时发出 0 封

        # 3) Change selection to 3 drafts -> button reads "确认发送 3 封", delivers ONLY those 3!
        chosen_3 = ["pass_01.md", "pass_02.md", "pass_03.md"]
        s_p3, b_p3 = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold", "selected_names": chosen_3,
        })
        self.assertEqual(s_p3, 200, b_p3)
        prep3 = json.loads(b_p3)
        self.assertEqual(prep3["button_text"], "确认发送 3 封")
        self.assertEqual(prep3["selected_count"], 3)
        self.assertEqual(prep3["excluded_count"], 16)

        s_go, b_go = self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {
            "confirm_token": prep3["confirm_token"],
        })
        self.assertEqual(s_go, 200, b_go)
        ov = self._wait_mail_job_terminal(camp)
        self.assertEqual(ov["jobs"][0]["sent_count"], 3)
        self.assertEqual(len(self.smtp_srv.received), 3)
        delivered_rcpts = [m["rcpts"][0] for m in self.smtp_srv.received]
        self.assertEqual(delivered_rcpts, [
            "purchasing@buyer-pass-01.de",
            "purchasing@buyer-pass-02.de",
            "purchasing@buyer-pass-03.de",
        ])
        # Remaining 13 pass + 1 risky + 2 blocked = 16 drafts untouched in queue
        self.assertEqual(ov["cold_queue"]["counts"]["total"], 16)

    # =========================================================================
    # Scenario 02: 测试信仅发给本人且不改客户状态；正式发送区分“服务器已接收”“失败”“待核实”（不写成已送达）
    # =========================================================================
    def test_02_test_send_to_self_and_server_accepted_vs_failed_vs_uncertain(self):
        camp = "验收02-试发与三态回执"
        self.api.call("/api/campaign/create", {"name": camp})
        c = Campaign(self.leads_root / camp)
        self._bind_mock_smtp(camp)

        body = (
            "Hi team,\n\n"
            "We manufacture certified commercial LED panel lights for European electrical wholesalers at 300 pcs MOQ.\n\n"
            "Would our 2026 distributor price list be helpful?"
        )
        ver_map = {}
        for lid, addr in [
            ("ok-buyer.de", "ok@ok-buyer.de"),
            ("bad-rcpt.de", "reject550@bad-rcpt.de"),
            ("drop-conn.de", "dropmid@drop-conn.de"),
        ]:
            self.api.call(f"/api/lead/add?c={quote(camp)}", {
                "company": lid, "website": lid, "emails": addr, "email_check": "valid", "status": "drafted",
            })
            ver_map[addr] = {"status": "valid", "reason": "has_mx"}
            (c.drafts / f"{lid}.md").write_text(
                f"---\nto: {addr}\nlead_id: {lid}\nsubject: Panels for {lid}\nfollowup: 0\n---\n{body}\n",
                encoding="utf-8",
            )
        c.email_verify_json.write_text(json.dumps(ver_map), encoding="utf-8")

        # 1) Test send to self -> even if payload maliciously tries to pass another `to`, it ONLY sends to owner!
        s_ts, b_ts = self.api.call(f"/api/mail/test_send?c={quote(camp)}", {
            "name": "ok-buyer.de.md", "to": "hacker@external.de",
        })
        self.assertEqual(s_ts, 200, b_ts)
        self.assertEqual(len(self.smtp_srv.received), 1)
        self.assertEqual(self.smtp_srv.received[0]["rcpts"], ["owner@exporter-test.de"])
        self.assertIn("Subject: [TEST] Panels for ok-buyer.de", self.smtp_srv.received[0]["data"])
        # Lead status & sent_log & draft file MUST remain unchanged
        leads_by_id = {r["id"]: r for r in c.load()}
        self.assertEqual(leads_by_id["ok-buyer.de"]["status"], "drafted")
        self.assertEqual(len(send_mod.read_log(c)), 0)
        self.assertTrue((c.drafts / "ok-buyer.de.md").exists())

        # 2) Real send across 3 recipients -> 服务器已接收 / 失败 / 待核实 (never "已送达")
        _, b_prep = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold",
            "selected_names": ["ok-buyer.de.md", "bad-rcpt.de.md", "drop-conn.de.md"],
        })
        tok = json.loads(b_prep)["confirm_token"]
        self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {"confirm_token": tok})
        ov = self._wait_mail_job_terminal(camp)

        by_draft = {h["draft"]: h for h in ov["history"] if h["job_id"] != "test_self"}
        self.assertEqual(by_draft["ok-buyer.de.md"]["outcome"], "server_accepted")
        self.assertEqual(by_draft["ok-buyer.de.md"]["outcome_label"], "服务器已接收")
        self.assertEqual(by_draft["bad-rcpt.de.md"]["outcome"], "failed")
        self.assertEqual(by_draft["bad-rcpt.de.md"]["outcome_label"], "失败")
        self.assertEqual(by_draft["drop-conn.de.md"]["outcome"], "uncertain")
        self.assertEqual(by_draft["drop-conn.de.md"]["outcome_label"], "待核实")

        for h in ov["history"]:
            self.assertNotIn("已送达", h["outcome_label"])

        leads_after = {r["id"]: r for r in c.load()}
        self.assertEqual(leads_after["ok-buyer.de"]["status"], "sent")
        self.assertEqual(leads_after["bad-rcpt.de"]["status"], "bounced")
        # Uncertain lead was NOT falsely marked sent, and draft is locked against automatic/manual resend!
        self.assertEqual(leads_after["drop-conn.de"]["status"], "drafted")
        self.assertTrue((c.drafts / "drop-conn.de.md").exists())
        q_after = ov["cold_queue"]
        drop_q_item = next(x for x in q_after["items"] if x["name"] == "drop-conn.de.md")
        self.assertEqual(drop_q_item["group"], "blocked")
        self.assertTrue(any("待核实" in e for e in drop_q_item["errors"]))

    # =========================================================================
    # Scenario 03: 版本锁定失效；排队后新增退订投递前拦截；确认 3 封仅剩 2 个名额最多发 2 封并明确提示
    # =========================================================================
    def test_03_post_queue_unsubscribe_interception_and_daily_quota_cap_2_of_3(self):
        camp = "验收03-退订拦截与额度"
        self.api.call("/api/campaign/create", {"name": camp})
        c = Campaign(self.leads_root / camp)
        self._bind_mock_smtp(camp, daily_cap=5, min_delay=0.05, max_delay=0.05)

        body = (
            "Hi purchasing manager,\n\n"
            "We supply ENEC certified commercial LED panel lights to European wholesalers with 25-day delivery.\n\n"
            "May I share our 2026 distributor price list?"
        )
        ver_map = {}
        for i in range(1, 7):
            dom = f"qbuyer-{i}.de"
            addr = f"info@{dom}"
            self.api.call(f"/api/lead/add?c={quote(camp)}", {
                "company": f"Quota Buyer {i}", "website": dom, "emails": addr, "email_check": "valid",
            })
            ver_map[addr] = {"status": "valid", "reason": "has_mx"}
            (c.drafts / f"d{i}.md").write_text(
                f"---\nto: {addr}\nlead_id: {dom}\nsubject: LED catalog {i}\nfollowup: 0\n---\n{body}\n",
                encoding="utf-8",
            )
        c.email_verify_json.write_text(json.dumps(ver_map), encoding="utf-8")

        # Part A: Modifying draft after prepare_confirm invalidates the confirmation token!
        _, b_p0 = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold", "selected_names": ["d1.md"],
        })
        tok0 = json.loads(b_p0)["confirm_token"]
        self.api.call(f"/api/mail/draft_update?c={quote(camp)}", {
            "name": "d1.md", "subject": "Modified Subject After Confirm",
        })
        s_inv, b_inv = self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {"confirm_token": tok0})
        self.assertEqual(s_inv, 400, b_inv)
        self.assertIn("失效", b_inv)
        self.assertEqual(len(self.smtp_srv.received), 0)

        # Part B: Unsubscribe added AFTER queuing (while d1 is mid-send) -> d2 intercepted BEFORE send!
        gate = threading.Event()
        self.smtp_srv.first_send_gate = gate
        self.smtp_srv.first_send_entered.clear()
        _, b_p1 = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold", "selected_names": ["d1.md", "d2.md"],
        })
        tok1 = json.loads(b_p1)["confirm_token"]
        self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {"confirm_token": tok1})
        self.assertTrue(self.smtp_srv.first_send_entered.wait(timeout=4.0))

        # Add info@qbuyer-2.de to suppression list while job is already running!
        s_sup, _ = self.api.call(f"/api/suppress?c={quote(camp)}", {"item": "info@qbuyer-2.de"})
        self.assertEqual(s_sup, 200)
        gate.set()
        self.smtp_srv.first_send_gate = None

        ov1 = self._wait_mail_job_terminal(camp)
        self.assertEqual(len(self.smtp_srv.received), 1)
        self.assertEqual(self.smtp_srv.received[0]["rcpts"], ["info@qbuyer-1.de"])
        d2_hist = next(h for h in ov1["history"] if h["draft"] == "d2.md")
        self.assertEqual(d2_hist["outcome"], "blocked_pre_send")
        self.assertIn("suppressed", d2_hist["error"])

        # Part C: Daily cap = 5; 1 already sent (d1) + add 2 prior sent_log entries today => 3/5 used (ONLY 2 SLOTS LEFT!)
        for k in (91, 92):
            send_mod.append_log(c, {
                "sent_at": common.now(), "date": common.today(), "lead_id": f"old{k}.de",
                "to": f"old{k}@old{k}.de", "subject": "Old", "followup": "0",
                "message_id": f"<old{k}@local>", "draft": f"old{k}.md",
            })

        # Select 3 valid drafts (d3, d4, d5) when only 2 daily quota slots remain
        s_p2, b_p2 = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold", "selected_names": ["d3.md", "d4.md", "d5.md"],
        })
        self.assertEqual(s_p2, 200, b_p2)
        prep2 = json.loads(b_p2)
        self.assertEqual(prep2["quota_remaining"], 2)
        self.assertEqual(prep2["over_quota_count"], 1)
        self.assertIn("最多投递前 2 封", prep2["quota_warning"])

        self.smtp_srv.received.clear()
        self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {"confirm_token": prep2["confirm_token"]})
        ov2 = self._wait_mail_job_terminal(camp)
        self.assertEqual(len(self.smtp_srv.received), 2)  # 最多发 2 封!
        self.assertEqual(ov2["jobs"][0]["sent_count"], 2)
        self.assertIn("已达今日发信上限", ov2["jobs"][0]["status_note"])
        d5_hist = next(h for h in ov2["history"] if h["draft"] == "d5.md")
        self.assertEqual(d5_hist["outcome"], "skipped_quota")
        self.assertIn("额度已满", d5_hist["error"])

    # =========================================================================
    # Scenario 04: 暂停后不启动下一封，取消不影响已发；双击/并行/服务重启不重发；待核实需人工核实；错过定时先提示
    # =========================================================================
    def test_04_pause_cancel_idempotency_double_click_restart_and_uncertain_lock(self):
        camp = "验收04-暂停恢复与防重"
        self.api.call("/api/campaign/create", {"name": camp})
        c = Campaign(self.leads_root / camp)
        self._bind_mock_smtp(camp, daily_cap=30, min_delay=0.35, max_delay=0.35)

        body = (
            "Hi purchasing team,\n\n"
            "We manufacture ENEC and CE certified UGR<19 LED panel lights for commercial office lighting distributors and electrical wholesalers in Europe.\n\n"
            "Would our 2026 distributor specification sheet and FOB price list be useful?"
        )
        ver_map = {}
        for i in range(1, 7):
            dom = f"pclient-{i}.de"
            addr = f"ek@{dom}"
            self.api.call(f"/api/lead/add?c={quote(camp)}", {
                "company": f"Pause Client {i}", "website": dom, "emails": addr, "email_check": "valid",
            })
            ver_map[addr] = {"status": "valid", "reason": "has_mx"}
            (c.drafts / f"p{i}.md").write_text(
                f"---\nto: {addr}\nlead_id: {dom}\nsubject: LED inquiry {i}\nfollowup: 0\n---\n{body}\n",
                encoding="utf-8",
            )
        c.email_verify_json.write_text(json.dumps(ver_map), encoding="utf-8")

        # 1) Double-click same confirm_token & parallel-tab second token MUST NOT double-send!
        _, bp_a = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {"kind": "cold", "selected_names": ["p1.md"]})
        _, bp_b = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {"kind": "cold", "selected_names": ["p1.md"]})
        tok_a = json.loads(bp_a)["confirm_token"]
        tok_b = json.loads(bp_b)["confirm_token"]

        s_first, _ = self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {"confirm_token": tok_a})
        self.assertEqual(s_first, 200)
        # Double-click with same token -> 400
        s_dbl, _ = self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {"confirm_token": tok_a})
        self.assertEqual(s_dbl, 400)
        # Parallel browser window submitting tok_b for same recipient -> 400
        s_par, _ = self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {"confirm_token": tok_b})
        self.assertEqual(s_par, 400)
        self._wait_mail_job_terminal(camp)
        self.assertEqual(len(self.smtp_srv.received), 1)

        # 2) Pause prevents starting next email; Cancel preserves already-sent records; Restart never resends!
        self.smtp_srv.received.clear()
        gate = threading.Event()
        self.smtp_srv.first_send_gate = gate
        self.smtp_srv.first_send_entered.clear()

        _, bp_multi = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold", "selected_names": ["p2.md", "p3.md", "p4.md"],
        })
        res_start = json.loads(self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {
            "confirm_token": json.loads(bp_multi)["confirm_token"],
        })[1])
        jid = res_start["job"]["job_id"]
        self.assertTrue(self.smtp_srv.first_send_entered.wait(timeout=4.0))

        # Request Pause while p2 is finishing -> p2 finishes, p3 MUST NOT start!
        s_pause, _ = self.api.call(f"/api/mail/job_control?c={quote(camp)}", {"job_id": jid, "action": "pause"})
        self.assertEqual(s_pause, 200)
        gate.set()
        self.smtp_srv.first_send_gate = None

        ov_paused = self._wait_mail_job_terminal(camp)
        self.assertEqual(ov_paused["jobs"][0]["status"], "paused")
        time.sleep(0.5)  # Even after delay window, p3 does NOT start!
        self.assertEqual(len(self.smtp_srv.received), 1)
        self.assertEqual(self.smtp_srv.received[0]["rcpts"], ["ek@pclient-2.de"])

        # Simulate server restart -> p2 is NOT resent, remaining task stays paused!
        dashboard_mod.MAIL_MGR.simulate_server_restart_for_campaign(c)
        time.sleep(0.2)
        self.assertEqual(len(self.smtp_srv.received), 1)

        # Cancel remaining tasks (p3, p4) -> p2's sent record in sent_log.csv and status='sent' stay intact!
        s_can, _ = self.api.call(f"/api/mail/job_control?c={quote(camp)}", {"job_id": jid, "action": "cancel"})
        self.assertEqual(s_can, 200)
        log_rows = send_mod.read_log(c)
        self.assertEqual([r["to"] for r in log_rows], ["ek@pclient-1.de", "ek@pclient-2.de"])
        self.assertTrue((c.drafts / "p3.md").exists())

        # 3) Missed scheduled time while service offline -> prompts user ('missed_schedule') instead of auto-sending!
        future_dt = (_dt.datetime.now() + _dt.timedelta(seconds=2)).strftime("%Y-%m-%d %H:%M:%S")
        _, bp_sched = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "cold", "selected_names": ["p5.md"], "scheduled_at": future_dt,
        })
        sched_job = json.loads(self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {
            "confirm_token": json.loads(bp_sched)["confirm_token"],
        })[1])["job"]
        self.assertEqual(sched_job["status"], "scheduled")
        # Stop active worker to simulate panel offline across scheduled_at
        with dashboard_mod.MAIL_MGR._lock:
            for ctrl in dashboard_mod.MAIL_MGR._active_workers.values():
                ctrl["abort_on_restart"] = True
        time.sleep(2.4)
        dashboard_mod.MAIL_MGR.simulate_server_restart_for_campaign(c)
        ov_missed = json.loads(self.api.call(f"/api/mail/overview?c={quote(camp)}")[1])
        self.assertEqual(ov_missed["jobs"][0]["status"], "missed_schedule")
        self.assertEqual(len(self.smtp_srv.received), 1)  # Still 1 (p5 was NOT auto-sent late!)

        # Only after explicit human confirm_missed does p5 send
        self.api.call(f"/api/mail/job_control?c={quote(camp)}", {
            "job_id": sched_job["job_id"], "action": "confirm_missed",
        })
        self._wait_mail_job_terminal(camp)
        self.assertEqual(len(self.smtp_srv.received), 2)
        self.assertEqual(self.smtp_srv.received[-1]["rcpts"], ["ek@pclient-5.de"])

        # 4) Manual verification required for uncertain ('待核实') email before unlocking
        (c.drafts / "p_drop.md").write_text(
            f"---\nto: dropmid@pclient-6.de\nlead_id: pclient-6.de\nsubject: Drop test\nfollowup: 0\n---\n{body}\n",
            encoding="utf-8",
        )
        ver_map["dropmid@pclient-6.de"] = {"status": "valid", "reason": "has_mx"}
        c.email_verify_json.write_text(json.dumps(ver_map), encoding="utf-8")
        _, bp_u = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {"kind": "cold", "selected_names": ["p_drop.md"]})
        self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {"confirm_token": json.loads(bp_u)["confirm_token"]})
        ov_u = self._wait_mail_job_terminal(camp)
        u_item = next(h for h in ov_u["history"] if h["draft"] == "p_drop.md")
        self.assertEqual(u_item["outcome"], "uncertain")
        # Locked while uncertain
        self.assertEqual(self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {"kind": "cold", "selected_names": ["p_drop.md"]})[0], 400)
        # Human resolves as confirmed_not_sent -> unlocks draft
        s_res, _ = self.api.call(f"/api/mail/resolve_uncertain?c={quote(camp)}", {
            "item_id": u_item["item_id"], "resolution": "confirmed_not_sent",
        })
        self.assertEqual(s_res, 200)
        self.assertEqual(self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {"kind": "cold", "selected_names": ["p_drop.md"]})[0], 200)

    # =========================================================================
    # Scenario 05: 连续搜客两次手填画像不丢失；地名紧邻邮箱只提原地址；改备注/缺客户编号不能绕过暂停；历史退订保护
    # =========================================================================
    def test_05_profile_preserved_twice_adjacent_placename_email_and_hold_unbypassable(self):
        camp = "验收05-资料与暂停保护"
        self.api.call("/api/campaign/create", {"name": camp})
        c = Campaign(self.leads_root / camp)
        self.assertTrue(c.profile.exists())  # 首次建项目时初始化

        # Hand-edit profile.md with Company, Signature, MOQ, Promise restrictions, and Custom buyer types
        hand_written_profile = (
            "# Campaign profile · 获客项目画像\n\n"
            "## Product\n"
            "- Name / category: 商用 UGR<19 防眩光 LED 面板灯\n"
            "- MOQ: 500 片起订（混批单款不少于 200 片）\n\n"
            "## Selling points (only true, verifiable claims)\n"
            "- Certifications: CE, ENEC, RoHS\n"
            "- 承诺限制：严禁承诺 UL 认证、严禁承诺免费空运寄样或账期赊销 (OA)\n\n"
            "## Target market\n"
            "- Countries / cities (priority order): Germany\n"
            "- Buyer types to target: 德国电气工程总包商、区域照明专业批发连锁\n\n"
            "## Sender\n"
            "- Name & title: Alice Wang | Export Sales Director\n"
            "- Company: 深圳市星光光电科技有限公司 (Shenzhen Starlight Opto Co., Ltd.)\n"
        )
        self.api.call(f"/api/profile?c={quote(camp)}", {"text": hand_written_profile})

        # Mock websites where city/place names sit directly adjacent to email links/tags!
        fake_sites = {
            "https://munich-licht.de": (
                "<html><head><title>Munich Licht Großhandel</title></head><body>"
                "<p>Headquarters: Munich</p><a href=\"mailto:info@munich-licht.de\">info@munich-licht.de</a>"
                "<div>Branch Hamburg</div><span>sales@munich-licht.de</span>"
                "</body></html>"
            ),
            "https://berlin-elektro.de": (
                "<html><head><title>Berlin Elektro Import</title></head><body>"
                "<td>Berlin</td><td><a href=\"mailto:ek@berlin-elektro.de\">ek@berlin-elektro.de</a></td>"
                "</body></html>"
            ),
        }
        orig_fetch = enrich_mod.fetch
        orig_mx = verify_mod.check_domain_dns
        orig_web_hook = wb.WEB_SEARCH_HOOK
        orig_ai_hook = wb.AI_CALL_HOOK
        try:
            enrich_mod.fetch = lambda url, timeout=10.0: next(
                (url, doc) for pref, doc in fake_sites.items() if url.startswith(pref)
            )
            verify_mod.check_domain_dns = lambda dom, timeout=5.0: {"dns_status": "valid", "reason": "has_mx", "mx": [f"mx.{dom}"]}
            wb.AI_CALL_HOOK = lambda prompt, allow_web, s: '{"queries": ["LED Großhandel Deutschland"]}'

            # Search #1 -> finds munich-licht.de
            wb.WEB_SEARCH_HOOK = lambda q, limit: [
                {"company": "Munich Licht", "website": "https://munich-licht.de", "source": "web_search", "source_url": "https://munich-licht.de"}
            ]
            rec1 = {"logs": [], "progress": 0, "step": ""}
            res1 = wb.run_find_leads(c, {"product": "LED 面板灯", "country": "德国"}, wb.TaskContext(rec1, threading.Lock(), threading.Event()))
            self.assertEqual(res1["saved_leads"], 1)

            # Search #2 -> finds berlin-elektro.de
            wb.WEB_SEARCH_HOOK = lambda q, limit: [
                {"company": "Berlin Elektro", "website": "https://berlin-elektro.de", "source": "web_search", "source_url": "https://berlin-elektro.de"}
            ]
            rec2 = {"logs": [], "progress": 0, "step": ""}
            res2 = wb.run_find_leads(c, {"product": "LED 筒灯", "country": "德国"}, wb.TaskContext(rec2, threading.Lock(), threading.Event()))
            self.assertEqual(res2["saved_leads"], 1)

            # Search #3 -> 0 new results!
            wb.WEB_SEARCH_HOOK = lambda q, limit: []
            rec3 = {"logs": [], "progress": 0, "step": ""}
            res3 = wb.run_find_leads(c, {"product": "不存在的冷门词", "country": "德国"}, wb.TaskContext(rec3, threading.Lock(), threading.Event()))
            self.assertEqual(res3["saved_leads"], 0)
        finally:
            enrich_mod.fetch = orig_fetch
            verify_mod.check_domain_dns = orig_mx
            wb.WEB_SEARCH_HOOK = orig_web_hook
            wb.AI_CALL_HOOK = orig_ai_hook

        # Verify hand-written profile.md was NOT overwritten across 3 searches!
        prof_after = c.profile.read_text(encoding="utf-8")
        self.assertIn("深圳市星光光电科技有限公司", prof_after)
        self.assertIn("Alice Wang | Export Sales Director", prof_after)
        self.assertIn("500 片起订", prof_after)
        self.assertIn("严禁承诺 UL 认证", prof_after)
        self.assertIn("德国电气工程总包商、区域照明专业批发连锁", prof_after)

        # Verify adjacent place names ("Munich", "Hamburg", "Berlin") were NEVER glued into emails, and provenance was saved!
        by_id = {r["id"]: r for r in c.load()}
        m_emails = common.split_list(by_id["munich-licht.de"]["emails"])
        self.assertIn("info@munich-licht.de", m_emails)
        self.assertIn("sales@munich-licht.de", m_emails)
        self.assertTrue(all(not e.startswith(("munich", "hamburg")) for e in m_emails), m_emails)
        self.assertEqual(m_emails[0], "info@munich-licht.de")  # explicit mailto prioritized first!
        self.assertIn("mailto @ https://munich-licht.de", by_id["munich-licht.de"]["email_source"])
        self.assertEqual(by_id["berlin-elektro.de"]["emails"], "ek@berlin-elektro.de")

        # Pause hold & Unbound Draft Test: ambiguous company opt-out on multi-contact lead
        unsub_eml = make_eml(
            "Sales <sales@munich-licht.de>",
            "Re: LED panels",
            "Please stop emailing us and unsubscribe from this list.",
            "Sun, 20 Dec 2026 09:00:00 +0100",
            "<unsub-ambig@munich-licht.de>",
        )
        inbox_mod.process_messages(c, [unsub_eml])
        held_row = next(r for r in c.load() if r["id"] == "munich-licht.de")
        self.assertTrue(common.has_contact_hold(held_row))

        # Editing `notes` via Dashboard API and CLI MUST NOT lift the pause hold!
        self.api.call(f"/api/lead?c={quote(camp)}", {
            "id": "munich-licht.de", "changes": {"notes": "业务员修改了普通备注文字"},
        })
        run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "update", str(c.dir), "munich-licht.de", "--set", "notes=命令行再次修改备注"])
        held_row_after = next(r for r in c.load() if r["id"] == "munich-licht.de")
        self.assertTrue(common.has_contact_hold(held_row_after))

        # Unbound draft (`lead_id: ""`) to the remaining colleague `info@munich-licht.de` MUST ALSO be paused/blocked!
        body_ok = (
            "Hi Munich Licht team,\n\n"
            "We manufacture commercial UGR<19 LED panel lights for German electrical wholesalers at 500 pcs MOQ.\n\n"
            "Would our specification sheet be useful?"
        )
        (c.drafts / "unbound_colleague.md").write_text(
            f"---\nto: info@munich-licht.de\nlead_id: \nsubject: Inquiry\nfollowup: 0\n---\n{body_ok}\n",
            encoding="utf-8",
        )
        q_hold = json.loads(self.api.call(f"/api/mail/queue?c={quote(camp)}&kind=cold")[1])
        ub_item = next(x for x in q_hold["items"] if x["name"] == "unbound_colleague.md")
        self.assertEqual(ub_item["group"], "blocked")
        self.assertTrue(any("paused pending review" in e for e in ub_item["errors"]))
        cli_ub = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--show", "0"])
        self.assertIn("0/1 drafts valid", cli_ub.stdout)

        # Legacy multi-address suppression line: removing one preserves & verifies remaining addresses!
        c.suppression.write_text(
            (c.suppression.read_text(encoding="utf-8") if c.suppression.exists() else "")
            + "first@legacy-pair.de；second@legacy-pair.de；third@legacy-pair.de\n",
            encoding="utf-8",
        )
        s_un, b_un = self.api.call(f"/api/unsuppress?c={quote(camp)}", {"item": "second@legacy-pair.de"})
        self.assertEqual(s_un, 200, b_un)
        supp_after = c.suppressed()
        self.assertNotIn("second@legacy-pair.de", supp_after)
        self.assertIn("first@legacy-pair.de", supp_after)
        self.assertIn("third@legacy-pair.de", supp_after)

        # Migrated old backup: writing unsubscribe via CLI refuses silent backup write and prints formal target path!
        old_bkp = Campaign(self.base / "old_migrated_root" / "迁移测试项目")
        old_bkp.ensure()
        self.api.call("/api/root/import_legacy", {"source_root": str(old_bkp.dir.parent)})
        r_old_cli = run_cmd(
            [sys.executable, str(SCRIPTS / "leads.py"), "suppress", str(old_bkp.dir), "x@y.de"],
        )
        self.assertNotEqual(r_old_cli.returncode, 0)
        combined_out = r_old_cli.stdout + r_old_cli.stderr
        self.assertIn(str(self.leads_root / "迁移测试项目"), combined_out)

    # =========================================================================
    # Scenario 06: 同一邮件同步两次仅入库一次；回复成功或标记外部已发移出必回；新来信单独提醒；拒绝停发与缺日志待核实
    # =========================================================================
    def test_06_inbox_sync_dedupe_handled_reply_exits_urgent_and_new_reply_alerts(self):
        camp = "验收06-收件去重与必回核销"
        self.api.call("/api/campaign/create", {"name": camp})
        c = Campaign(self.leads_root / camp)
        self._bind_mock_smtp(camp)

        self.api.call(f"/api/lead/add?c={quote(camp)}", {
            "company": "Nordic Light AB", "website": "nordic-light.se",
            "emails": "anna@nordic-light.se", "grade": "A", "score": "90", "email_check": "valid",
        })
        self.api.call(f"/api/lead/add?c={quote(camp)}", {
            "company": "Declined Buyer GmbH", "website": "declined-buyer.de",
            "emails": "no@declined-buyer.de", "grade": "A", "score": "85", "email_check": "valid",
        })
        self.api.call(f"/api/lead/add?c={quote(camp)}", {
            "company": "Unlogged Sent Co", "website": "unlogged-sent.de",
            "emails": "info@unlogged-sent.de", "grade": "A", "score": "88",
            "email_check": "valid", "status": "sent",
        })

        # 1) Sync exact same inquiry twice (including a message with NO Message-ID and NO Date!) -> stored only ONCE!
        eml_1 = make_eml(
            "Anna Lind <anna@nordic-light.se>",
            "Re: UGR<19 600x600 LED panels",
            "Hello, please send your FOB quotation and MOQ for 800 pcs 600x600 panels.",
            "Sun, 20 Dec 2026 10:00:00 +0100",
            "<inq-1@nordic-light.se>",
        )
        raw_no_id = (
            b"From: Buyer <no@declined-buyer.de>\r\n"
            b"To: owner@exporter-test.de\r\n"
            b"Subject: Re: LED panels\r\n\r\n"
            b"We are not interested, we already have our current supplier.\r\n"
        )
        st_first = inbox_mod.process_messages(c, [eml_1, raw_no_id])
        self.assertEqual(st_first["matched"], 2)
        time.sleep(1.1)  # Advance wall-clock second to prove fallback digest does NOT depend on now()!
        st_second = inbox_mod.process_messages(c, [eml_1, raw_no_id])
        self.assertEqual(st_second["matched"], 0)
        self.assertEqual(st_second["skipped_duplicate"], 2)
        self.assertEqual(len(inbox_mod.load_replies(c)), 2)

        anna_rep = next(r for r in inbox_mod.load_replies(c) if r["lead_id"] == "nordic-light.se")
        rid_1 = anna_rep["reply_id"]

        # Create manual reply draft for rid_1 -> verify separated from cold queue & rid_1 is in '今日必回'
        s_rc, b_rc = self.api.call(f"/api/draft/create?c={quote(camp)}", {
            "kind": "reply",
            "reply_to_id": rid_1,
            "lead_id": "nordic-light.se",
            "to": "anna@nordic-light.se",
            "subject": "Re: UGR<19 600x600 LED panels quotation",
            "body": "Hi Anna,\n\nThank you for your inquiry. Our FOB price for 800 pcs is USD 14.50/pc with 20-day delivery.\n\nBest regards,\nAlice",
        })
        self.assertEqual(s_rc, 200, b_rc)
        rep_draft_name = json.loads(b_rc)["name"]

        ov_before = json.loads(self.api.call(f"/api/mail/overview?c={quote(camp)}")[1])
        self.assertEqual(ov_before["cold_queue"]["counts"]["total"], 0)
        self.assertEqual(ov_before["reply_queue"]["counts"]["total"], 1)

        plan_before = wb.build_daily_plan_data(c)
        self.assertEqual([u["reply_id"] for u in plan_before["urgent_replies"]], [rid_1])
        # Explicitly declined contact ('not_interested') is excluded from first-touch recommendations & blocked in cold drafts!
        self.assertNotIn("declined-buyer.de", [x["id"] for x in plan_before["ready_first_touch"]])
        # Sent without local log enters needs_review ('sent_without_log') and is NOT recommended for first touch!
        self.assertNotIn("unlogged-sent.de", [x["id"] for x in plan_before["ready_first_touch"]])
        self.assertTrue(any(
            x["id"] == "unlogged-sent.de" and x["kind"] == "sent_without_log" for x in plan_before["needs_review"]
        ))

        # Also verify a cold draft addressed to declined contact is blocked
        (c.drafts / "cold_to_declined.md").write_text(
            "---\nto: no@declined-buyer.de\nlead_id: declined-buyer.de\nsubject: Followup\nfollowup: 0\n---\n"
            "Hi team,\n\nWe supply commercial LED panels to German wholesalers at 300 pcs MOQ. Interested?\n",
            encoding="utf-8",
        )
        cold_q = mail_mod.get_mail_queue(c, "cold")
        self.assertEqual(cold_q["items"][0]["group"], "blocked")
        (c.drafts / "cold_to_declined.md").unlink()

        # 2) Human confirms & sends reply draft for rid_1 -> rid_1 exits "今日必回"!
        _, b_pr = self.api.call(f"/api/mail/prepare_confirm?c={quote(camp)}", {
            "kind": "reply", "selected_names": [rep_draft_name],
        })
        self.api.call(f"/api/mail/confirm_send?c={quote(camp)}", {"confirm_token": json.loads(b_pr)["confirm_token"]})
        self._wait_mail_job_terminal(camp)

        plan_after_reply = wb.build_daily_plan_data(c)
        self.assertEqual(plan_after_reply["urgent_replies"], [])

        # 3) Same buyer sends a NEW follow-up email -> triggers a NEW reminder in "今日必回", and marking external sent clears it too!
        eml_2 = make_eml(
            "Anna Lind <anna@nordic-light.se>",
            "Re: UGR<19 600x600 LED panels sample order",
            "Thanks Alice! Can we order 10 sample pieces in 4000K this week?",
            "Sun, 20 Dec 2026 15:30:00 +0100",
            "<inq-2@nordic-light.se>",
        )
        inbox_mod.process_messages(c, [eml_2])
        reps_now = inbox_mod.load_replies(c)
        rid_2 = next(r["reply_id"] for r in reps_now if r["message_id"] == "<inq-2@nordic-light.se>")

        plan_new_alert = wb.build_daily_plan_data(c)
        self.assertEqual([u["reply_id"] for u in plan_new_alert["urgent_replies"]], [rid_2])

        # Create reply draft 2 & mark as externally sent -> exits queue AND exits "今日必回"!
        _, b_rc2 = self.api.call(f"/api/draft/create?c={quote(camp)}", {
            "kind": "reply", "reply_to_id": rid_2, "lead_id": "nordic-light.se",
            "to": "anna@nordic-light.se", "subject": "Re: Sample order",
            "body": "Hi Anna,\n\nYes, 10 sample pieces in 4000K are in stock for DHL dispatch.\n\nBest,\nAlice",
        })
        rep2_name = json.loads(b_rc2)["name"]
        s_ext, _ = self.api.call(f"/api/mail/mark_external?c={quote(camp)}", {"name": rep2_name})
        self.assertEqual(s_ext, 200)
        self.assertEqual(wb.build_daily_plan_data(c)["urgent_replies"], [])

    # =========================================================================
    # Scenario 07: 发件成功、收件失败、AI 权限不足三项状态独立显示；待测试->已就绪；保留原输入；绝不泄露凭据
    # =========================================================================
    def test_07_independent_smtp_imap_ai_statuses_input_preservation_and_no_secret_leak(self):
        imap_srv = _FailingMockIMAPServer(fail_auth=True)
        threading.Thread(target=imap_srv.serve_forever, daemon=True).start()

        ai_mode_Holder = {"code": 403}
        ai_secret = "sk-live-super-secret-9988776655"
        mail_secret = self.smtp_srv.expected_password

        class _ControlledAIHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                code = ai_mode_Holder["code"]
                if code == 200:
                    payload = json.dumps({"choices": [{"message": {"content": '{"ok": true, "greeting": "Ready"}'}}]}).encode("utf-8")
                    self.send_response(200)
                else:
                    # Intentionally echo the secret key in upstream error body to verify sanitizer strips it!
                    payload = json.dumps({"error": f"Forbidden permission_denied for key {ai_secret}"}).encode("utf-8")
                    self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        ai_srv = ThreadingHTTPServer(("127.0.0.1", 0), _ControlledAIHandler)
        threading.Thread(target=ai_srv.serve_forever, daemon=True).start()
        ai_url = f"http://127.0.0.1:{ai_srv.server_address[1]}/v1"

        try:
            camp = "验收07-三态独立与凭据保护"
            self.api.call("/api/campaign/create", {"name": camp})
            c = Campaign(self.leads_root / camp)

            # 1) Save mailbox + AI config -> BEFORE testing, all 3 must show "待测试" (untested)!
            s_ma, b_ma = self.api.call(f"/api/mail/account?c={quote(camp)}", {
                "preset": "custom",
                "host": "127.0.0.1",
                "port": self.smtp_srv.server_address[1],
                "ssl": False,
                "starttls": False,
                "imap_host": "127.0.0.1",
                "imap_port": imap_srv.server_address[1],
                "imap_ssl": False,
                "user": "sales@exporter.de",
                "from_email": "sales@exporter.de",
                "password": mail_secret,
            })
            self.assertEqual(s_ma, 200, b_ma)
            ma_json = json.loads(b_ma)
            self.assertEqual(ma_json["statuses"]["smtp"]["state"], "untested")
            self.assertEqual(ma_json["statuses"]["smtp"]["status_label"], "待测试")
            self.assertEqual(ma_json["statuses"]["imap"]["state"], "untested")
            self.assertEqual(ma_json["statuses"]["imap"]["status_label"], "待测试")

            s_ai_set, b_ai_set = self.api.call("/api/ai/settings", {
                "mode": "api",
                "api_provider": "deepseek",
                "api_base_url": ai_url,
                "api_model": "deepseek-chat",
                "api_key": ai_secret,
            })
            self.assertEqual(s_ai_set, 200, b_ai_set)
            ai_info_0 = json.loads(b_ai_set)
            self.assertEqual(ai_info_0["active"]["state"], "untested")
            self.assertEqual(ai_info_0["active"]["status_label"], "待测试")
            self.assertFalse(ai_info_0["active"]["ready"])

            # Verify plaintext secrets are NEVER stored in smtp.json or config.json
            self.assertNotIn(mail_secret, c.smtp.read_text(encoding="utf-8"))
            cfg_file = Path(os.environ["TLH_HOME"]) / "config.json"
            self.assertNotIn(ai_secret, cfg_file.read_text(encoding="utf-8"))

            # 2) Test SMTP (succeeds -> 发件正常), IMAP (fails -> 收件失败), AI (403 -> 权限不足)
            s_ts, b_ts = self.api.call(f"/api/mail/test_smtp?c={quote(camp)}", {})
            self.assertEqual(s_ts, 200, b_ts)
            self.assertTrue(json.loads(b_ts)["ok"])

            s_ti, b_ti = self.api.call(f"/api/mail/test_imap?c={quote(camp)}", {})
            self.assertEqual(s_ti, 200, b_ti)
            self.assertFalse(json.loads(b_ti)["ok"])

            s_ta, b_ta = self.api.call("/api/ai/test", {})
            self.assertEqual(s_ta, 400, b_ta)

            # Verify all 3 statuses are displayed independently AND zero secrets leaked in any response!
            _, b_ov = self.api.call(f"/api/mail/overview?c={quote(camp)}")
            ov = json.loads(b_ov)
            self.assertEqual(ov["statuses"]["smtp"]["state"], "ready")
            self.assertEqual(ov["statuses"]["smtp"]["status_label"], "发件正常")
            self.assertEqual(ov["statuses"]["imap"]["state"], "error")
            self.assertEqual(ov["statuses"]["imap"]["status_label"], "收件失败")
            self.assertTrue(ov["statuses"]["imap"]["next_step"])
            self.assertEqual(ov["statuses"]["ai"]["state"], "permission_denied")
            self.assertEqual(ov["statuses"]["ai"]["status_label"], "权限不足")

            for blob in (b_ma, b_ai_set, b_ts, b_ti, b_ta, b_ov):
                self.assertNotIn(mail_secret, blob)
                self.assertNotIn(ai_secret, blob)

            # 3) Also verify 401 -> 未登录 ('not_logged_in'), timeout -> 请求超时, and 200 -> 已就绪 ('ready')!
            ai_mode_Holder["code"] = 401
            self.api.call("/api/ai/test", {})
            self.assertEqual(wb.get_engine_status()["active"]["state"], "not_logged_in")
            self.assertEqual(wb.get_engine_status()["active"]["status_label"], "未登录")

            ek_to, _ = wb.classify_ai_error("request timed out", is_timeout=True)
            self.assertEqual(ek_to, "timeout")

            ai_mode_Holder["code"] = 200
            s_ok, _ = self.api.call("/api/ai/test", {})
            self.assertEqual(s_ok, 200)
            self.assertEqual(wb.get_engine_status()["active"]["state"], "ready")
            self.assertEqual(wb.get_engine_status()["active"]["status_label"], "已就绪")
            self.assertTrue(wb.get_engine_status()["active"]["ready"])

            # Verify dashboard.html contains WB_INPUT_CACHE preservation & 3 header status pills
            html_txt = (SCRIPTS / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn("WB_INPUT_CACHE", html_txt)
            self.assertIn('id="st_smtp"', html_txt)
            self.assertIn('id="st_imap"', html_txt)
            self.assertIn('id="aibtn"', html_txt)

            # On Windows, also verify direct Win32 Advapi32 Credential Manager roundtrip & cleanup!
            if os.name == "nt":
                test_target = f"unit_test_ephemeral_{os.getpid()}"
                try:
                    self.assertTrue(creds.win32_cred_set(test_target, "Win32CredTestValue#2026"))
                    self.assertEqual(creds.win32_cred_get(test_target), "Win32CredTestValue#2026")
                finally:
                    creds.win32_cred_delete(test_target)
                self.assertEqual(creds.win32_cred_get(test_target), "")
        finally:
            imap_srv.shutdown()
            imap_srv.server_close()
            ai_srv.shutdown()
            ai_srv.server_close()


if __name__ == "__main__":
    unittest.main()
