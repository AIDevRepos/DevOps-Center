import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import downstream_ci as d


class DownstreamTests(unittest.TestCase):
    def setUp(self):
        self.row={'slot':1,'repository':'example-org/project','kind':'push','verified':True,
                  'source':'UPDATED','branch':'main','head_sha':'a'*40,
                  'workflow':'.github/workflows/ci.yml','started':'2026-01-01T00:00:00.123456+00:00'}
        self.run={'id':1,'run_attempt':1,'path':self.row['workflow'],'head_branch':'main',
                  'head_sha':'a'*40,'event':'push','created_at':'2026-01-01T00:00:00Z',
                  'status':'completed','conclusion':'success'}
        self.api=Mock()

    def test_exact_push_not_other_event_sha_workflow_branch_or_old(self):
        self.assertTrue(d.match_run(self.run,self.row))
        for k,v in [('event','pull_request'),('head_sha','b'*40),('path','.github/workflows/other.yml'),
                    ('head_branch','other'),('created_at','2025-12-31T23:59:59Z')]:
            self.assertFalse(d.match_run(dict(self.run,**{k:v}),self.row))

    def test_dispatch_title_exact_all_fields(self):
        self.row.update(kind='dispatch',workflow='.github/workflows/localize-upstream.yml',
            payload={'run':{'repository':'example-org/center','id':'123','attempt':'2'},
                     'tracking_sha':'b'*40,'owner_sha':'a'*40,'source_sha':'c'*40,'sync_workflow_sha':'d'*40})
        self.run.update(event='repository_dispatch',path=self.row['workflow'],display_title=d.title(self.row['payload']))
        self.assertTrue(d.match_run(self.run,self.row))
        self.assertFalse(d.match_run(dict(self.run,display_title=self.run['display_title'].replace('123/2','123/1')),self.row))
        self.assertFalse(d.match_run(dict(self.run,display_title='Taiwan localization from '+'b'*40),self.row))

    def test_push_green_requires_build_test_format(self):
        self.api.pages.return_value=[{'name':'build','status':'completed','conclusion':'success',
            'steps':[{'name':n,'conclusion':'success'} for n in ('Build','Test','Format check')]}]
        self.assertEqual(d.terminal_run(self.api,'repos/example-org/project',self.run,self.row),'SUCCESS')
        self.api.pages.return_value[0]['steps'].pop()
        self.assertEqual(d.terminal_run(self.api,'repos/example-org/project',self.run,self.row),'UNVERIFIED')

    def test_dispatch_green_receipt_semantics(self):
        self.row['kind']='dispatch'
        job={'name':'integrate','status':'completed','conclusion':'success','steps':[]}
        self.api.pages.return_value=[job]
        for label,state in [('already integrated','ALREADY_INTEGRATED'),('superseded','SUPERSEDED'),('published','UNVERIFIED')]:
            job['steps']=[{'name':'Downstream receipt - '+label,'conclusion':'success'}]
            self.assertEqual(d.terminal_run(self.api,'repos/example-org/project',self.run,self.row),state)
        job['steps'] += [{'name':n,'conclusion':'success'} for n in ('Test the prepared candidate','Typecheck and build the prepared candidate','Publish the tested commit or preserve a reproducible review')]
        self.assertEqual(d.terminal_run(self.api,'repos/example-org/project',self.run,self.row),'SUCCESS')

    def test_terminal_states(self):
        for conclusion,want in [('failure','FAILED'),('cancelled','CANCELLED'),('skipped','UNVERIFIED')]:
            self.assertEqual(d.terminal_run(self.api,'repo',dict(self.run,conclusion=conclusion),self.row),want)
        self.assertEqual(d.terminal_run(self.api,'repo',dict(self.run,status='queued'),self.row),'PENDING')

    def test_ambiguous_and_missing(self):
        for runs,want in [([], 'NOT_FOUND'),([self.run,self.run], 'UNVERIFIED')]:
            self.api.pages.return_value=runs
            self.assertEqual(d.observe(self.api,self.row),want)

    def test_no_change_and_dry_and_failed_handoff(self):
        self.assertEqual(d.initial(dict(self.row,kind='none',source='NO_CHANGE'),False),'NO_CHANGE')
        self.assertEqual(d.initial(dict(self.row,kind='none'),False),'NOT_APPLICABLE')
        self.assertEqual(d.initial(self.row,True),'DRY_RUN')
        self.assertEqual(d.initial(dict(self.row,kind='dispatch',accepted=False),False),'HANDOFF_FAILED')

    def test_bounded_poll_and_no_private_output(self):
        now=[0]
        def sleep(n): now[0]+=n
        with patch.object(d,'observe',side_effect=['NOT_FOUND','PENDING','SUCCESS']):
            self.assertEqual(d.monitor(self.api,[self.row],False,10,2,lambda:now[0],sleep),{1:'SUCCESS'})
        now[0]=0
        with patch.object(d,'observe',return_value='NOT_FOUND'):
            self.assertEqual(d.monitor(self.api,[self.row],False,4,2,lambda:now[0],sleep),{1:'NOT_FOUND'})
        now[0]=0
        with patch.object(d,'observe',side_effect=OSError('private')):
            self.assertEqual(d.monitor(self.api,[self.row],False,4,2,lambda:now[0],sleep),{1:'UNVERIFIED'})
