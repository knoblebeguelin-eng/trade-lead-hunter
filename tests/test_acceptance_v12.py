"""End-to-end acceptance tests covering every item in the v1.1.0 -> v1.2.0 review checklist."""
from __future__ import annotations

import csv
import email.message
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
from _common import Campaign  # noqa: E402


def make_eml(from_hdr: str, subject: str, body: str, date_hdr: str, msgid: str) -> bytes:
    m = email.message.EmailMessage()
    m["From"] = from_hdr
    m["To"] = "sales@exporter.example"
    m["Subject"] = subject
    m["Date"] = date_hdr
    m["Message-ID"] = msgid
    m.set_content(body)
    return m.as_bytes()


def run_bat(bat: Path, *args: str, env: dict | None = None, timeout: int = 45) -> subprocess.CompletedProcess:
    # Windows cmd.exe /s /c requires outer quotes when both the .bat path and arguments contain spaces
    quoted = " ".join(f'"{a}"' if (" " in a and not a.startswith('"')) else a for a in (str(bat), *args))
    return run_cmd(f'cmd.exe /d /s /c "{quoted}"', env=env, timeout=timeout)


def run_cmd(cmd: list[str] | str, cwd: Path | None = None, env: dict | None = None, timeout: int = 45) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd, cwd=str(cwd) if cwd else None, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        raise AssertionError(f"Command timed out after {timeout}s: {cmd}\nstdout={e.stdout}\nstderr={e.stderr}")


class AcceptanceV12Test(unittest.TestCase):
    # ---- Issue 1: Unsubscribe priority & chronological protection ----
    def test_unsubscribe_priority_all_sync_orders(self):
        eml_inquiry_dec16 = make_eml(
            "Buyer <buyer@ priority-test.de>".replace(" ", ""),
            "Re: LED panels",
            "Hello, please send your price list and MOQ for 600x600 panels.",
            "Wed, 16 Dec 2026 10:00:00 +0100",
            "<dec16@priority-test.de>",
        )
        eml_unsub_dec18 = make_eml(
            "Buyer <buyer@priority-test.de>",
            "Re: LED panels",
            "Please unsubscribe us and remove my email from your list.",
            "Fri, 18 Dec 2026 15:00:00 +0100",
            "<dec18@priority-test.de>",
        )
        eml_later_ordinary_dec19 = make_eml(
            "Buyer <buyer@priority-test.de>",
            "Re: Quick note",
            "Thanks for your previous note, what voltage are these?",
            "Sat, 19 Dec 2026 09:00:00 +0100",
            "<dec19@priority-test.de>",
        )

        for mode in ("asc", "desc", "split", "ordinary_after_unsub"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                c = Campaign(Path(tmp) / "camp")
                run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "init", str(c.dir)])
                run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "add", str(c.dir),
                         "--company", "Priority GmbH", "--website", "priority-test.de",
                         "--emails", "buyer@priority-test.de", "--status", "sent"])

                if mode == "asc":
                    inbox.process_messages(c, [eml_inquiry_dec16, eml_unsub_dec18])
                elif mode == "desc":
                    inbox.process_messages(c, [eml_unsub_dec18, eml_inquiry_dec16])
                elif mode == "split":
                    inbox.process_messages(c, [eml_unsub_dec18])
                    inbox.process_messages(c, [eml_inquiry_dec16])
                else:
                    inbox.process_messages(c, [eml_unsub_dec18])
                    inbox.process_messages(c, [eml_later_ordinary_dec19])

                lead = c.load()[0]
                self.assertEqual(lead["status"], "unsubscribed", f"{mode}: lead status was {lead['status']}")
                self.assertEqual(lead["reply_intent"], "unsubscribe", f"{mode}: intent was {lead['reply_intent']}")
                self.assertIn("2026-12-18", lead["reply_summary"])
                self.assertIn("buyer@priority-test.de", c.suppressed())
                self.assertEqual(len(inbox.load_replies(c)), 2)

    def test_manual_unsubscribe_with_status_blocks_unbound_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = Campaign(Path(tmp) / "camp")
            run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "init", str(c.dir)])
            run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "add", str(c.dir),
                     "--company", "Manual Unsub Co", "--website", "munsub.de",
                     "--emails", "contact@munsub.de", "--status", "sent"])
            eml = make_eml("Contact <contact@munsub.de>", "Re: Hi", "Not for us right now.",
                           "Fri, 18 Dec 2026 12:00:00 +0100", "<m-unsub@munsub.de>")
            inbox.process_messages(c, [eml])
            rid = inbox.load_replies(c)[0]["reply_id"]

            # Simultaneously choose intent='unsubscribe' AND status='unsubscribed'
            inbox.set_reply_intent(c, rid, "unsubscribe", status="unsubscribed")
            self.assertIn("contact@munsub.de", c.suppressed())

            # Unbound draft (no lead_id) to the same address MUST still be blocked by send.py
            body = "Hi team,\n\n" + "We supply certified commercial LED panels to European wholesalers. " * 2 + "\n\nBest,\n"
            (c.drafts / "unbound.md").write_text(
                f"---\nto: contact@munsub.de\nsubject: Second try\nfollowup: 1\n---\n{body}", encoding="utf-8"
            )
            r = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir)])
            self.assertIn("suppressed: contact@munsub.de", r.stdout)
            self.assertIn("0/1 drafts valid", r.stdout)

    # ---- Issue 2: Separate manual inquiry replies from batch cold outreach ----
    def test_manual_inquiry_reply_isolated_and_respects_unsubscribe(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = Campaign(Path(tmp) / "camp")
            run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "init", str(c.dir)])
            run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "add", str(c.dir),
                     "--company", "Hot Buyer GmbH", "--website", "hotbuyer.de",
                     "--emails", "purchasing@hotbuyer.de", "--status", "sent"])
            eml = make_eml("Purchasing <purchasing@hotbuyer.de>", "Re: Panels",
                           "Please send your price list and MOQ for 620x620 panels.",
                           "Sat, 19 Dec 2026 10:00:00 +0100", "<inq1@hotbuyer.de>")
            inbox.process_messages(c, [eml])
            rid = inbox.load_replies(c)[0]["reply_id"]
            self.assertEqual(c.load()[0]["status"], "replied")

            # 1) Cold follow-up to a 'replied' lead MUST be rejected
            (c.drafts / "cold_followup.md").write_text(
                "---\nto: purchasing@hotbuyer.de\nlead_id: hotbuyer.de\nsubject: Follow up\nfollowup: 1\n---\n"
                + "Checking in on our LED panels catalog for your warehouse stock plan this quarter.\n" * 2,
                encoding="utf-8",
            )
            r_cold = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir)])
            self.assertIn("lead status is 'replied'", r_cold.stdout)
            self.assertIn("0/1 drafts valid", r_cold.stdout)
            (c.drafts / "cold_followup.md").unlink()

            # 2) Manual inquiry reply (kind: reply) passes --replies validation AND is excluded from batch cold send.py
            (c.drafts / "reply_hotbuyer.md").write_text(
                f"---\nkind: reply\nreply_to_id: {rid}\nin_reply_to: <inq1@hotbuyer.de>\n"
                f"to: purchasing@hotbuyer.de\nlead_id: hotbuyer.de\nsubject: Re: Panels\n---\n"
                f"Hi team,\n\nThanks for your inquiry. Here is our FOB price list for 300 pcs MOQ.\n\nBest regards,\nLily\n",
                encoding="utf-8",
            )
            r_batch = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir)])
            self.assertIn("excluded from batch cold queue", r_batch.stdout)
            self.assertIn("0/0 drafts valid", r_batch.stdout)

            r_reply = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--replies"])
            self.assertIn("[OK   ] reply_hotbuyer.md", r_reply.stdout)
            self.assertIn("1/1 drafts valid", r_reply.stdout)

            # 3) Once unsubscribed, EVEN kind: reply cannot bypass suppression / unsubscribed status
            inbox.set_reply_intent(c, rid, "unsubscribe")
            r_blocked = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--replies"])
            self.assertIn("suppressed: purchasing@hotbuyer.de", r_blocked.stdout)
            self.assertIn("0/1 drafts valid", r_blocked.stdout)

    # ---- Issue 3: Unified data directory across AI workspace, dashboard & upgrades ----
    def test_unified_data_root_across_workspaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tlh_home = base / "tlh_home"
            ws_a = base / "workspace_A"
            unzip_b = base / "unzip_v12_B"
            ws_a.mkdir(); unzip_b.mkdir()
            env = dict(os.environ, TLH_HOME=str(tlh_home), TLH_DATA_ROOT=str(base / "shared_leads"))

            # AI creates project & adds 2 leads from Workspace A using default skill relative path
            r1 = run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "init", "trade-leads/德国灯具"], cwd=ws_a, env=env)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "add", "trade-leads/德国灯具",
                     "--company", "Alpha GmbH", "--website", "alpha.de"], cwd=ws_a, env=env)
            run_cmd([sys.executable, str(SCRIPTS / "leads.py"), "add", "德国灯具",
                     "--company", "Beta GmbH", "--website", "beta.de"], cwd=ws_a, env=env)

            # Dashboard resolves default root from Unzipped Folder B
            r_check = run_cmd([
                sys.executable, "-c",
                f"import sys; sys.path.insert(0, r'{SCRIPTS}'); import _common, dashboard; "
                f"root=_common.get_data_root(); cs=dashboard.campaigns(root); "
                f"rows=_common.Campaign(root/'德国灯具').load(); print(len(cs), cs[0], len(rows))",
            ], cwd=unzip_b, env=env)
            self.assertEqual(r_check.returncode, 0, r_check.stderr)
            self.assertEqual(r_check.stdout.strip(), "1 德国灯具 2")

    # ---- Issue 4: Three import formats, failure diagnostics & exact filtered export ----
    def test_import_three_formats_failure_feedback_and_filtered_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "leads_root"
            root.mkdir()
            dashboard.Handler.root = root
            srv = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
            base_url = f"http://127.0.0.1:{srv.server_address[1]}"
            threading.Thread(target=srv.serve_forever, daemon=True).start()

            def api_call(path, body=None):
                h = {"X-TLH": "1"}
                data = None
                if body is not None:
                    data = json.dumps(body).encode("utf-8")
                    h["Content-Type"] = "application/json"
                try:
                    with urllib.request.urlopen(urllib.request.Request(base_url + path, data=data, headers=h)) as r:
                        return r.status, r.read().decode("utf-8")
                except urllib.error.HTTPError as e:
                    with e:
                        return e.code, e.read().decode("utf-8")

            try:
                samples = {
                    "cn_csv": "公司名称,官网,国家,邮箱\n阿尔法照明,https://alpha-led.de,Germany,info@alpha-led.de\n贝塔批发,https://beta-led.pl,Poland,biuro@beta-led.pl",
                    "en_tsv": "company\twebsite\tcountry\temails\nAlpha LED\thttps://alpha-led.de\tGermany\tinfo@alpha-led.de\nBeta LED\thttps://beta-led.pl\tPoland\tbiuro@beta-led.pl",
                    "en_csv": "company,website,country,emails\nAlpha LED,https://alpha-led.de,Germany,info@alpha-led.de\nBeta LED,https://beta-led.pl,Poland,biuro@beta-led.pl",
                }
                for camp_name, content in samples.items():
                    self.assertEqual(api_call("/api/campaign/create", {"name": camp_name})[0], 200)
                    cq = quote(camp_name)
                    s, b = api_call(f"/api/lead/import?c={cq}", {"content": content})
                    self.assertEqual(s, 200, f"{camp_name}: {b}")
                    res = json.loads(b)
                    self.assertEqual((res["added"], res["skipped"], res["total"]), (2, 0, 2), f"{camp_name}: {res}")
                    # Re-importing must not add duplicate rows
                    s2, b2 = api_call(f"/api/lead/import?c={cq}", {"content": content})
                    res2 = json.loads(b2)
                    self.assertEqual((res2["added"], res2["total"]), (0, 2))

                # Unrecognizable headers must return 400 with explanation (never silently succeed with 0 rows)
                cq = quote("cn_csv")
                s_bad, b_bad = api_call(f"/api/lead/import?c={cq}", {"content": "编号,备注信息\n1,测试A\n2,测试B"})
                self.assertEqual(s_bad, 400)
                self.assertIn("未能识别", json.loads(b_bad)["error"])

                # Filtered export by country=Germany must return exactly 1 row matching the UI filter
                s_exp, csv_out = api_call(f"/api/export?c={cq}&country=Germany")
                self.assertEqual(s_exp, 200)
                exported = list(csv.DictReader(io.StringIO(csv_out.lstrip("\ufeff"))))
                self.assertEqual(len(exported), 1)
                self.assertEqual(exported[0]["country"], "Germany")

                # Onboarding demo create & safe delete
                s_demo, b_demo = api_call("/api/demo/create", {})
                self.assertEqual(s_demo, 200)
                demo_name = json.loads(b_demo)["name"]
                self.assertEqual(api_call("/api/demo/delete", {"name": "cn_csv"})[0], 400)  # real project protected!
                self.assertEqual(api_call("/api/demo/delete", {"name": demo_name})[0], 200)
            finally:
                srv.shutdown()
                srv.server_close()

    # ---- Issue 5: Installer component readiness, missing Python, stubs & Chinese paths ----
    @unittest.skipUnless(os.name == "nt", "Windows installer & batch launcher checks")
    def test_windows_installer_missing_python_and_stubs_and_chinese_path(self):
        real_py = sys.executable
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        # Exclude C:\Windows itself so C:\Windows\py.exe doesn't rescue Python from the Windows Registry
        minimal_sys_path = f"{sys_root}\\System32;{sys_root}\\System32\\Wbem;{sys_root}\\System32\\WindowsPowerShell\\v1.0"

        def clean_env(**overrides):
            e = {k: v for k, v in os.environ.items() if k.lower() not in ("path", "tlh_python", "tlh_home")}
            e.update(overrides)
            return e

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "外贸 猎客 安装测试"
            repo_copy = base / "安装包 副本"
            shutil.copytree(ROOT / "skills", repo_copy / "skills")
            for fn in ("install.ps1", "一键安装.bat", "启动客户面板.bat", "requirements-maps.txt"):
                shutil.copy2(ROOT / fn, repo_copy / fn)

            # A) Missing Python -> must exit non-zero (2), must NOT report panel ready or "全部完成"
            empty_local = base / "empty_localappdata"
            empty_local.mkdir(parents=True)
            tlh_home_no_py = base / "home_no_py"
            env_no_py = clean_env(
                Path=minimal_sys_path, LOCALAPPDATA=str(empty_local),
                TLH_HOME=str(tlh_home_no_py), TLH_NO_PAUSE="1",
            )
            r_no_py = run_bat(repo_copy / "一键安装.bat", "-Project", str(base / "项目 无Python"), env=env_no_py)
            self.assertEqual(r_no_py.returncode, 2, f"Expected exit 2 without Python:\n{r_no_py.stdout}\n{r_no_py.stderr}")
            self.assertIn("技能文件已复制 : 成功", r_no_py.stdout)
            self.assertIn("客户面板可启动 : 需修复", r_no_py.stdout)
            self.assertNotIn("核心功能已就绪", r_no_py.stdout)

            r_launch_no_py = run_bat(repo_copy / "启动客户面板.bat", "--help", env=env_no_py)
            self.assertEqual(r_launch_no_py.returncode, 2)

            # B) Broken WindowsApps-like `python.cmd` stub (exit 9009) + working `python3.cmd` OR working `py.cmd`
            for mode in ("only_python3", "only_py"):
                with self.subTest(stub_mode=mode):
                    bin_dir = base / f"bin_{mode}"
                    bin_dir.mkdir(parents=True)
                    (bin_dir / "python.cmd").write_text("@echo off\r\nexit /b 9009\r\n", encoding="utf-8")
                    if mode == "only_python3":
                        (bin_dir / "python3.cmd").write_text(f'@echo off\r\n"{real_py}" %*\r\n', encoding="utf-8")
                    else:
                        (bin_dir / "py.cmd").write_text(
                            f'@echo off\r\nif "%~1"=="-3" shift\r\n"{real_py}" %1 %2 %3 %4 %5 %6 %7 %8 %9\r\n',
                            encoding="utf-8",
                        )
                    env_stub = clean_env(
                        Path=f"{bin_dir};{minimal_sys_path}",
                        LOCALAPPDATA=str(empty_local), TLH_HOME=str(base / f"home_{mode}"), TLH_NO_PAUSE="1",
                    )
                    proj_dir = base / f"中文 项目 {mode}"
                    ri = run_bat(repo_copy / "一键安装.bat", "-Project", str(proj_dir), env=env_stub)
                    self.assertEqual(ri.returncode, 0, f"{mode} install failed:\n{ri.stdout}\n{ri.stderr}")
                    self.assertIn("客户面板可启动 : 成功", ri.stdout)

                    rl = run_bat(repo_copy / "启动客户面板.bat", "--help", env=env_stub)
                    self.assertEqual(rl.returncode, 0, f"{mode} launcher failed:\n{rl.stdout}\n{rl.stderr}")
                    self.assertIn("--port", rl.stdout)

            # C) Maps component install failure must NOT break base CRM readiness
            bad_maps_copy = base / "地图失败 测试"
            shutil.copytree(repo_copy, bad_maps_copy)
            (bad_maps_copy / "requirements-maps.txt").write_text("nonexistent-pkg-tlh-999999==99.99\n", encoding="utf-8")
            env_maps = clean_env(Path=os.environ.get("Path", ""), TLH_HOME=str(base / "home_badmaps"),
                                 PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
            rm = run_bat(bad_maps_copy / "一键安装.bat", "-Project", str(base / "项目 地图失败"), "-WithMaps", env=env_maps)
            self.assertEqual(rm.returncode, 0, f"Maps failure broke base install:\n{rm.stdout}\n{rm.stderr}")
            self.assertIn("技能文件已复制 : 成功", rm.stdout)
            self.assertIn("客户面板可启动 : 成功", rm.stdout)
            self.assertIn("地图组件可用   : 需修复", rm.stdout)


if __name__ == "__main__":
    unittest.main()
