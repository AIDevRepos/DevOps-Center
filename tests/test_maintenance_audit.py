import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from maintenance_audit import branch_category, run_inventory, protected_targets

class MaintenanceAuditTests(unittest.TestCase):
    def setUp(self):
        self.repo = {'full_name':'example-org/project','default_branch':'main','archived':False,'disabled':False}
        self.branch = {'name':'feature/a','protected':False,'commit':{'sha':'a'*40}}
        self.pr = {'state':'closed','merged_at':'2026-01-01',
                   'head':{'ref':'feature/a','repo':{'full_name':'example-org/project'},'sha':'a'*40},
                   'base':{'ref':'main','repo':{'full_name':'example-org/project'}}}
    def category(self, prs=None, targets=None):
        return branch_category(self.repo, self.branch, [self.pr] if prs is None else prs, targets or {})
    def test_exact_merged_head_only(self):
        self.assertEqual(self.category(), 'ELIGIBLE')
        self.branch['commit']['sha']='b'*40
        self.assertEqual(self.category(), 'REVIEW')
    def test_protect_registry_and_reserved(self):
        self.assertEqual(self.category(targets={'example-org/project':{'feature/a'}}), 'KEEP')
        for name in ('upstream','upstream-track','ci-runner-state','main','net48'):
            self.branch['name']=name
            self.assertEqual(self.category(), 'KEEP')
    def test_open_base_and_unmerged_head(self):
        open_pr = dict(self.pr, state='open', merged_at=None,
                       head={'ref':'other','repo':{'full_name':'example-org/project'}},
                       base=self.pr['head'])
        self.assertEqual(self.category([self.pr,open_pr]), 'OPEN')
        self.assertEqual(self.category([self.pr,dict(self.pr,merged_at=None)]), 'REVIEW')
    def test_protected_and_archived(self):
        self.branch['protected']=True
        self.assertEqual(self.category(), 'KEEP')
        self.branch['protected']=False
        self.repo['archived']=True
        self.assertEqual(self.category(), 'KEEP')
    def test_registry_includes_paused_targets(self):
        cfg={'schema':1,'owner':'example-org','repositories':[{'repository':'example-org/project','upstream':'example-source/project','upstreamBranch':'main','targetBranch':'upstream-track','mode':'sanitized-track'}],
             'pausedRepositories':[{'repository':'example-org/paused','targetBranch':'hold'}]}
        self.assertEqual(protected_targets(cfg,'example-org')['example-org/paused'], {'hold'})
    def test_keep_each_workflow_latest_and_success(self):
        def row(i,w,s,c):
            return {'id':i,'workflow_id':w,'created_at':f'2026-01-{i:02d}','status':s,'conclusion':c}
        rs=[row(1,1,'completed','success'),row(2,1,'completed','failure'),
            row(3,1,'completed','failure'),row(4,2,'completed','success'),
            row(5,2,'in_progress',None),row(6,3,'completed','failure'),row(7,3,'completed','failure')]
        self.assertEqual(dict(run_inventory(rs)), {'KEEP':5,'REVIEW':1,'ACTIVE':1})
