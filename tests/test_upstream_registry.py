import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import upstream_registry as r

OWNER='example-org'
def repo(name,i=1,**kw):
    return dict({'full_name':OWNER+'/'+name,'id':i,'private':True,'archived':False,
                 'disabled':False,'fork':False,'default_branch':'main'},**kw)
def row(name,mode='sanitized-track',target='upstream-track'):
    return {'repository':OWNER+'/'+name,'upstream':'example-source/'+name,'upstreamBranch':'main',
            'targetBranch':target,'mode':mode,'frequency':'weekly'}
def manifest(x,enabled=True):
    return {'schema':1,'enabled':enabled,'sync':x}

class Client:
    def __init__(self,repos,values):
        self.repos={x['full_name']:x for x in repos}
        self.values=values
        self.calls=[]
    def inventory(self):
        return list(self.repos.values())
    def repository(self,name):
        return self.repos[name]
    def content(self,name,path,ref,etag=None):
        self.calls.append((name,etag))
        value=self.values.get(name)
        if value is None:
            return 404,None,None,None
        blob=r.blob_sha(r.canonical(value))
        tag='"'+blob+'"'
        if etag==tag:
            return 304,None,None,None
        return 200,copy.deepcopy(value),blob,tag

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.old=row('old')
        self.paused=row('paused','source-mirror','main')
        self.legacy={'schema':1,'owner':OWNER,'repositories':[self.old],
                     'pausedRepositories':[self.paused]}
        self.base={'schema':1,'status':'bootstrap'}
        self.values={OWNER+'/old':manifest(self.old),OWNER+'/new':manifest(row('new')),
                     OWNER+'/paused':manifest(row('paused')),OWNER+'/public':manifest(row('public'))}
        self.c=Client([repo('old',1),repo('new',2),repo('paused',3),repo('public',4,private=False)],self.values)
    def discover(self,index=None):
        return r.discover(self.c,index or self.base,self.legacy,OWNER)
    def test_migration_preserves_slots_and_pause(self):
        i=self.discover()
        cfg=r.config_from_index(i)
        self.assertEqual(i['slots'],{OWNER+'/old':1,OWNER+'/new':2})
        self.assertEqual(len(cfg['repositories']),2)
        self.assertEqual(cfg['pausedRepositories'],[self.paused])
        self.assertNotIn(OWNER+'/public',i['cache'])
    def test_migration_mismatch_rejected(self):
        self.values[OWNER+'/old']=manifest(dict(self.old,frequency='monthly'))
        with self.assertRaises(ValueError):
            self.discover()
    def test_deleted_manifest_never_reactivated_from_legacy(self):
        i=self.discover()
        del self.values[OWNER+'/old']
        j=self.discover(i)
        self.assertEqual([x['repository'] for x in r.config_from_index(j)['repositories']],[OWNER+'/new'])
        self.assertEqual(j['slots'][OWNER+'/old'],1)
        self.assertIn(OWNER+'/old',j['migrated'])
    def test_disabled_and_etag(self):
        i=self.discover()
        self.values[OWNER+'/new']=manifest(row('new'),False)
        j=self.discover(i)
        self.assertEqual(len(r.config_from_index(j)['repositories']),1)
        self.assertTrue(any(etag for _,etag in self.c.calls))
        self.assertEqual(j['slots'],i['slots'])
    def test_new_privileged_contract_rejected(self):
        self.values[OWNER+'/new']=manifest(row('new','source-patch','main'))
        with self.assertRaises(ValueError):
            self.discover()
    def test_cross_repo_config_rejected(self):
        self.values[OWNER+'/new']=manifest(row('other'))
        with self.assertRaises(ValueError):
            self.discover()
    def test_archived_or_fork_ignored(self):
        self.c.repos[OWNER+'/new']['archived']=True
        self.c.repos[OWNER+'/fork']=repo('fork',5,fork=True)
        self.values[OWNER+'/fork']=manifest(row('fork'))
        cfg=r.config_from_index(self.discover())
        self.assertEqual([x['repository'] for x in cfg['repositories']],[OWNER+'/old'])
    def test_legacy_ready_does_not_read_secret(self):
        i=self.discover()
        self.assertEqual(r.legacy_config(i,OWNER,'invalid old secret'),self.legacy)
    def test_new_slot_not_reused(self):
        i=self.discover()
        del self.values[OWNER+'/new']
        self.c.repos[OWNER+'/third']=repo('third',9)
        self.values[OWNER+'/third']=manifest(row('third'))
        j=self.discover(i)
        self.assertEqual(j['slots'][OWNER+'/third'],3)
        self.assertEqual(j['slots'][OWNER+'/new'],2)
