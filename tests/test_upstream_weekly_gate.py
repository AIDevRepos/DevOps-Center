import datetime as dt
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import upstream_weekly_gate as g

def run(id=10,event="schedule",created="2026-12-27T09:00:00Z",attempt=1,title=None,status="completed"):
    return {"id":id,"workflow_id":g.WORKFLOW_ID,"event":event,"head_branch":"main",
            "created_at":created,"run_attempt":attempt,"display_title":title or g.WEEKLY_TITLES.get(event,"upstream-sync/manual"),
            "status":status}

def job(conclusion="success",status="completed"):
    return [{"id":1,"steps":[{"name":g.SOURCE_STEP,"number":4,"status":status,"conclusion":conclusion}]}]

PUSH={"ref":"refs/heads/main"}
SCHED={"schedule":g.WEEKLY_CRON}
TRIGGER={"workflow_run":{"workflow_id":g.RUNNER_CONTROL_ID,"event":"schedule","head_branch":"main","head_repository":{"full_name":g.REPO}}}

class WeeklyGateTests(unittest.TestCase):
    def gate(self,event,payload,current,previous=(),jobs=None):
        return g.decide(event,payload,current,lambda due:list(previous),lambda id:(jobs or {}).get(id,[]))
    def test_nominal_weekly(self):
        self.assertEqual(self.gate("schedule",SCHED,run()),(True,True,"weekly_due"))
    def test_manual_and_monthly_unchanged(self):
        self.assertEqual(g.decide("workflow_dispatch",{}),(True,False,"manual"))
        self.assertEqual(g.decide("schedule",{"schedule":g.MONTHLY_CRON}),(True,False,"monthly"))
    def test_before_due_no_catchup(self):
        self.assertEqual(self.gate("push",PUSH,run(event="push",created="2026-12-27T08:59:59Z"))[0],False)
    def test_grace(self):
        self.assertEqual(self.gate("push",PUSH,run(event="push",created="2026-12-27T09:09:59Z"))[0],False)
        self.assertEqual(self.gate("push",PUSH,run(event="push",created="2026-12-27T09:10:00Z"))[0],True)
    def test_valid_watchdog_trigger(self):
        self.assertEqual(self.gate("workflow_run",TRIGGER,run(event="workflow_run",created="2026-12-27T09:17:00Z"))[0:2],(True,True))
    def test_foreign_push_and_foreign_workflow(self):
        self.assertEqual(g.decide("push",{"ref":"refs/heads/other"})[0],False)
        self.assertEqual(g.decide("workflow_run",{"workflow_run":dict(TRIGGER["workflow_run"],workflow_id=9)})[0],False)
        self.assertEqual(g.decide("workflow_run",{"workflow_run":dict(TRIGGER["workflow_run"],event="push")})[0],False)
        self.assertEqual(g.decide("workflow_run",{"workflow_run":dict(TRIGGER["workflow_run"],head_repository={"full_name":"foreign/test"})})[0],False)
    def test_after_window(self):
        self.assertEqual(self.gate("push",PUSH,run(event="push",created="2026-12-29T09:00:00Z"))[0],False)
    def test_manual_success_not_automatic(self):
        self.assertEqual(self.gate("push",PUSH,run(event="push",created="2026-12-27T09:15:00Z"),[run(id=2,event="workflow_dispatch")],{2:job()})[0],True)
    def test_source_success_blocks_even_if_downstream_failed(self):
        earlier=run(id=2)
        earlier["conclusion"]="failure"
        self.assertEqual(self.gate("push",PUSH,run(event="push",created="2026-12-27T09:15:00Z"),[earlier],{2:job()}),(False,False,"weekly_source_already_succeeded"))
    def test_repair_success_blocks_late_scheduled(self):
        previous=run(id=3,event="push",created="2026-12-27T09:15:00Z")
        self.assertEqual(self.gate("schedule",SCHED,run(created="2026-12-27T09:17:00Z"),[previous],{3:job()})[0],False)
    def test_failed_source_allows_one_retry(self):
        current=run(event="push",created="2026-12-27T09:15:00Z")
        self.assertTrue(self.gate("push",PUSH,current,[run(id=2)],{2:job("failure")})[0])
        self.assertEqual(self.gate("push",PUSH,current,[run(id=2),run(id=3,event="workflow_run",created="2026-12-27T09:12:00Z")],{2:job("failure"),3:job("failure")})[2],"weekly_source_attempt_limit")
    def test_skipped_gate_does_not_consume_attempt(self):
        current=run(event="push",created="2026-12-27T09:15:00Z")
        self.assertTrue(self.gate("push",PUSH,current,[run(id=2),run(id=3)],{2:job("skipped"),3:job("skipped")})[0])
    def test_current_first_attempt_excluded(self):
        current=run()
        self.assertTrue(self.gate("schedule",SCHED,current,[current],{10:job()})[0])
    def test_current_rerun_prior_success_excluded_from_applying(self):
        current=run(attempt=2)
        self.assertFalse(self.gate("schedule",SCHED,current,[current],{10:job()})[0])
    def test_active_source_waits(self):
        current=run(event="push",created="2026-12-27T09:15:00Z")
        self.assertEqual(self.gate("push",PUSH,current,[run(id=2,status="in_progress")],{2:job(None,"in_progress")})[2],"weekly_source_running")
    def test_later_pending_not_block_current(self):
        current=run()
        self.assertTrue(self.gate("schedule",SCHED,current,[run(id=20,status="queued")],{20:job()})[0])
    def test_monthly_not_weekly(self):
        current=run(event="push",created="2026-12-27T09:15:00Z")
        self.assertTrue(self.gate("push",PUSH,current,[run(id=2,title="upstream-sync/monthly-scheduled")],{2:job()})[0])
    def test_legacy_schedule_receipt(self):
        current=run(event="push",created="2026-12-27T09:15:00Z")
        self.assertFalse(self.gate("push",PUSH,current,[run(id=2,title=g.LEGACY_TITLE)],{2:job()})[0])
    def test_unknown_cron_and_wrong_workflow_fail_closed(self):
        with self.assertRaises(ValueError):g.decide("schedule",{"schedule":"bad"})
        bad=run();bad["workflow_id"]=1
        with self.assertRaises(ValueError):self.gate("schedule",SCHED,bad)
    def test_api_missing_fails_closed(self):
        def fail(_):raise ValueError("API unavailable")
        with self.assertRaises(ValueError):g.decide("schedule",SCHED,run(),fail,lambda _:[])
    def test_latest_due_on_sunday_utc(self):
        self.assertEqual(g.latest_due(g.parse("2026-12-27T08:59:00Z")),g.parse("2026-12-20T09:00:00Z"))
        self.assertEqual(g.latest_due(g.parse("2026-12-27T09:00:00Z")),g.parse("2026-12-27T09:00:00Z"))

if __name__=="__main__":unittest.main()
