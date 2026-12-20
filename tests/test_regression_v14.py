"""v1.4.0 regression suite covering all 12 QA reproducers plus every UX/safety checkbox in the v1.3.0 review."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "trade-lead-hunter" / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SCRIPTS))

import _common as common  # noqa: E402
import inbox  # noqa: E402
from _common import Campaign  # noqa: E402
from test_acceptance_v12 import make_eml, run_cmd  # noqa: E402
from test_regression_v13 import _DashboardServer  # noqa: E402

BODY = (
    "Thank you for your time. We supply ENEC & CE certified commercial LED panels for wholesalers. "
    "Could you share your 2026 project requirements so we can send matching specifications?"
)


class RegressionV14Test(unittest.TestCase):
    def _preview(self, camp: Campaign, to_addr: str, lead_id: str = "") -> str:
        camp.ensure()
        (camp.drafts / "probe.md").write_text(
            f"---\nto: {to_addr}\nlead_id: {lead_id}\nsubject: Product catalog\nfollowup: 0\n---\n{BODY}\n",
            encoding="utf-8",
        )
        r = run_cmd([sys.executable, str(SCRIPTS / "send.py"), str(camp.dir), "--show", "0"])
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    # ---- Section 1: Shared email/domain parser, unparseable row error & abnormal suppression repair ----
    def test_chinese_separators_display_names_bare_domains_and_repair_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "leads"
            root.mkdir()
            api = _DashboardServer(root)
            try:
                api.call("/api/campaign/create", {"name": "fmt"})
                cq = quote("fmt")
                c = Campaign(root / "fmt")

                # 1) Full-width semicolon + quoted display name with comma + angle brackets
                s_imp, b_imp = api.call(f"/api/lead/import?c={cq}", {
                    "content": (
                        "公司名称,官网,邮箱,状态\n"
                        '全角测试,https://sep.de,"one@sep.de；""Weber, Two"" <two@sep.de>",已退订\n'
                        "姓名尖括号,https://disp.de,Alice <alice@disp.de>,已退订\n"
                        "坏邮箱退订,https://badmail.de,这不是邮箱@@,已退订\n"
                        "逗号错位公司, Inc.,https://shift.de,shift@shift.de,已退订\n"
                    ),
                })
                self.assertEqual(s_imp, 200, b_imp)
                imp = json.loads(b_imp)
                # Row 4 (invalid email) & Row 5 (unquoted comma shifting '已退订' out of columns) MUST both fail with row numbers!
                self.assertEqual(imp["skipped"], 2)
                self.assertEqual([f["row"] for f in imp["failed_rows"]], [4, 5])

                for blocked_addr in ("one@sep.de", "two@sep.de", "alice@disp.de"):
                    out = self._preview(c, blocked_addr, lead_id="")
                    self.assertIn("0/1 drafts valid", out, f"{blocked_addr} was not blocked:\n{out}")

                # 2) Bare domain in /api/suppress -> uniformly saved as @domain and blocks unbound drafts;
                #    invalid garbage -> HTTP 400
                self.assertEqual(api.call(f"/api/suppress?c={cq}", {"item": "not a domain"})[0], 400)
                s_dom, b_dom = api.call(f"/api/suppress?c={cq}", {"item": "bare-dom.de"})
                self.assertEqual(s_dom, 200, b_dom)
                dom_res = json.loads(b_dom)
                self.assertEqual(dom_res["added"], ["@bare-dom.de"])
                self.assertIn("@bare-dom.de", c.suppression.read_text(encoding="utf-8").splitlines())
                self.assertIn("0/1 drafts valid", self._preview(c, "anyone@bare-dom.de", lead_id=""))

                # 3) Legacy abnormal lines in suppression.txt -> repair preview + archive original comments
                c.suppression.write_text(
                    "# Header\n"
                    "leg1@old.de；leg2@old.de\n"
                    "Bob <bob@old.de>\n"
                    "old-domain.de\n",
                    encoding="utf-8",
                )
                s_pre, b_pre = api.call(f"/api/suppression/repair_preview?c={cq}")
                self.assertEqual(s_pre, 200)
                pre = json.loads(b_pre)
                self.assertEqual(len(pre["abnormal"]), 3)
                self.assertFalse(pre["repaired"])

                s_rep, b_rep = api.call(f"/api/suppression/repair?c={cq}", {"apply": True})
                self.assertEqual(s_rep, 200, b_rep)
                rep = json.loads(b_rep)
                self.assertTrue(rep["repaired"])
                self.assertEqual(rep["archived_originals"], 3)
                repaired_txt = c.suppression.read_text(encoding="utf-8")
                self.assertIn("# [原记录留存", repaired_txt)
                self.assertIn("leg1@old.de；leg2@old.de", repaired_txt)
                for expected in ("leg1@old.de", "leg2@old.de", "bob@old.de", "@old-domain.de"):
                    self.assertIn(expected, c.suppressed())
            finally:
                api.close()

    # ---- Section 2: Re-import unknown status & conflicting stop/reply statuses vs ordinary re-import ----
    def test_reimport_unknown_and_conflicting_statuses_pause_while_ordinary_preserves_followup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "leads"
            root.mkdir()
            api = _DashboardServer(root)
            try:
                api.call("/api/campaign/create", {"name": "merge_st"})
                cq = quote("merge_st")
                c = Campaign(root / "merge_st")

                # A) Existing 'new' lead + re-import unknown status '暂停联系待核实' -> paused (0/1) & accurate warning
                api.call(f"/api/lead/add?c={cq}", {
                    "company": "Unknown Merge Co", "website": "unk.de", "emails": "a@unk.de",
                })
                s_u, b_u = api.call(f"/api/lead/import?c={cq}", {
                    "content": "公司名称,官网,邮箱,状态\nUnknown Merge Co,unk.de,a@unk.de,暂停联系待核实\n",
                })
                self.assertEqual(s_u, 200)
                u_res = json.loads(b_u)
                self.assertIn("skip", u_res["warnings"][0]["reason"])
                self.assertIn("0/1 drafts valid", self._preview(c, "a@unk.de", lead_id="unk.de"))

                # B) Existing 'scored' lead with user follow-up notes:
                #    - Ordinary 'new' re-import preserves 'scored' and notes without pausing!
                #    - Conflicting '已回复' or '不合适' preserves notes/stage AND pauses cold outreach until reviewed!
                api.call(f"/api/lead/add?c={cq}", {
                    "company": "Followup Co", "website": "fup.de", "emails": "b@fup.de",
                    "status": "scored", "score": "88", "grade": "A", "notes": "已电话确认下周看样",
                })
                api.call(f"/api/lead/import?c={cq}", {
                    "content": "公司名称,官网,邮箱,状态\nFollowup Co,fup.de,b@fup.de,新线索\n",
                })
                row_after_ordinary = next(r for r in c.load() if r["id"] == "fup.de")
                self.assertEqual(row_after_ordinary["status"], "scored")
                self.assertEqual(row_after_ordinary["notes"], "已电话确认下周看样")
                self.assertIn("1/1 drafts valid", self._preview(c, "b@fup.de", lead_id="fup.de"))

                # Now import conflicting '已回复' onto 'scored' lead -> pauses cold outreach (0/1) & preserves notes!
                s_cf, b_cf = api.call(f"/api/lead/import?c={cq}", {
                    "content": "公司名称,官网,邮箱,状态\nFollowup Co,fup.de,b@fup.de,已回复\n",
                })
                self.assertEqual(s_cf, 200)
                cf_res = json.loads(b_cf)
                self.assertTrue(any("暂停开发信" in w["reason"] for w in cf_res["warnings"]))
                row_held = next(r for r in c.load() if r["id"] == "fup.de")
                self.assertIn("已电话确认下周看样", row_held["notes"])
                self.assertIn("0/1 drafts valid", self._preview(c, "b@fup.de", lead_id="fup.de"))

                # Human confirms status back to 'scored' in Dashboard -> clears hold, 1/1 valid again!
                api.call(f"/api/lead?c={cq}", {"id": "fup.de", "changes": {"status": "scored"}})
                self.assertIn("1/1 drafts valid", self._preview(c, "b@fup.de", lead_id="fup.de"))
            finally:
                api.close()

    # ---- Section 3: Post-migration backup protection (per-project read-only) & diff/merge recovery ----
    def test_migrated_backup_per_project_readonly_and_unsubscribe_diff_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old_home = os.environ.get("TLH_HOME")
            old_root = os.environ.get("TLH_DATA_ROOT")
            os.environ["TLH_HOME"] = str(base / "tlh_cfg")
            active_root = common.set_data_root(base / "active_leads")
            os.environ["TLH_DATA_ROOT"] = str(active_root)
            try:
                legacy_root = base / "legacy_leads"
                mig_camp = Campaign(legacy_root / "已迁移项目")
                mig_camp.ensure()
                r1 = []
                common.upsert(r1, {"company": "Mig Co", "website": "mig.de", "emails": "m@mig.de"}, campaign=mig_camp)
                mig_camp.save(r1)

                api = _DashboardServer(active_root)
                try:
                    # Migrate 已迁移项目 to active_root
                    s_imp, b_imp = api.call("/api/root/import_legacy", {"source_root": str(legacy_root)})
                    self.assertEqual(s_imp, 200, b_imp)
                    self.assertEqual(json.loads(b_imp)["imported"], ["已迁移项目"])

                    # Add a second UNMIGRATED project in legacy_root afterwards
                    unmig_camp = Campaign(legacy_root / "未迁移新项目")
                    unmig_camp.ensure()
                    r2 = []
                    common.upsert(r2, {"company": "Unmig Co", "website": "unmig.de", "emails": "u@unmig.de"}, campaign=unmig_camp)
                    unmig_camp.save(r2)

                    # 1) Switching directly to migrated single project path redirects automatically to formal project!
                    s_sw1, b_sw1 = api.call("/api/root/switch", {"path": str(mig_camp.dir)})
                    self.assertEqual(s_sw1, 200)
                    sw1 = json.loads(b_sw1)
                    self.assertEqual(Path(sw1["root"]).resolve(), active_root.resolve())
                    self.assertTrue(sw1["redirected_from_backup"])

                    # 2) Switching to parent legacy_root checks per-project:
                    #    - 已迁移项目 is read-only (ALL write endpoints return 409!)
                    #    - 未迁移新项目 in the same directory remains editable (200)!
                    api.call("/api/root/switch", {"path": str(legacy_root)})
                    cq_mig = quote("已迁移项目")
                    cq_unmig = quote("未迁移新项目")
                    self.assertEqual(api.call(f"/api/lead?c={cq_mig}", {"id": "mig.de", "changes": {"status": "unsubscribed"}})[0], 409)
                    self.assertEqual(api.call(f"/api/lead/batch?c={cq_mig}", {"ids": ["mig.de"], "action": "delete"})[0], 409)
                    self.assertEqual(api.call(f"/api/lead/import?c={cq_mig}", {"content": "公司,官网\nX,x.de"})[0], 409)
                    self.assertEqual(api.call(f"/api/suppress?c={cq_mig}", {"item": "m@mig.de"})[0], 409)
                    self.assertEqual(api.call(f"/api/draft/create?c={cq_mig}", {"to": "m@mig.de", "subject": "Hi", "body": BODY})[0], 409)
                    # Unmigrated sibling project IS editable!
                    self.assertEqual(api.call(f"/api/lead?c={cq_unmig}", {"id": "unmig.de", "changes": {"status": "scored"}})[0], 200)

                    # 3) Simulate a backup that already had an accidental pre-v1.4 unsubscribe edit on disk ->
                    #    compare_backup shows the diff, merge_backup syncs restriction to formal project & keeps backup!
                    import csv as _csv
                    mig_camp.suppression.write_text("# legacy\nm@mig.de\n", encoding="utf-8")
                    b_rows = mig_camp.load()
                    b_rows[0]["status"] = "unsubscribed"
                    with open(mig_camp.leads_csv, "w", newline="", encoding="utf-8-sig") as _bf:
                        _w = _csv.DictWriter(_bf, fieldnames=common.FIELDS, extrasaction="ignore")
                        _w.writeheader()
                        _w.writerows(b_rows)

                    formal_camp = Campaign(active_root / "已迁移项目")
                    s_cmp, b_cmp = api.call(f"/api/root/compare_backup?backup={quote(str(mig_camp.dir))}")
                    self.assertEqual(s_cmp, 200, b_cmp)
                    cmp_data = json.loads(b_cmp)
                    self.assertIn("m@mig.de", cmp_data["backup_only_suppressions"])
                    self.assertEqual(len(cmp_data["backup_only_restricted_leads"]), 1)

                    s_mrg, b_mrg = api.call("/api/root/merge_backup", {
                        "backup_dir": str(mig_camp.dir), "target_dir": str(formal_camp.dir),
                        "sync_suppressions": True,
                    })
                    self.assertEqual(s_mrg, 200, b_mrg)
                    self.assertTrue(mig_camp.leads_csv.exists())  # backup preserved!
                    self.assertIn("m@mig.de", formal_camp.suppressed())
                    self.assertEqual(formal_camp.load()[0]["status"], "unsubscribed")
                    self.assertIn("0/1 drafts valid", self._preview(formal_camp, "m@mig.de", lead_id="mig.de"))
                finally:
                    api.close()
            finally:
                if old_home is None:
                    os.environ.pop("TLH_HOME", None)
                else:
                    os.environ["TLH_HOME"] = old_home
                if old_root is None:
                    os.environ.pop("TLH_DATA_ROOT", None)
                else:
                    os.environ["TLH_DATA_ROOT"] = old_root

    # ---- Section 4: Bounce edit/batch/order symmetry & personal vs ambiguous multi-contact opt-out ----
    def test_bounce_consistency_and_personal_vs_ambiguous_multicontact_optout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "leads"
            root.mkdir()
            api = _DashboardServer(root)
            try:
                # 1) Single & batch bounce edits block unbound drafts
                for mode in ("single", "batch"):
                    api.call("/api/campaign/create", {"name": f"b_{mode}"})
                    cq = quote(f"b_{mode}")
                    c = Campaign(root / f"b_{mode}")
                    api.call(f"/api/lead/add?c={cq}", {"company": "Bounce Co", "website": "bnc.de", "emails": "dead@bnc.de"})
                    if mode == "single":
                        api.call(f"/api/lead?c={cq}", {"id": "bnc.de", "changes": {"status": "bounced"}})
                    else:
                        api.call(f"/api/lead/batch?c={cq}", {"ids": ["bnc.de"], "action": "update", "changes": {"status": "bounced"}})
                    self.assertIn("dead@bnc.de", c.suppressed())
                    self.assertIn("0/1 drafts valid", self._preview(c, "dead@bnc.de", lead_id=""))

                # 2) Ambiguous opt-out ("unsubscribe us") on a multi-contact company:
                #    ONLY sender A is added to permanent suppression.txt (colleague B is NOT permanently blacklisted),
                #    while the company is paused pending human confirmation!
                api.call("/api/campaign/create", {"name": "ambig_unsub"})
                cq_a = quote("ambig_unsub")
                ca = Campaign(root / "ambig_unsub")
                api.call(f"/api/lead/add?c={cq_a}", {
                    "company": "Shared Team GmbH", "website": "team.de", "emails": "one@team.de;two@team.de",
                })
                eml_ambig = make_eml(
                    "One <one@team.de>", "Re: Catalog", "Please unsubscribe us from future mailings.",
                    "Sat, 19 Dec 2026 11:00:00 +0100", "<ambig-1@team.de>",
                )
                inbox.process_messages(ca, [eml_ambig])
                api.call(f"/api/suppression/sync?c={cq_a}", {})
                self.assertIn("one@team.de", ca.suppressed())
                self.assertNotIn("two@team.de", ca.suppressed())
                # Outreach to colleague B is paused until user confirms scope
                self.assertIn("0/1 drafts valid", self._preview(ca, "two@team.de", lead_id="team.de"))
            finally:
                api.close()


if __name__ == "__main__":
    unittest.main()
