import base64
import datetime as dt
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import weekly_cleanup as c

class WeeklyCleanupTests(unittest.TestCase):
    def setUp(self):
        self.repo = {'full_name':'example-org/project','default_branch':'main','private':True,'archived':False,'disabled':False,'fork':False}
        self.b = {'name':'feature/a','protected':False,'commit':{'sha':'a'*40}}
        self.pr = {'state':'closed','merged_at':'2026-01-01T00:00:00Z',
                   'head':{'ref':'feature/a','repo':{'full_name':'example-org/project'},'sha':'a'*40},
                   'base':{'ref':'main','repo':{'full_name':'example-org/project'}}}
        self.cutoff = c.instant('2026-01-08T00:00:00Z')
        self.api = Mock()
    def row(self,i,w=1,status='completed',conclusion='success',date='2026-01-01T00:00:00Z',**kw):
        r={'id':i,'workflow_id':w,'created_at':date,'updated_at':date,'status':status,'conclusion':conclusion,'event':'push','head_sha':'a'*40,'run_attempt':1,'name':'CI'}
        r.update(kw)
        return r
    def test_branch_age_and_exact_sha(self):
        self.assertTrue(c.branch_candidate(self.repo,self.b,[self.pr],{},[],self.cutoff))
        self.pr['merged_at']='2026-01-08T00:00:01Z'
        self.assertFalse(c.branch_candidate(self.repo,self.b,[self.pr],{},[],self.cutoff))
        self.pr['merged_at']='2026-01-01T00:00:00Z'
        self.b['commit']['sha']='b'*40
        self.assertFalse(c.branch_candidate(self.repo,self.b,[self.pr],{},[],self.cutoff))
    def test_branch_protection_and_active(self):
        self.assertFalse(c.branch_candidate(self.repo,self.b,[self.pr],{'example-org/project':{'feature/a'}},[],self.cutoff))
        self.assertFalse(c.branch_candidate(self.repo,self.b,[self.pr],{},[self.row(1,status='in_progress',head_branch='feature/a')],self.cutoff))
        self.repo['fork']=True
        self.assertFalse(c.branch_candidate(self.repo,self.b,[self.pr],{},[],self.cutoff))
    def test_run_age_updated_and_latest(self):
        rs=[self.row(1),self.row(2,conclusion='failure'),self.row(3),self.row(4,status='in_progress'),
            self.row(5,w=2,conclusion='failure'),self.row(6,w=2,conclusion='failure'),
            self.row(7,w=3),self.row(8,w=3,updated_at='2026-01-08T00:00:01Z'),self.row(9,w=3)]
        self.assertEqual({x['id'] for x in c.run_candidates(rs,{2},self.cutoff)}, {1,7})
    def test_release_and_manifest(self):
        rs=[self.row(1,event='release'),self.row(2,name='Publish build'),self.row(3),self.row(4)]
        self.assertEqual([r['id'] for r in c.run_candidates(rs,{3},self.cutoff)],[])
        cfg={'schema':1,'scope':'organization','owner':'example-org','keepRunIds':[1,2]}
        self.api.get.return_value={'type':'file','encoding':'base64','content':base64.b64encode(json.dumps(cfg).encode()).decode()}
        self.assertEqual(c.read_keep_manifest(self.api,[self.repo],'example-org'),{1,2})
        self.api.get.return_value=None
        with self.assertRaises(ValueError):
            c.read_keep_manifest(self.api,[self.repo],'example-org')
    def test_artifact_protection(self):
        self.api.pages.return_value=[{'id':1,'expired':False}]
        self.assertTrue(c.has_live_artifact(self.api,'repos/example-org/project',1))
        self.api.pages.return_value=[{'id':1,'expired':True}]
        self.assertFalse(c.has_live_artifact(self.api,'repos/example-org/project',1))
    def test_stale_run_no_delete(self):
        old=self.row(1)
        self.api.get.side_effect=[self.repo,dict(old,run_attempt=2)]
        self.api.pages.side_effect=[[old,self.row(2)],[]]
        self.assertFalse(c.apply_item(self.api,('run',self.repo['full_name'],old),'example-org',{},set(),self.cutoff))
        self.api.delete_run.assert_not_called()
    def test_verified_run_delete_and_readback(self):
        old=self.row(1)
        self.api.get.side_effect=[self.repo,old,None]
        self.api.pages.side_effect=[[old,self.row(2)],[]]
        self.assertTrue(c.apply_item(self.api,('run',self.repo['full_name'],old),'example-org',{},set(),self.cutoff))
        self.api.delete_run.assert_called_once_with('repos/example-org/project',1)
    def test_stale_branch_no_git(self):
        self.api.get.side_effect=[self.repo,dict(self.b,commit={'sha':'b'*40})]
        with patch.object(c,'delete_branch_lease') as delete:
            self.assertFalse(c.apply_item(self.api,('branch',self.repo['full_name'],self.b),'example-org',{},set(),self.cutoff))
            delete.assert_not_called()
    def test_verified_branch_lease(self):
        self.api.get.side_effect=[self.repo,self.b,self.b]
        self.api.pages.side_effect=[[self.pr],[]]
        with patch.object(c,'delete_branch_lease') as delete:
            self.assertTrue(c.apply_item(self.api,('branch',self.repo['full_name'],self.b),'example-org',{},set(),self.cutoff))
            delete.assert_called_once_with(self.repo['full_name'],'feature/a','a'*40)
    def test_incomplete_plan_raises_before_write(self):
        self.api.pages.side_effect=[[self.b],[self.pr],OSError('incomplete')]
        with self.assertRaises(OSError):
            c.make_plan(self.api,[self.repo],'example-org',{},set(),self.cutoff)
        self.api.delete_run.assert_not_called()
