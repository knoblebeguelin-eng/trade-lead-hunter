"""End-to-end v2.0 tests for the In-Dashboard One-Click AI Workbench & dual-mode AI engine."""
from __future__ import annotations

import datetime as _dt
import json
import os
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
import ai_workbench as wb  # noqa: E402
import enrich as enrich_mod  # noqa: E402
import inbox as inbox_mod  # noqa: E402
import verify_emails as verify_mod  # noqa: E402
from _common import Campaign  # noqa: E402
from test_acceptance_v12 import make_eml, run_cmd  # noqa: E402
from test_regression_v13 import _DashboardServer  # noqa: E402


class _MockOpenAIHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(length).decode("utf-8"))
        auth = self.headers.get("Authorization") or ""
        if auth != "Bearer sk-test-secret-123456789":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error":"bad key"}')
            return
        user_msg = req["messages"][-1]["content"]
        reply = '{"ok": true, "greeting": "Mock DeepSeek Ready"}'
        if "五维 100 分制" in user_msg:
            reply = json.dumps({"results": [
                {"id": "bavaria-licht.de", "score": 91, "grade": "A", "category": "importer / wholesaler",
                 "score_reason": "德国巴伐利亚商用照明进口批发商，主营 600x600 办公面板灯",
                 "hook": "Saw your Munich commercial LED panel catalog for office contractors",
                 "recommend_skip": False},
                {"id": "rhein-oem.de", "score": 20, "grade": "D", "category": "manufacturer",
                 "score_reason": "自有灯具制造工厂（同行竞争对手，自动排除）",
                 "hook": "", "recommend_skip": True},
            ]}, ensure_ascii=False)
        elif "外贸 B2B 开发信撰稿人" in user_msg:
            reply = json.dumps({"drafts": [
                {"id": "bavaria-licht.de",
                 "subject": "UGR<19 600x600 LED panels for Bavaria Licht wholesale catalog",
                 "body": (
                     "Hi Bavaria Licht purchasing team,\n\n"
                     "I noticed your Munich wholesale catalog supplies commercial office ceiling luminaires to regional electrical contractors.\n\n"
                     "We manufacture ENEC and CE certified UGR<19 flicker-free LED panels at a 300-piece MOQ with 25-day delivery.\n\n"
                     "Would our 2026 distributor specification sheet and FOB price list be helpful for your upcoming review?\n\n"
                     "Best regards,\nExport Sales Team"
                 )},
            ]}, ensure_ascii=False)
        elif "阅读海外买家的回信原文" in user_msg:
            reply = json.dumps({
                "intent": "interested",
                "summary": "德国买家询价 500 片 UGR<19 面板灯 FOB 价格、ENEC 证书与交期",
                "should_reply": True,
                "reply_subject": "Re: UGR<19 600x600 LED panels quote & ENEC certificate",
                "reply_body": (
                    "Hi Markus,\n\n"
                    "Thank you for your inquiry on 500 pcs of our UGR<19 600x600 LED panels.\n\n"
                    "Our FOB Shenzhen price for 500 pcs is USD 14.80/pc with ENEC and CE certificates ready, and production takes 22 days.\n\n"
                    "Could you confirm whether you prefer 4000K or 5000K color temperature?\n\n"
                    "Best regards,\nExport Sales Team"
                ),
            }, ensure_ascii=False)
        elif "今日跟进重点建议" in user_msg:
            reply = json.dumps({"advice": [
                "1. 优先确认并发送 Bavaria Licht 500 片面板灯高意向询盘回复。",
                "2. 为发出满 5 天未回的 Nord Elektro 生成首轮简短跟进信。",
            ]}, ensure_ascii=False)
        elif "localized search engine queries" in user_msg:
            reply = json.dumps({"queries": ["LED Panel Großhandel Deutschland", "Beleuchtung Importeur München"]})

        body = json.dumps({"choices": [{"message": {"content": reply}}]}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class WorkbenchV20Test(unittest.TestCase):
    def _wait_task(self, api: _DashboardServer, camp: str, task_id: str, timeout: float = 15.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            s, b = api.call(f"/api/workbench/task?c={quote(camp)}&id={quote(task_id)}")
            self.assertEqual(s, 200, b)
            t = json.loads(b)
            if t["status"] != "running":
                return t
            time.sleep(0.08)
        self.fail(f"Workbench task {task_id} did not finish within {timeout}s")

    def test_ai_settings_secret_masking_and_full_five_step_workbench_pipeline(self):
        mock_ai_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockOpenAIHandler)
        mock_ai_url = f"http://127.0.0.1:{mock_ai_srv.server_address[1]}/v1"
        threading.Thread(target=mock_ai_srv.serve_forever, daemon=True).start()

        fake_sites = {
            "https://bavaria-licht.de": (
                "<html><head><title>Bavaria Licht Großhandel GmbH</title>"
                '<meta name="description" content="B2B LED Beleuchtung Großhandel & Importeur in München"></head>'
                '<body><h1>Bavaria Licht Großhandel</h1><p>Commercial office LED panels wholesale distributor.</p>'
                '<a href="mailto:purchasing@bavaria-licht.de">purchasing@bavaria-licht.de</a>'
                '<p>Tel: +49 89 1234567</p></body></html>'
            ),
            "https://rhein-oem.de": (
                "<html><head><title>Rhein Leuchtenwerk Fabrik</title></head>"
                "<body><p>ISO9001 luminaire factory & OEM production facility in Cologne.</p>"
                '<a href="mailto:info@rhein-oem.de">info@rhein-oem.de</a></body></html>'
            ),
        }

        orig_fetch = enrich_mod.fetch
        orig_mx = verify_mod.check_domain_dns
        orig_web_hook = wb.WEB_SEARCH_HOOK
        old_home = os.environ.get("TLH_HOME")

        def _fake_fetch(url: str, timeout: float = 10.0):
            for prefix, html_doc in fake_sites.items():
                if url.startswith(prefix):
                    return url, html_doc
            raise OSError(f"NXDOMAIN unreachable: {url}")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            os.environ["TLH_HOME"] = str(base / "tlh_home")
            leads_root = common.set_data_root(base / "leads_root")
            enrich_mod.fetch = _fake_fetch
            verify_mod.check_domain_dns = lambda dom, timeout=5.0: {
                "dns_status": "valid", "reason": "has_mx", "mx": [f"mx.{dom}"],
            }
            wb.WEB_SEARCH_HOOK = lambda q, limit: [
                {"company": "Bavaria Licht Großhandel GmbH", "website": "https://bavaria-licht.de",
                 "source": "web_search", "source_url": "https://bavaria-licht.de"},
                {"company": "Rhein Leuchtenwerk", "website": "https://rhein-oem.de",
                 "source": "web_search", "source_url": "https://rhein-oem.de"},
                {"company": "Alibaba Noise Directory", "website": "https://www.alibaba.com/showroom/led.html",
                 "source": "web_search", "source_url": "https://www.alibaba.com"},
            ]
            api = _DashboardServer(leads_root)
            try:
                # 0) Configure AI Settings -> verify secret key is masked on GET & preserved on masked re-save!
                s_set, b_set = api.call("/api/ai/settings", {
                    "mode": "api", "api_provider": "deepseek",
                    "api_base_url": mock_ai_url, "api_model": "deepseek-chat",
                    "api_key": "sk-test-secret-123456789",
                })
                self.assertEqual(s_set, 200, b_set)
                info = json.loads(b_set)
                self.assertNotIn("sk-test-secret-123456789", b_set)
                self.assertTrue(info["settings"]["has_api_key"])
                masked = info["settings"]["api_key_masked"]
                self.assertIn("****", masked)

                # Re-saving with masked key must NOT overwrite the stored real key
                api.call("/api/ai/settings", {"mode": "api", "api_key": masked})
                s_ping, b_ping = api.call("/api/ai/test", {})
                self.assertEqual(s_ping, 200, b_ping)
                self.assertTrue(json.loads(b_ping)["ok"])

                # 1) One-click Quick Start ("输入产品名称和目标国家 -> 开始寻找客户")
                s_qs, b_qs = api.call("/api/workbench/quick_start", {
                    "product": "商用 UGR<19 LED 面板灯", "country": "德国", "max_leads": 10,
                })
                self.assertEqual(s_qs, 200, b_qs)
                qs = json.loads(b_qs)
                camp_name = qs["campaign"]
                t1 = self._wait_task(api, camp_name, qs["task"]["task_id"])
                self.assertEqual(t1["status"], "done", t1)
                self.assertEqual(t1["result"]["saved_leads"], 2)  # Alibaba noise filtered out!
                self.assertEqual(t1["result"]["with_email"], 2)
                self.assertEqual(t1["result"]["mx_valid"], 2)

                c = Campaign(leads_root / camp_name)
                self.assertIn("商用 UGR<19 LED 面板灯", c.profile.read_text(encoding="utf-8"))

                # 2) Button 2: "AI 分析客户" (score_leads)
                s_sc, b_sc = api.call(f"/api/workbench/start?c={quote(camp_name)}", {"action": "score_leads"})
                self.assertEqual(s_sc, 200, b_sc)
                t2 = self._wait_task(api, camp_name, json.loads(b_sc)["task"]["task_id"])
                self.assertEqual(t2["status"], "done", t2)
                self.assertEqual((t2["result"]["scored"], t2["result"]["grade_a"], t2["result"]["skipped_competitors"]), (2, 1, 1))
                rows_by_id = {r["id"]: r for r in c.load()}
                self.assertEqual(rows_by_id["bavaria-licht.de"]["grade"], "A")
                self.assertEqual(rows_by_id["rhein-oem.de"]["status"], "skip")

                # 3) Button 3: "生成开发信" (generate_drafts) -> drafts ONLY A-grade buyer, passes send.py dry run!
                s_dr, b_dr = api.call(f"/api/workbench/start?c={quote(camp_name)}", {"action": "generate_drafts"})
                self.assertEqual(s_dr, 200, b_dr)
                t3 = self._wait_task(api, camp_name, json.loads(b_dr)["task"]["task_id"])
                self.assertEqual(t3["status"], "done", t3)
                self.assertEqual(t3["result"]["created"], 1)
                r_dry = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--show", "0"])
                self.assertIn("1/1 drafts valid", r_dry.stdout, r_dry.stdout)

                # 4) Button 4: "分析客户回复" (analyze_replies) -> summarizes buyer inquiry & drafts kind:reply!
                eml = make_eml(
                    "Markus Weber <purchasing@bavaria-licht.de>",
                    "Re: UGR<19 600x600 LED panels",
                    "Hello, please quote 500 pcs 600x600 panels FOB and share your ENEC certificate.",
                    "Sat, 19 Dec 2026 14:00:00 +0100",
                    "<inq-bavaria-1@bavaria-licht.de>",
                )
                inbox_mod.process_messages(c, [eml])
                # Force ai_reviewed='no' to verify AI deep refinement & auto reply draft generation
                reps = inbox_mod.load_replies(c)
                reps[0]["ai_reviewed"] = "no"
                inbox_mod.save_replies(c, reps)

                s_ar, b_ar = api.call(f"/api/workbench/start?c={quote(camp_name)}", {"action": "analyze_replies"})
                self.assertEqual(s_ar, 200, b_ar)
                t4 = self._wait_task(api, camp_name, json.loads(b_ar)["task"]["task_id"])
                self.assertEqual(t4["status"], "done", t4)
                self.assertEqual(t4["result"]["analyzed"], 1)
                self.assertEqual(t4["result"]["reply_drafts_created"], 1)

                r_rep_dry = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(c.dir), "--replies", "--show", "0"])
                self.assertIn("1/1 drafts valid", r_rep_dry.stdout, r_rep_dry.stdout)

                # 5) Button 5: "生成今日跟进计划" (daily_plan) -> detects urgent reply + 5-day due follow-up!
                api.call(f"/api/lead/add?c={quote(camp_name)}", {
                    "company": "Nord Elektro GmbH", "website": "nord-elektro.de",
                    "emails": "ek@nord-elektro.de", "grade": "B", "score": "74", "status": "sent",
                })
                five_days_ago = (_dt.date.today() - _dt.timedelta(days=5)).isoformat()
                send_mod_path = SCRIPTS / "send.py"
                import send as send_mod_local
                send_mod_local.append_log(c, {
                    "sent_at": f"{five_days_ago} 10:00:00", "date": five_days_ago,
                    "lead_id": "nord-elektro.de", "to": "ek@nord-elektro.de",
                    "subject": "LED panels", "followup": "0",
                    "message_id": "<s1@exporter.example>", "draft": "nord.md",
                })

                s_dp, b_dp = api.call(f"/api/workbench/start?c={quote(camp_name)}", {"action": "daily_plan"})
                self.assertEqual(s_dp, 200, b_dp)
                t5 = self._wait_task(api, camp_name, json.loads(b_dp)["task"]["task_id"])
                self.assertEqual(t5["status"], "done", t5)
                plan = t5["result"]
                self.assertEqual(len(plan["urgent_replies"]), 1)
                self.assertEqual(plan["urgent_replies"][0]["lead_id"], "bavaria-licht.de")
                self.assertEqual(len(plan["due_followups"]), 1)
                self.assertEqual(plan["due_followups"][0]["id"], "nord-elektro.de")
                self.assertEqual(plan["due_followups"][0]["next_followup"], 1)
                self.assertTrue((c.dir / "daily_plan.json").exists())
                self.assertTrue((c.dir / "daily_plan.md").exists())

                # 6) Safety checks: demo project refuses find_leads, migrated backup refuses workbench start (409)
                _, b_demo = api.call("/api/demo/create", {})
                demo_name = json.loads(b_demo)["name"]
                s_df, b_df = api.call(f"/api/workbench/start?c={quote(demo_name)}", {
                    "action": "find_leads", "params": {"product": "LED", "country": "Germany"},
                })
                self.assertEqual(s_df, 200)
                td = self._wait_task(api, demo_name, json.loads(b_df)["task"]["task_id"])
                self.assertEqual(td["status"], "error")
                self.assertIn("示例项目", td["error"])

                # Migrated backup -> 409 on /api/workbench/start
                old_backup = Campaign(base / "old_root" / "旧备份项目")
                old_backup.ensure()
                api.call("/api/root/import_legacy", {"source_root": str(old_backup.dir.parent)})
                api.call("/api/root/switch", {"path": str(old_backup.dir.parent)})
                s_409, _ = api.call(f"/api/workbench/start?c={quote('旧备份项目')}", {"action": "daily_plan"})
                self.assertEqual(s_409, 409)
            finally:
                api.close()
                mock_ai_srv.shutdown()
                mock_ai_srv.server_close()
                enrich_mod.fetch = orig_fetch
                verify_mod.check_domain_dns = orig_mx
                wb.WEB_SEARCH_HOOK = orig_web_hook
                if old_home is None:
                    os.environ.pop("TLH_HOME", None)
                else:
                    os.environ["TLH_HOME"] = old_home

    def test_json_extractor_and_bot_challenge_detection(self):
        # Fenced markdown JSON extraction
        parsed = wb.extract_json_payload("Here is my analysis:\n```json\n{\"ok\": true, \"score\": 88}\n```\nDone.")
        self.assertEqual(parsed, {"ok": True, "score": 88})
        # Bot challenge pattern never bypassed
        self.assertIsNotNone(wb.BOT_CHALLENGE_PATTERNS.search('<div class="cf-turnstile">Verify you are human</div>'))


if __name__ == "__main__":
    unittest.main()
