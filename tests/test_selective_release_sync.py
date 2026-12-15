import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import upstream_sync as sync
import selective_release_sync as sel


class SelectiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.urls={}
        self.source=self.repo('example-source/product')
        self.dep=self.repo('example-source/runtime')
        self.target=self.repo('example-org/project')
        self.write(self.dep,'lib/io.cs',b'v1\n')
        self.write(self.dep,'lib/tests/test.cs',b'test\n')
        self.write(self.dep,'unselected.txt',b'ignore\n')
        self.pin=self.commit(self.dep)
        self.write(self.source,'src/main.cs',b'v1\n')
        self.write(self.source,'src/test.cs',b'test\n')
        self.write(self.source,'.github/workflows/unsafe.yml',b'never execute\n')
        self.write(self.source,'unselected.txt',b'ignore\n')
        self.xml(self.pin)
        self.first=self.commit(self.source)
        self.git(self.source,'tag','v1.0.1')
        self.write(self.target,'product.cs',b'private product\n')
        self.product=self.commit(self.target)
        self.row={'repository':'example-org/project','upstream':'example-source/product',
                  'targetBranch':'upstream-track','mode':sel.MODE,'frequency':'weekly',
                  'releasePolicy':{'refType':'stable-tags','tagPrefix':'v','series':'1.0',
                                   'baselineTag':'v1.0.1','baselineSha':self.first},
                  'selection':{'paths':['src/','eng/Version.Details.xml'],
                      'dependencies':[{'id':'runtime','repository':'example-source/runtime',
                          'paths':['lib/'],'pin':{'manifestPath':'eng/Version.Details.xml',
                              'dependencyNames':['IO','Core'],'sourceMapping':'product'}}]}}
        self.n=0

    def tearDown(self):
        self.tmp.cleanup()

    def git(self,cwd,*args):
        return sync.output(cwd,*args)

    def repo(self,name):
        path=self.root/name.split('/')[1]
        path.mkdir()
        self.git(path,'init','-q','-b','main')
        self.git(path,'config','user.name','fixture')
        self.git(path,'config','user.email','test@example.invalid')
        self.git(path,'config','uploadpack.allowFilter','true')
        self.git(path,'config','uploadpack.allowAnySHA1InWant','true')
        self.urls[name]=path.as_uri()
        return path

    def write(self,repo,path,data):
        p=repo/path
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(data)

    def commit(self,repo):
        self.git(repo,'add','-A')
        self.git(repo,'commit','-qm','fixture')
        return self.git(repo,'rev-parse','HEAD')

    def xml(self,sha):
        text='<Dependencies><Source Uri="https://github.com/example-source/runtime" Mapping="product" Sha="'+sha+'"/>'
        for name in ('IO','Core'):
            text+='<Dependency Name="'+name+'"><Uri>https://github.com/example-source/runtime</Uri><Sha>'+sha+'</Sha></Dependency>'
        self.write(self.source,'eng/Version.Details.xml',(text+'</Dependencies>').encode())

    def invoke(self,dry=False):
        self.n+=1
        w=self.root/('work'+str(self.n))
        w.mkdir()
        sync.validate({'schema':1,'owner':'example-org','repositories':[self.row]},'example-org')
        result=sel.sync_selective(w,self.row,dry,sync.run,sync.output,sync.remote_branch_sha,
                                  lambda n:self.urls[n],release_reader=lambda n:{'v1.0.1','v1.0.2'})
        self.assertEqual(self.git(self.target,'rev-parse','main'),self.product)
        return result

    def target_sha(self):
        return sync.remote_branch_sha(self.root,self.target.as_uri(),'refs/heads/upstream-track')

    def state(self):
        return json.loads(self.git(self.target,'show','upstream-track:'+sel.STATE))

    def test_dry_run_no_ref_then_bootstrap_and_no_change(self):
        self.assertIn('dry-run',self.invoke(True)[0])
        self.assertIsNone(self.target_sha())
        self.assertIn('initialized',self.invoke()[0])
        first=self.target_sha()
        self.assertEqual(self.invoke()[0],'no change')
        self.assertEqual(self.target_sha(),first)
        files=self.git(self.target,'ls-tree','-r','--name-only','upstream-track').splitlines()
        self.assertEqual(set(files),{sel.STATE,'sources/primary/src/main.cs',
            'sources/primary/src/test.cs','sources/primary/eng/Version.Details.xml',
            'sources/runtime/lib/io.cs','sources/runtime/lib/tests/test.cs'})
        self.assertEqual(self.state()['sources'][1]['commit'],self.pin)
        for f in self.state()['files']:
            self.assertEqual(self.git(self.target,'rev-parse','upstream-track:'+f['targetPath']),f['blobSha'])

    def test_patch_series_and_exact_linked_pin(self):
        self.invoke()
        old=self.target_sha()
        self.write(self.dep,'lib/io.cs',b'v2\n')
        newpin=self.commit(self.dep)
        self.write(self.dep,'lib/io.cs',b'independent newest\n')
        self.commit(self.dep)
        self.write(self.source,'src/main.cs',b'v2\n')
        self.xml(newpin)
        newer=self.commit(self.source)
        self.git(self.source,'tag','-a','v1.0.2','-m','annotated')
        self.git(self.source,'tag','v1.0.99-preview.1')
        self.git(self.source,'tag','v2.0.0')
        self.assertIn('updated',self.invoke()[0])
        self.assertEqual(self.state()['releaseSha'],newer)
        self.assertEqual(self.state()['releaseTag'],'v1.0.2')
        self.assertEqual(self.state()['sources'][1]['commit'],newpin)
        self.assertEqual(self.git(self.target,'show','upstream-track:sources/runtime/lib/io.cs'),'v2')
        self.assertEqual(self.git(self.target,'rev-parse','upstream-track^'),old)

    def test_tag_rewrite_fails_without_write(self):
        self.invoke()
        old=self.target_sha()
        self.write(self.source,'src/main.cs',b'retag\n')
        self.commit(self.source)
        self.git(self.source,'tag','-f','v1.0.1')
        with self.assertRaisesRegex(sel.SelectiveError,'SELECTIVE_BASELINE_CHANGED'):
            self.invoke()
        self.assertEqual(self.target_sha(),old)

    def test_missing_scope_fails_without_write(self):
        self.row['selection']['paths'].append('missing/')
        with self.assertRaisesRegex(sel.SelectiveError,'SELECTIVE_SCOPE_MISSING'):
            self.invoke()
        self.assertIsNone(self.target_sha())

    def test_inconsistent_dependency_pins_fail(self):
        self.invoke()
        old=self.target_sha()
        text=(self.source/'eng/Version.Details.xml').read_text()
        text=text.replace('<Sha>'+self.pin+'</Sha>','<Sha>'+'f'*40+'</Sha>',1)
        self.write(self.source,'eng/Version.Details.xml',text.encode())
        self.commit(self.source)
        self.git(self.source,'tag','v1.0.2')
        with self.assertRaisesRegex(sel.SelectiveError,'SELECTIVE_PIN_INVALID'):
            self.invoke()
        self.assertEqual(self.target_sha(),old)

    def test_existing_foreign_target_ref_rejected(self):
        self.git(self.target,'branch','upstream-track','main')
        with self.assertRaisesRegex(sel.SelectiveError,'SELECTIVE_BASELINE_REVIEW'):
            self.invoke()
        self.assertEqual(self.target_sha(),self.product)

    def test_symlink_rejected(self):
        (self.source/'src/link').symlink_to('../unselected.txt')
        self.commit(self.source)
        self.git(self.source,'tag','v1.0.2')
        with self.assertRaisesRegex(sel.SelectiveError,'SELECTIVE_TREE_INVALID'):
            self.invoke()
        self.assertIsNone(self.target_sha())

    def test_config_rejects_workflow_and_traversal_and_wrong_target(self):
        for path in ('.github/workflows/', '../secret', 'src/../secret'):
            self.row['selection']['paths'].append(path)
            with self.assertRaises(sel.SelectiveError):
                sel.validate_selective(self.row)
            self.row['selection']['paths'].pop()
        self.row['targetBranch']='main'
        with self.assertRaises(sync.SyncError):
            self.invoke()

    def test_tag_rewrite_during_preparation_fails_without_write(self):
        original=sel.fetch_selected
        def moved(*args,**kwargs):
            value=original(*args,**kwargs)
            if args[1]=='primary':
                self.write(self.source,'src/main.cs',b'changed after resolve\n')
                self.commit(self.source)
                self.git(self.source,'tag','-f','v1.0.1')
            return value
        with patch.object(sel,'fetch_selected',side_effect=moved):
            with self.assertRaisesRegex(sel.SelectiveError,'SELECTIVE_TAG_CHANGED'):
                self.invoke()
        self.assertIsNone(self.target_sha())

    def test_direct_mode_rejects_nontracking_target(self):
        self.row['targetBranch']='main'
        with self.assertRaisesRegex(sel.SelectiveError,'SELECTIVE_CONFIG'):
            sel.validate_selective(self.row)

    def test_github_release_filter_and_numeric_sort(self):
        p=self.row['releasePolicy']
        tags={'v1.0.1':self.first,'v1.0.2':'b'*40,'v1.0.10':'c'*40}
        self.assertEqual(sel.choose_tag(tags,p,released={'v1.0.1','v1.0.2'})[0],'v1.0.2')
        self.assertEqual(sel.choose_tag(tags,p)[0],'v1.0.10')
        with self.assertRaises(sel.SelectiveError):
            sel.choose_tag(tags,p,released={'v1.0.2'})

    def test_scope_extension_and_protection(self):
        self.invoke()
        old=self.target_sha()
        self.row['selection']['paths'].append('unselected.txt')
        self.assertIn('updated',self.invoke()[0])
        self.assertEqual(self.git(self.target,'rev-parse','upstream-track^'),old)
        from maintenance_audit import protected_targets
        self.assertIn('upstream-track',protected_targets(
            {'schema':1,'owner':'example-org','repositories':[self.row]},'example-org')['example-org/project'])
