"""Comprehensive v1.3.0 regression tests covering every checkbox in the v1.2.0 QA review report."""
from __future__ import annotations

import csv
import io
import json
import os
import shutil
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
import inbox  # noqa: E402
from _common import DEMO_MARKER, MIGRATED_MARKER, Campaign  # noqa: E402
from test_acceptance_v12 import make_eml, run_bat, run_cmd  # noqa: E402


class _DashboardServer:
    def __init__(self, root: Path):
        self.prev_root = dashboard.Handler.root
        dashboard.Handler.root = root
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        self.base_url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def call(self, path: str, body: dict | None = None) -> tuple[int, str]:
        h = {"X-TLH": "1"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base_url + path, data=data, headers=h)) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode("utf-8")

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
        dashboard.Handler.root = self.prev_root


class RegressionV13Test(unittest.TestCase):
    # ---- Priority 1: Legacy unsubscribe import, sticky protection, multi-contact & backfill ----
    def test_imported_unsubscribes_all_four_scenarios_and_sticky_reimport(self):
        body = (
            "Hi purchasing team,\n\n"
            "We manufacture ENEC & CE certified UGR<19 LED panels for European lighting wholesalers at 300 pcs MOQ.\n\n"
            "Best regards,\nLily\n"
        )
        scenarios = [
            ("cn_bound", "公司名称,官网,邮箱,状态\n阿尔法照明,https://alpha1.de,buyer@alpha1.de,已退订", True),
            ("en_unbound", "公司名称,官网,邮箱,状态\n贝塔照明,https://beta2.de,buyer@beta2.de,unsubscribed", False),
            ("en_bound", "公司名称,官网,邮箱,状态\n伽马照明,https://gamma3.de,buyer@gamma3.de,unsubscribed", True),
            ("merge_onto_new", "公司名称,官网,邮箱,状态\n德尔塔照明,https://delta4.de,buyer@delta4.de,unsubscribed", True),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "leads_root"
            root.mkdir()
            api = _DashboardServer(root)
            try:
                for name, csv_text, bind_lead_id in scenarios:
                    with self.subTest(scenario=name):
                        self.assertEqual(api.call("/api/campaign/create", {"name": name})[0], 200)
                        cq = quote(name)
                        c = Campaign(root / name)
                        if name == "merge_onto_new":
                            s0, _ = api.call(f"/api/lead/import?c={cq}", {
                                "content": "公司名称,官网,邮箱,状态\n德尔塔照明,https://delta4.de,buyer@delta4.de,new",
                            })
                            self.assertEqual(s0, 200)
                            self.assertEqual(c.load()[0]["status"], "new")

                        s_imp, b_imp = api.call(f"/api/lead/import?c={cq}", {"content": csv_text})
                        self.assertEqual(s_imp, 200, b_imp)
                        lead = c.load()[0]
                        addr = lead["emails"]
                        self.assertEqual(lead["status"], "unsubscribed")
                        self.assertIn(addr, c.suppressed(), f"{name}: {addr} missing from suppression.txt")

                        # Panel must refuse creating ANY draft to that address/lead
                        s_dc, _ = api.call(f"/api/draft/create?c={cq}", {
                            "lead_id": lead["id"] if bind_lead_id else "",
                            "to": addr, "subject": "LED catalog", "body": body,
                        })
                        self.assertEqual(s_dc, 400)

                        # Seed a real inquiry reply so we can also test manual reply blocking (kind: reply)
                        eml = make_eml(f"Buyer <{addr}>", "Re: LED", "Please send price list.",
                                       "Thu, 17 Dec 2026 10:00:00 +0100", f"<msg-{name}@{lead['id']}>")
                        inbox.process_messages(c, [eml])
                        rid = inbox.load_replies(c)[0]["reply_id"]
                        lid_line = f"lead_id: {lead['id']}\n" if bind_lead_id else ""

                        # 1) Cold draft -> 0/1 blocked
                        (c.drafts / "d.md").write_text(
                            f"---\nto: {addr}\n{lid_line}subject: Catalog\nfollowup: 0\n---\n{body}", encoding="utf-8",
                        )
                        r_cold = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir)])
                        self.assertIn("0/1 drafts valid", r_cold.stdout, r_cold.stdout)
                        self.assertIn(f"suppressed: {addr}", r_cold.stdout)

                        # 2) Follow-up draft -> 0/1 blocked
                        (c.drafts / "d.md").write_text(
                            f"---\nto: {addr}\n{lid_line}subject: Re: Catalog\nfollowup: 1\n---\n{body}", encoding="utf-8",
                        )
                        r_fu = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir)])
                        self.assertIn("0/1 drafts valid", r_fu.stdout, r_fu.stdout)

                        # 3) Manual inquiry reply draft (kind: reply) -> 0/1 blocked
                        (c.drafts / "d.md").write_text(
                            f"---\nkind: reply\nreply_to_id: {rid}\nin_reply_to: <msg-{name}@{lead['id']}>\n"
                            f"to: {addr}\n{lid_line}subject: Re: LED\n---\n{body}",
                            encoding="utf-8",
                        )
                        r_rep = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--replies"])
                        self.assertIn("0/1 drafts valid", r_rep.stdout, r_rep.stdout)

                        # 4) Re-importing an ordinary 'new' list MUST NOT clear unsubscribed
                        api.call(f"/api/lead/import?c={cq}", {
                            "content": f"公司名称,官网,邮箱,状态\n{lead['company']},https://{lead['id']},{addr},new",
                        })
                        self.assertEqual(c.load()[0]["status"], "unsubscribed")
                        self.assertIn(addr, c.suppressed())
            finally:
                api.close()

    def test_multi_contact_company_specific_suppression_unknown_status_and_backfill(self):
        body = (
            "Hi Alice,\n\n"
            "We supply ENEC certified UGR<19 600x600 commercial LED panels to German lighting distributors.\n\n"
            "Best regards,\nLily\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "leads_root"
            root.mkdir()
            api = _DashboardServer(root)
            try:
                # Both import orders must suppress ONLY bob@multi.de while keeping alice@multi.de contactable
                for order_name, rows_csv in (
                    ("active_first", "公司名称,官网,邮箱,状态\nMulti GmbH,https://multi.de,alice@multi.de,新线索\nMulti GmbH,https://multi.de,bob@multi.de,已退订"),
                    ("unsub_first", "公司名称,官网,邮箱,状态\nMulti GmbH,https://multi.de,bob@multi.de,已退订\nMulti GmbH,https://multi.de,alice@multi.de,新线索"),
                ):
                    with self.subTest(order=order_name):
                        api.call("/api/campaign/create", {"name": order_name})
                        cq = quote(order_name)
                        s, b = api.call(f"/api/lead/import?c={cq}", {"content": rows_csv})
                        self.assertEqual(s, 200, b)
                        c = Campaign(root / order_name)
                        self.assertEqual(c.suppressed(), {"bob@multi.de"})

                        _, leads_json = api.call(f"/api/leads?c={cq}")
                        ui_leads = json.loads(leads_json)
                        self.assertEqual(len(ui_leads), 1)
                        self.assertEqual(ui_leads[0]["_blocked_emails"], "bob@multi.de")
                        self.assertIn("bob@multi.de", ui_leads[0]["notes"])
                        self.assertNotEqual(ui_leads[0]["status"], "unsubscribed")

                        # Draft to bob@multi.de is blocked; draft to alice@multi.de succeeds!
                        self.assertEqual(api.call(f"/api/draft/create?c={cq}", {
                            "lead_id": "multi.de", "to": "bob@multi.de", "subject": "LED panels", "body": body,
                        })[0], 400)
                        self.assertEqual(api.call(f"/api/draft/create?c={cq}", {
                            "lead_id": "multi.de", "to": "alice@multi.de", "subject": "LED panels", "body": body,
                        })[0], 200)
                        r_send = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir)])
                        self.assertIn("1/1 drafts valid", r_send.stdout, r_send.stdout)

                # Unknown status -> row warning + paused as status='skip'
                api.call("/api/campaign/create", {"name": "unknown_st"})
                cq_u = quote("unknown_st")
                s_u, b_u = api.call(f"/api/lead/import?c={cq_u}", {
                    "content": "公司名称,官网,邮箱,状态\nMystery Co,https://mystery.de,info@mystery.de,待内部核实状态",
                })
                self.assertEqual(s_u, 200)
                res_u = json.loads(b_u)
                self.assertEqual(len(res_u["warnings"]), 1)
                self.assertEqual(res_u["warnings"][0]["row"], 2)
                cu = Campaign(root / "unknown_st")
                self.assertEqual(cu.load()[0]["status"], "skip")
                (cu.drafts / "m.md").write_text(
                    f"---\nto: info@mystery.de\nlead_id: mystery.de\nsubject: LED panels\nfollowup: 0\n---\n{body}",
                    encoding="utf-8",
                )
                r_u = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(cu.dir)])
                self.assertIn("0/1 drafts valid", r_u.stdout)

                # Backfill legacy table that already had raw '已退订' in leads.csv without suppression.txt
                api.call("/api/campaign/create", {"name": "legacy_backfill"})
                cb = Campaign(root / "legacy_backfill")
                rows = [{k: "" for k in cb.load()[0].keys()} if cb.load() else {}]
                from _common import FIELDS
                raw_row = {k: "" for k in FIELDS}
                raw_row.update({"id": "old.de", "company": "Old GmbH", "website": "https://old.de",
                                "domain": "old.de", "emails": "stop@old.de", "status": "已退订"})
                cb.save([raw_row])
                self.assertEqual(cb.suppressed(), set())
                s_bf, b_bf = api.call(f"/api/suppression/sync?c={quote('legacy_backfill')}", {})
                self.assertEqual(s_bf, 200, b_bf)
                self.assertIn("stop@old.de", cb.suppressed())
                self.assertEqual(cb.load()[0]["status"], "unsubscribed")
            finally:
                api.close()

    # ---- Priority 2: Migrated project single source of truth, backup safety & conflict handling ----
    def test_migrated_campaign_redirect_consistency_and_ambiguous_conflict_stop(self):
        body = (
            "Hi team,\n\n"
            "We manufacture ENEC & CE certified UGR<19 600x600 LED panels for German wholesale distribution.\n\n"
            "Best regards,\nLily\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tlh_home = base / "tlh_home"
            unified_root = base / "unified_leads"
            old_ws = base / "old_workspace"
            new_ws = base / "new_workspace"
            old_ws.mkdir(); new_ws.mkdir(); unified_root.mkdir()
            env = dict(os.environ, TLH_HOME=str(tlh_home), TLH_DATA_ROOT=str(unified_root))

            # Create legacy campaign directly inside old_ws/trade-leads/迁移测试 (pre-v1.2 style)
            old_camp_dir = old_ws / "trade-leads" / "迁移测试"
            run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "init", str(old_camp_dir)], cwd=old_ws, env=env)
            run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "add", str(old_camp_dir),
                     "--company", "Migrate GmbH", "--website", "migrate-led.de",
                     "--emails", "buyer@migrate-led.de"], cwd=old_ws, env=env)
            (old_camp_dir / "drafts" / "migrate.md").write_text(
                f"---\nto: buyer@migrate-led.de\nlead_id: migrate-led.de\nsubject: LED panels\nfollowup: 0\n---\n{body}",
                encoding="utf-8",
            )

            api = _DashboardServer(unified_root)
            try:
                # 1) Migrate old_ws/trade-leads into unified_root via Dashboard API (need TLH_HOME in current proc)
                old_env_home = os.environ.get("TLH_HOME")
                old_env_root = os.environ.get("TLH_DATA_ROOT")
                os.environ["TLH_HOME"] = str(tlh_home)
                os.environ["TLH_DATA_ROOT"] = str(unified_root)
                try:
                    s_mig, b_mig = api.call("/api/root/import_legacy", {"source_root": str(old_ws / "trade-leads")})
                    self.assertEqual(s_mig, 200, b_mig)
                    self.assertEqual(json.loads(b_mig)["imported"], ["迁移测试"])
                    # Old copy preserved on disk as backup with migration marker
                    self.assertTrue((old_camp_dir / "leads.csv").exists())
                    self.assertTrue((old_camp_dir / MIGRATED_MARKER).exists())

                    # Mark lead unsubscribed in Dashboard
                    cq = quote("迁移测试")
                    s_up, _ = api.call(f"/api/lead?c={cq}", {
                        "id": "migrate-led.de", "changes": {"status": "unsubscribed"},
                    })
                    self.assertEqual(s_up, 200)

                    # 2) Run send.py from old_ws with ALL THREE argument forms from the QA table -> ALL MUST be 0/1!
                    new_camp_dir = unified_root / "迁移测试"
                    for arg in (str(new_camp_dir), "迁移测试", "trade-leads/迁移测试"):
                        with self.subTest(send_arg=arg):
                            r = run_cmd([sys.executable, str(SCRIPTS / "send.py"), arg], cwd=old_ws, env=env)
                            self.assertEqual(r.returncode, 0, r.stderr)
                            self.assertIn(f"Active campaign directory: {new_camp_dir.resolve()}", r.stdout)
                            self.assertIn("0/1 drafts valid", r.stdout, f"arg={arg} read stale copy!\n{r.stdout}")

                    # 3) Add a 2nd lead from old_ws using old relative path -> Dashboard and new_ws see 2 leads!
                    r_add = run_cmd([
                        sys.executable, str(SCRIPTS / "leads.py"), "add", "trade-leads/迁移测试",
                        "--company", "Second Buyer GmbH", "--website", "second-led.de",
                    ], cwd=old_ws, env=env)
                    self.assertEqual(r_add.returncode, 0, r_add.stderr)
                    _, leads_b = api.call(f"/api/leads?c={cq}")
                    self.assertEqual(len(json.loads(leads_b)), 2)
                    # Old backup directory remains untouched with 1 lead; explicit old path stops safely
                    r_old_abs = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(old_camp_dir)], cwd=old_ws, env=env)
                    self.assertNotEqual(r_old_abs.returncode, 0)
                    self.assertIn("旧备份副本", r_old_abs.stderr + r_old_abs.stdout)

                    # 4) Same-named unmigrated target conflict: import_legacy reports skipped name & reason,
                    #    and relative send.py stops with AmbiguousCampaignError showing BOTH full paths!
                    conflict_old = old_ws / "trade-leads" / "同名冲突"
                    conflict_new = unified_root / "同名冲突"
                    run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "init", str(conflict_old)], cwd=old_ws, env=env)
                    run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "init", str(conflict_new)], cwd=new_ws, env=env)

                    s_sk, b_sk = api.call("/api/root/import_legacy", {"source_root": str(old_ws / "trade-leads")})
                    self.assertEqual(s_sk, 200)
                    skipped = json.loads(b_sk)["skipped"]
                    self.assertEqual(len(skipped), 1)
                    self.assertEqual(skipped[0]["name"], "同名冲突")
                    self.assertIn("同名项目", skipped[0]["reason"])

                    r_amb = run_cmd([sys.executable, str(SCRIPTS / "send.py"), "trade-leads/同名冲突"], cwd=old_ws, env=env)
                    self.assertNotEqual(r_amb.returncode, 0)
                    combined = r_amb.stderr + r_amb.stdout
                    self.assertIn(str(conflict_new.resolve()), combined)
                    self.assertIn(str(conflict_old.resolve()), combined)
                finally:
                    if old_env_home is None:
                        os.environ.pop("TLH_HOME", None)
                    else:
                        os.environ["TLH_HOME"] = old_env_home
                    if old_env_root is None:
                        os.environ.pop("TLH_DATA_ROOT", None)
                    else:
                        os.environ["TLH_DATA_ROOT"] = old_env_root
            finally:
                api.close()

    # ---- Priority 3: Demo non-overwrite, reset confirmation, same-name real project & preview-only ----
    def test_demo_no_overwrite_reset_confirm_real_collision_and_preview_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "leads_root"
            root.mkdir()
            api = _DashboardServer(root)
            try:
                # A) Pre-create a REAL (non-demo) project with the exact same name as DEMO_NAME
                s_real, _ = api.call("/api/campaign/create", {"name": dashboard.DEMO_NAME})
                self.assertEqual(s_real, 200)
                api.call(f"/api/lead/add?c={quote(dashboard.DEMO_NAME)}", {
                    "company": "Real Customer Ltd", "website": "real-customer.co.uk",
                })

                # Loading demo MUST NOT overwrite or mark the real project; it picks a new folder!
                s_d1, b_d1 = api.call("/api/demo/create", {})
                self.assertEqual(s_d1, 200, b_d1)
                d1 = json.loads(b_d1)
                demo_name = d1["name"]
                self.assertNotEqual(demo_name, dashboard.DEMO_NAME)
                self.assertFalse(d1["already_existed"])
                self.assertFalse((root / dashboard.DEMO_NAME / DEMO_MARKER).exists())
                self.assertEqual(len(Campaign(root / dashboard.DEMO_NAME).load()), 1)

                # B) Add a 4th lead to demo, then call /api/demo/create again -> opens WITHOUT overwriting!
                cq = quote(demo_name)
                api.call(f"/api/lead/add?c={cq}", {"company": "Fourth Demo Co", "website": "fourth.example"})
                demo_c = Campaign(root / demo_name)
                self.assertEqual(len(demo_c.load()), 4)

                s_d2, b_d2 = api.call("/api/demo/create", {})
                self.assertEqual(s_d2, 200)
                d2 = json.loads(b_d2)
                self.assertEqual(d2["name"], demo_name)
                self.assertTrue(d2["already_existed"])
                self.assertEqual(len(demo_c.load()), 4)

                # C) Reset demo requires confirmation and reports exact counts to be overwritten
                s_r0, b_r0 = api.call("/api/demo/reset", {"name": demo_name, "confirm": False})
                self.assertEqual(s_r0, 200)
                r0 = json.loads(b_r0)
                self.assertTrue(r0["needs_confirm"])
                self.assertEqual(r0["counts"]["leads"], 4)
                self.assertEqual(len(demo_c.load()), 4)

                s_r1, _ = api.call("/api/demo/reset", {"name": demo_name, "confirm": True})
                self.assertEqual(s_r1, 200)
                self.assertEqual(len(demo_c.load()), 3)

                # Real project cannot be reset via /api/demo/reset
                self.assertEqual(api.call("/api/demo/reset", {"name": dashboard.DEMO_NAME, "confirm": True})[0], 400)

                # D) All demo emails use .example and demo is preview-only (0 valid to send, --send & IMAP blocked)
                for row in demo_c.load():
                    for addr in row["emails"].split(";"):
                        if addr:
                            self.assertTrue(addr.endswith(".example"), f"Non-.example demo email: {addr}")

                r_dry = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(demo_c.dir)])
                self.assertEqual(r_dry.returncode, 0)
                self.assertIn("0/1 drafts valid", r_dry.stdout)
                self.assertIn("this run would send 0", r_dry.stdout)

                r_send = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(demo_c.dir), "--send"])
                self.assertNotEqual(r_send.returncode, 0)
                self.assertIn("示例项目", r_send.stderr + r_send.stdout)

                r_imap = run_cmd([sys.executable, str(SCRIPTS / "inbox.py"), "fetch", str(demo_c.dir)])
                self.assertNotEqual(r_imap.returncode, 0)
                self.assertIn("示例项目", r_imap.stderr + r_imap.stdout)
                self.assertEqual(api.call(f"/api/inbox/fetch?c={cq}", {})[0], 400)
            finally:
                api.close()

    # ---- Other Acceptance 1: Windows SAVED_PY without Python in PATH & PS 5.1 simulated python3/py ----
    @unittest.skipUnless(os.name == "nt", "Windows batch & PowerShell 5.1 verification")
    def test_windows_saved_py_without_path_and_ps51_simulated_shims(self):
        real_py = sys.executable
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        minimal_sys_path = f"{sys_root}\\System32;{sys_root}\\System32\\Wbem;{sys_root}\\System32\\WindowsPowerShell\\v1.0"

        def clean_env(**overrides):
            e = {k: v for k, v in os.environ.items() if k.lower() not in ("path", "tlh_python", "tlh_home")}
            e.update(overrides)
            return e

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "启动 与 安装验证"
            base.mkdir(parents=True)
            tlh_home = base / "isolated_tlh_home"
            tlh_home.mkdir()
            (tlh_home / "python_path.txt").write_text(real_py, encoding="utf-8")

            # 1) Bundled 启动客户面板.bat --help MUST return 0 via python_path.txt even when PATH has NO Python
            env_no_path_py = clean_env(Path=minimal_sys_path, TLH_HOME=str(tlh_home), TLH_NO_PAUSE="1")
            r_bundled = run_bat(ROOT / "启动客户面板.bat", "--help", env=env_no_path_py)
            self.assertEqual(r_bundled.returncode, 0, f"Bundled launcher failed:\n{r_bundled.stdout}\n{r_bundled.stderr}")
            self.assertIn("--port", r_bundled.stdout)

            # 2) Direct PowerShell 5.1 install.ps1 generating stable launcher + running it without Python in PATH
            fake_user = base / "fake_userprofile"
            fake_user.mkdir()
            tlh_home_gen = base / "generated_tlh_home"
            env_gen = clean_env(
                Path=os.environ.get("Path", ""), USERPROFILE=str(fake_user), HOME=str(fake_user),
                TLH_HOME=str(tlh_home_gen), TLH_NO_PAUSE="1",
            )
            r_ps_gen = run_cmd([
                "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(ROOT / "install.ps1"), "-Target", "agents",
            ], env=env_gen)
            self.assertEqual(r_ps_gen.returncode, 0, f"PS user install failed:\n{r_ps_gen.stdout}\n{r_ps_gen.stderr}")
            stable_bat = tlh_home_gen / "启动客户面板.bat"
            self.assertTrue(stable_bat.exists())

            env_stable_no_py = clean_env(Path=minimal_sys_path, TLH_HOME=str(tlh_home_gen), TLH_NO_PAUSE="1")
            r_stable = run_bat(stable_bat, "--help", env=env_stable_no_py)
            self.assertEqual(r_stable.returncode, 0, f"Stable launcher failed:\n{r_stable.stdout}\n{r_stable.stderr}")
            self.assertIn("--port", r_stable.stdout)

            # 3) Direct PowerShell 5.1 install.ps1 with ONLY simulated python3.cmd OR py.cmd (and empty LOCALAPPDATA)
            empty_local = base / "empty_localappdata"
            empty_local.mkdir()
            for mode in ("sim_python3", "sim_py"):
                with self.subTest(ps51_shim=mode):
                    shim_dir = base / mode
                    shim_dir.mkdir()
                    with open(shim_dir / "python.cmd", "w", encoding="utf-8", newline="\r\n") as f:
                        f.write("@echo off\nexit /b 9009\n")
                    if mode == "sim_python3":
                        with open(shim_dir / "python3.cmd", "w", encoding="utf-8", newline="\r\n") as f:
                            f.write(f'@echo off\n"{real_py}" %*\n')
                    else:
                        with open(shim_dir / "py.cmd", "w", encoding="utf-8", newline="\r\n") as f:
                            f.write(f'@echo off\nif "%~1"=="-3" shift\n"{real_py}" %1 %2 %3 %4 %5 %6 %7 %8 %9\n')

                    env_shim = clean_env(
                        Path=f"{shim_dir};{minimal_sys_path}", LOCALAPPDATA=str(empty_local),
                        TLH_HOME=str(base / f"home_{mode}"), TLH_NO_PAUSE="1",
                    )
                    r_ps = run_cmd([
                        "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", str(ROOT / "install.ps1"), "-Project", str(base / f"proj_{mode}"),
                    ], env=env_shim)
                    self.assertEqual(r_ps.returncode, 0, f"{mode} PS5.1 failed:\n{r_ps.stdout}\n{r_ps.stderr}")
                    self.assertIn("客户面板可启动 : 成功", r_ps.stdout)

    # ---- Other Acceptance 2: Score "85分" & malformed scores in filtered export ----
    def test_score_with_chinese_unit_and_malformed_score_filtered_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "leads_root"
            root.mkdir()
            api = _DashboardServer(root)
            try:
                api.call("/api/campaign/create", {"name": "score_test"})
                cq = quote("score_test")
                s, b = api.call(f"/api/lead/import?c={cq}", {
                    "content": "公司名称,官网,邮箱,分数\n高分买家,https://high85.de,a@high85.de,85分\n次高买家,https://mid76.de,b@mid76.de,76",
                })
                self.assertEqual(s, 200, b)
                res = json.loads(b)
                self.assertEqual((res["added"], res["skipped"]), (2, 0))

                # Default UI filtered export sorts by score descending (sort_k=score&sort_d=-1) -> MUST return 200
                s_exp, csv_body = api.call(f"/api/export?c={cq}&sort_k=score&sort_d=-1")
                self.assertEqual(s_exp, 200, csv_body)
                rows = list(csv.DictReader(io.StringIO(csv_body.lstrip("\ufeff"))))
                self.assertEqual([r["score"] for r in rows], ["85", "76"])

                # Even if an existing CSV contains legacy non-numeric garbage in score, export MUST NOT 500
                c = Campaign(root / "score_test")
                raw_rows = c.load()
                raw_rows[1]["score"] = "待评估ABC"
                c.save(raw_rows)
                s_exp2, csv_body2 = api.call(f"/api/export?c={cq}&sort_k=score&sort_d=-1")
                self.assertEqual(s_exp2, 200)
                rows2 = list(csv.DictReader(io.StringIO(csv_body2.lstrip("\ufeff"))))
                self.assertEqual(len(rows2), 2)
                self.assertEqual(rows2[0]["id"], "high85.de")
            finally:
                api.close()

    # ---- Other Acceptance 3: Manual reply verifies original reply_to_id & confirms referral recipient ----
    def test_manual_reply_verifies_original_message_and_referral_confirmation(self):
        body = "Hi team,\n\nThank you for your inquiry. Attached is our 2026 LED panel FOB price list.\n\nBest,\nLily\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "leads_root"
            root.mkdir()
            api = _DashboardServer(root)
            try:
                api.call("/api/campaign/create", {"name": "reply_verify"})
                cq = quote("reply_verify")
                c = Campaign(root / "reply_verify")
                api.call(f"/api/lead/add?c={cq}", {
                    "company": "Referral Buyer GmbH", "website": "refbuyer.de",
                    "emails": "reception@refbuyer.de", "status": "sent",
                })

                # 1) Empty inbox project: submitting a nonexistent reply_to_id via API returns 400
                s_fake, b_fake = api.call(f"/api/draft/create?c={cq}", {
                    "kind": "reply", "lead_id": "refbuyer.de", "to": "reception@refbuyer.de",
                    "reply_to_id": "nonexistent_reply_999", "subject": "Re: Quote", "body": body,
                })
                self.assertEqual(s_fake, 400, b_fake)

                # Hand-written reply draft with fake reply_to_id MUST ALSO fail send.py --replies (0/1)
                (c.drafts / "fake_reply.md").write_text(
                    f"---\nkind: reply\nreply_to_id: nonexistent_reply_999\n"
                    f"to: reception@refbuyer.de\nlead_id: refbuyer.de\nsubject: Re: Quote\n---\n{body}",
                    encoding="utf-8",
                )
                r_fake = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--replies"])
                self.assertIn("0/1 drafts valid", r_fake.stdout, r_fake.stdout)
                self.assertIn("not found in campaign inbox", r_fake.stdout)
                (c.drafts / "fake_reply.md").unlink()

                # 2) Ingest a referral email mentioning colleague klaus.purchasing@refbuyer.de
                eml = make_eml(
                    "Reception <reception@refbuyer.de>", "Re: LED panels",
                    "I am not in purchasing, please contact my colleague klaus.purchasing@refbuyer.de for quotes.",
                    "Sat, 19 Dec 2026 10:00:00 +0100", "<ref1@refbuyer.de>",
                )
                inbox.process_messages(c, [eml])
                rid = inbox.load_replies(c)[0]["reply_id"]

                # Unrelated address not in original sender or extracted_contacts -> 400
                self.assertEqual(api.call(f"/api/draft/create?c={cq}", {
                    "kind": "reply", "lead_id": "refbuyer.de", "to": "stranger@other.de",
                    "reply_to_id": rid, "subject": "Re: LED panels", "body": body,
                })[0], 400)

                # Referred new contact WITHOUT confirmed_referral -> 400 in API, 0/1 in send.py --replies
                self.assertEqual(api.call(f"/api/draft/create?c={cq}", {
                    "kind": "reply", "lead_id": "refbuyer.de", "to": "klaus.purchasing@refbuyer.de",
                    "reply_to_id": rid, "subject": "Re: LED panels", "body": body,
                })[0], 400)

                (c.drafts / "unconfirmed_ref.md").write_text(
                    f"---\nkind: reply\nreply_to_id: {rid}\nin_reply_to: <ref1@refbuyer.de>\n"
                    f"to: klaus.purchasing@refbuyer.de\nlead_id: refbuyer.de\nsubject: Re: LED panels\n---\n{body}",
                    encoding="utf-8",
                )
                r_unc = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--replies"])
                self.assertIn("0/1 drafts valid", r_unc.stdout)
                self.assertIn("confirm referral first", r_unc.stdout)
                (c.drafts / "unconfirmed_ref.md").unlink()

                # Referred new contact WITH confirmed_referral=True -> 200 in API and 1/1 in send.py --replies!
                s_ok, b_ok = api.call(f"/api/draft/create?c={cq}", {
                    "kind": "reply", "lead_id": "refbuyer.de", "to": "klaus.purchasing@refbuyer.de",
                    "reply_to_id": rid, "confirmed_referral": True,
                    "subject": "Re: LED panels", "body": body,
                })
                self.assertEqual(s_ok, 200, b_ok)
                r_ok = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--replies"])
                self.assertIn("1/1 drafts valid", r_ok.stdout, r_ok.stdout)
            finally:
                api.close()

    # ---- Other Acceptance 4: Unix .sh scripts executable mode & bash install instructions ----
    def test_unix_shell_scripts_executable_and_readme_documented(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("bash install.sh", readme)
        self.assertIn("bash start-dashboard.sh", readme)
        for sh in ("install.sh", "start-dashboard.sh"):
            raw = (ROOT / sh).read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"{sh} must not have UTF-8 BOM")
            self.assertNotIn(b"\r\n", raw, f"{sh} must use LF line endings")
        if shutil.which("git") and (ROOT / ".git").exists():
            r = run_cmd(["git", "ls-files", "--stage", "install.sh", "start-dashboard.sh"], cwd=ROOT)
            if r.returncode == 0 and r.stdout.strip():
                for line in r.stdout.strip().splitlines():
                    self.assertTrue(line.startswith("100755 "), f"Expected 100755 git mode, got: {line}")


if __name__ == "__main__":
    unittest.main()
