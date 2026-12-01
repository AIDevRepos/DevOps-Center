#!/usr/bin/env python3
"""Local Git regressions for shared upstream paths; no network."""
import copy
import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import upstream_sync as sync


class SanitizedTrackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='sync-regression-')
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {
            'GIT_AUTHOR_NAME': 'Sync test', 'GIT_AUTHOR_EMAIL': 'sync@example.invalid',
            'GIT_COMMITTER_NAME': 'Sync test', 'GIT_COMMITTER_EMAIL': 'sync@example.invalid',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
            'FILTER_BRANCH_SQUELCH_WARNING': '1',
        })
        self.env.start()
        self.source = self.root / 'source'
        self.private = self.root / 'private.git'
        self.git(self.root, 'init', '-q', '-b', 'main', str(self.source))
        self.git(self.root, 'init', '-q', '--bare', str(self.private))
        self.write('src/app.txt', b'original\r\nsource\n')
        self.write('assets/data.bin', bytes(range(256)))
        self.write('.github/workflows/upstream.yml', b'name: upstream\n')
        self.commit('initial official source')
        self.write('src/app.txt', b'current\r\nsource\n')
        self.commit('application update')
        # Give the private repo independently owned product branches.
        self.git(self.source, 'push', '-q', str(self.private),
                 'HEAD:refs/heads/main', 'HEAD:refs/heads/develop')
        self.product_sha = self.git(self.private, 'rev-parse', 'main')
        self.row = {'repository': 'example-org/example-project',
                    'upstream': 'example-source/project',
                    'upstreamBranch': 'main', 'targetBranch': 'upstream',
                    'mode': 'sanitized-track'}
        self.urls = {self.row['repository']: str(self.private),
                     self.row['upstream']: str(self.source)}
        self.url_patch = patch.object(sync, 'repository_url', self.urls.__getitem__)
        self.url_patch.start()
        self.sequence = 0

    def tearDown(self):
        self.url_patch.stop()
        self.env.stop()
        self.temp.cleanup()

    def git(self, cwd, *args):
        result = subprocess.run(['git', *args], cwd=str(cwd), check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return result.stdout.decode('utf-8').strip()

    def write(self, relative, data):
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def commit(self, message):
        self.git(self.source, 'add', '-A')
        self.git(self.source, 'commit', '-q', '-m', message)

    def invoke(self, dry_run=False):
        self.sequence += 1
        workspace = self.root / ('attempt-' + str(self.sequence))
        workspace.mkdir()
        result = sync.sync_track(workspace, self.row, dry_run)
        self.assertEqual(self.git(self.private, 'rev-parse', 'main'), self.product_sha)
        self.assertEqual(self.git(self.private, 'rev-parse', 'develop'), self.product_sha)
        return result

    def tracking_sha(self):
        return sync.remote_branch_sha(self.root, str(self.private), 'refs/heads/upstream')

    def assert_clean_source(self):
        sha = self.tracking_sha()
        self.assertTrue(sha)
        self.assertEqual(self.git(self.private, 'ls-tree', '-r', '--name-only', sha,
                                  '--', '.github/workflows'), '')
        self.assertEqual(self.git(self.private, 'log', '--format=%H', sha,
                                  '--', '.github/workflows'), '')
        self.git(self.source, 'fetch', '-q', str(self.private), 'refs/heads/upstream')
        self.assertEqual(self.git(self.source, 'diff', '--exit-code', 'main', 'FETCH_HEAD',
                                  '--', '.', ':(exclude).github/workflows'), '')


    def test_handoff_on_update_and_no_change_not_dry_run(self):
        self.row['afterSyncEvent'] = 'example-source-ready'
        requests = []
        class Response:
            status = 204
            def __enter__(self): return self
            def __exit__(self, *args): return False
        def opened(request, timeout):
            requests.append(json.loads(request.data))
            self.assertEqual(request.full_url,
                             'https://api.github.com/repos/example-org/example-project/dispatches')
            self.assertEqual(timeout, 30)
            return Response()
        original_output = sync.output
        def with_controller_sha(cwd, *args):
            if Path(cwd) == Path(sync.__file__).resolve().parents[1] and args == ('rev-parse', 'HEAD'):
                return 'a' * 40
            return original_output(cwd, *args)
        with patch.dict(os.environ, {'GH_SYNC_TOKEN': 'fixture',
                                     'GITHUB_REPOSITORY': 'example-org/controller',
                                     'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '1'}), \
             patch.object(sync, 'output', side_effect=with_controller_sha), \
             patch.object(sync.urllib.request, 'urlopen', side_effect=opened):
            self.invoke(dry_run=True)
            self.assertEqual(requests, [])
            self.invoke()
            self.invoke()
        self.assertEqual(len(requests), 2)
        p = requests[0]['client_payload']
        self.assertEqual(p['tracking_sha'], self.tracking_sha())
        self.assertEqual(p['source_sha'], self.git(self.source, 'rev-parse', 'main'))
        self.assertEqual(p['owner_sha'], self.product_sha)
        self.assertEqual(p['sync_workflow_sha'], 'a' * 40)
        self.assertEqual(p['run']['id'], '123')
        self.assertEqual(requests[0], requests[1])

    def test_handoff_failure_retains_verified_tracker(self):
        self.row['afterSyncEvent'] = 'example-source-ready'
        with patch.dict(os.environ, {'GH_SYNC_TOKEN': 'fixture'}), \
             patch.object(sync.urllib.request, 'urlopen', side_effect=OSError('fixture')):
            with self.assertRaisesRegex(sync.SyncError, 'TRACKING_VERIFIED_HANDOFF_FAILED'):
                self.invoke()
        self.assert_clean_source()

    def test_bootstrap_preserves_binary_source_and_product_branches(self):
        self.assertEqual(self.invoke()[0], 'initialized upstream')
        self.assert_clean_source()

    def test_repeat_is_no_change_and_workflow_only_update_is_pruned(self):
        self.invoke()
        initial = self.tracking_sha()
        self.assertEqual(self.invoke()[0], 'no change')
        self.write('.github/workflows/upstream.yml', b'name: changed workflow only\n')
        self.commit('workflow only')
        self.assertEqual(self.invoke()[0], 'no change')
        self.assertEqual(initial, self.tracking_sha())
        self.assert_clean_source()

    def test_next_source_commit_fast_forwards(self):
        self.invoke()
        previous = self.tracking_sha()
        self.write('src/new.txt', b'new\n')
        self.commit('new application source')
        self.assertEqual(self.invoke()[0], 'updated upstream')
        self.git(self.private, 'merge-base', '--is-ancestor', previous, self.tracking_sha())
        self.assert_clean_source()

    def test_workflow_removed_from_tip_is_still_removed_from_history(self):
        (self.source / '.github/workflows/upstream.yml').unlink()
        self.commit('delete workflow')
        self.invoke()
        self.assert_clean_source()

    def test_windows_invalid_historical_path_stays_in_bare_source_only(self):
        # Build the historical http:/github/... tree as Git objects. Never
        # create or check out an illegal Windows filename, even on Linux.
        def write_object(*arguments, content):
            return sync.run(self.source, *arguments, stdin=content.encode('utf-8'),
                            binary=True).stdout.decode('ascii').strip()
        blob = write_object('hash-object', '-w', '--stdin',
                            content='historical source template\n')
        github_tree = write_object('mktree',
                                  content='100644 blob {}\tpull_request_template.md\n'.format(blob))
        http_tree = write_object('mktree',
                                content='040000 tree {}\tgithub\n'.format(github_tree))
        original_head = self.git(self.source, 'rev-parse', 'main')
        entries = self.git(self.source, 'ls-tree', 'main')
        root_tree = write_object('mktree',
                                 content=entries + '\n040000 tree {}\thttp:\n'.format(http_tree))
        historical_head = write_object('commit-tree', root_tree, '-p', original_head,
                                       content='retain historical Windows-incompatible path\n')
        self.git(self.source, 'update-ref', 'refs/heads/main', historical_head, original_head)

        self.assertEqual(self.invoke()[0], 'initialized upstream')
        self.assert_clean_source()  # All non-workflow paths and binary bytes match.
        historical_path = 'http:/github/pull_request_template.md'
        self.assertEqual(self.git(self.private, 'rev-parse',
                                  'refs/heads/upstream:' + historical_path), blob)
        bare = self.root / 'attempt-1' / 'upstream.git'
        self.assertEqual(self.git(bare, 'rev-parse', '--is-bare-repository'), 'true')
        self.assertEqual(self.git(bare, 'config', '--local', '--get', 'core.protectNTFS'), 'false')
        self.assertNotIn('http:', [path.name for path in self.source.iterdir()])
        self.assertNotIn('http:', [path.name for path in bare.rglob('*')])
        for untouched in (self.source, self.private, self.root / 'attempt-1' / 'private.git'):
            check = subprocess.run(['git', 'config', '--local', '--get', 'core.protectNTFS'],
                                   cwd=str(untouched), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(check.returncode, 1)  # Other repository config remains unchanged.

    def test_merge_parents_exclude_workflows_and_preserve_binary_content(self):
        self.git(self.source, 'checkout', '-q', '-b', 'feature')
        self.write('.github/workflows/side.yml', b'name: side workflow\n')
        self.write('assets/from-side.bin', bytes(reversed(range(256))))
        self.commit('side branch source and workflow')
        self.git(self.source, 'checkout', '-q', 'main')
        self.write('src/main-only.txt', b'main branch content\n')
        self.commit('main branch source')
        self.git(self.source, 'merge', '--no-ff', '--no-edit', 'feature')
        self.invoke()
        self.assert_clean_source()
        sha = self.tracking_sha()
        self.assertEqual(len(self.git(self.private, 'rev-list', '--parents', '-n', '1', sha).split()), 3)
        for commit in self.git(self.private, 'rev-list', sha).splitlines():
            self.assertEqual(self.git(self.private, 'ls-tree', '-r', '--name-only', commit,
                                      '--', '.github/workflows'), '')

    def test_dry_run_missing_branch_does_not_create_it(self):
        self.assertIn('bootstrap prepared', self.invoke(dry_run=True)[0])
        self.assertIsNone(self.tracking_sha())

    def test_dry_run_existing_branch_does_not_advance_it(self):
        self.invoke()
        old = self.tracking_sha()
        self.write('src/new.txt', b'pending\n')
        self.commit('pending source')
        self.assertIn('fast-forward prepared', self.invoke(dry_run=True)[0])
        self.assertEqual(old, self.tracking_sha())

    def test_diverged_private_tracking_branch_is_not_overwritten(self):
        self.invoke()
        # Product main contains unfiltered history and is deliberately divergent.
        self.git(self.private, 'update-ref', 'refs/heads/upstream', self.product_sha)
        with self.assertRaisesRegex(sync.SyncError, 'diverged'):
            self.invoke()
        self.assertEqual(self.product_sha, self.tracking_sha())

    def test_rewritten_official_history_is_not_force_pushed(self):
        self.invoke()
        old = self.tracking_sha()
        self.git(self.source, 'checkout', '-q', '--orphan', 'replacement')
        self.git(self.source, 'rm', '-q', '-rf', '.')
        self.write('replacement.txt', b'new root\n')
        self.commit('rewritten official root')
        self.git(self.source, 'branch', '-M', 'main')
        with self.assertRaisesRegex(sync.SyncError, 'diverged'):
            self.invoke()
        self.assertEqual(old, self.tracking_sha())

    def test_unreadable_remote_is_not_treated_as_missing_branch(self):
        self.urls[self.row['repository']] = str(self.root / 'absent.git')
        with self.assertRaisesRegex(sync.SyncError, 'REMOTE_BRANCH_READ_FAILED'):
            self.invoke()

class SourcePatchTransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='source-patch-regression-')
        self.root = Path(self.temp.name)
        config = self.root / 'gitconfig'
        config.write_bytes(b'')
        self.env = patch.dict(os.environ, {
            'GIT_AUTHOR_NAME': 'Sync test', 'GIT_AUTHOR_EMAIL': 'sync@example.invalid',
            'GIT_COMMITTER_NAME': 'Sync test', 'GIT_COMMITTER_EMAIL': 'sync@example.invalid',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': str(config),
            'GIT_ALLOW_PROTOCOL': 'file',
        })
        self.env.start()
        self.source = self.root / 'official'
        self.private = self.root / 'private.git'
        self.urls = {'example-source/patch-project': str(self.source),
                     'example-org/patch-project': str(self.private)}
        self.url_patch = patch.object(sync, 'repository_url', self.urls.__getitem__)
        self.url_patch.start()
        self.git(self.root, 'init', '-q', '-b', 'master', str(self.source))
        self.git(self.root, 'init', '-q', '--bare', str(self.private))
        self.write('.gitattributes', b'src/** -text\nassets/** -text\n')
        self.initial = {'src/lf.txt': b'first\nold value\nlast\n',
                        'src/crlf.txt': b'first\r\nold value\r\nlast\r\n',
                        'src/legacy.txt': b'first \xff\nold \x96 value\nlast\n',
                        'assets/data.bin': bytes(range(256))}
        for name, data in self.initial.items():
            self.write(name, data)
        self.commit('official baseline')
        self.base = self.git(self.source, 'rev-parse', 'HEAD').decode('ascii').strip()
        self.git(self.source, 'push', '-q', str(self.private), 'HEAD:refs/heads/main')
        self.private_head = self.git(self.private, 'rev-parse', 'main')
        self.current = {'src/lf.txt': b'first\nnew value\nlast\n',
                        'src/crlf.txt': b'first\r\nnew value\r\nlast\r\n',
                        'src/legacy.txt': b'first \xff\nnew \x96 value\nlast\n',
                        'assets/data.bin': bytes(reversed(range(256)))}
        for name, data in self.current.items():
            self.write(name, data)
        self.commit('official text and binary update')
        self.head = self.git(self.source, 'rev-parse', 'HEAD').decode('ascii').strip()
        self.row = {'repository': 'example-org/patch-project',
                    'upstream': 'example-source/patch-project', 'upstreamBranch': 'master',
                    'targetBranch': 'main', 'mode': 'source-patch'}

    def tearDown(self):
        self.url_patch.stop()
        self.env.stop()
        self.temp.cleanup()

    def git(self, cwd, *args):
        return subprocess.run(['git', *args], cwd=str(cwd), check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout

    def write(self, relative, data):
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def commit(self, message):
        self.git(self.source, 'add', '-A')
        self.git(self.source, 'commit', '-q', '-m', message)

    def test_source_patch_preserves_crlf_non_utf8_and_binary_without_pushing(self):
        workspace = self.root / 'sync'
        workspace.mkdir()
        result, sha = sync.sync_patch(workspace, self.row, dry_run=True)
        self.assertEqual(result, 'dry-run: changes prepared')
        self.assertEqual(sha, self.head[:12])
        for name, expected in self.current.items():
            self.assertEqual(self.git(workspace / 'private', 'show', ':' + name), expected)
        self.assertEqual(self.git(self.private, 'rev-parse', 'main'), self.private_head)

    def test_windows_text_stdin_corrupts_lf_patch_but_raw_bytes_apply(self):
        destination = self.root / 'apply'
        self.git(self.root, 'clone', '-q', '-b', 'main', str(self.private), str(destination))
        raw_patch = self.git(self.source, 'diff', '--binary', '--no-ext-diff',
                             self.base, self.head, '--', 'src/lf.txt')
        self.assertNotIn(b'\r', raw_patch)
        stream = io.BytesIO()
        writer = io.TextIOWrapper(stream, encoding='utf-8', newline='\r\n')
        writer.write(raw_patch.decode('utf-8'))
        writer.flush()
        windows_stdin = stream.getvalue()
        self.assertIn(b'\r\n', windows_stdin)
        bad = subprocess.run(['git', 'apply', '--3way', '--index', '--whitespace=nowarn'],
                             cwd=str(destination), input=windows_stdin,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn(b'patch failed: src/lf.txt', bad.stderr)
        self.git(destination, 'reset', '--hard', '-q', 'HEAD')
        good = sync.run(destination, 'apply', '--3way', '--index', '--whitespace=nowarn',
                        stdin=raw_patch, binary=True)
        self.assertEqual(good.returncode, 0)
        self.assertEqual(self.git(destination, 'show', ':src/lf.txt'), self.current['src/lf.txt'])



class FastForwardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {
            'GIT_AUTHOR_NAME': 'Sync test', 'GIT_AUTHOR_EMAIL': 'sync@example.invalid',
            'GIT_COMMITTER_NAME': 'Sync test', 'GIT_COMMITTER_EMAIL': 'sync@example.invalid',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
        })
        self.env.start()
        self.source = self.root / 'source'
        self.dest = self.root / 'dest.git'
        sync.run(self.root, 'init', '-q', '-b', 'main', str(self.source))
        sync.run(self.root, 'init', '-q', '--bare', str(self.dest))
        self.commit('file.txt', 'base')
        sync.run(self.source, 'push', '-q', str(self.dest), 'HEAD:refs/heads/upstream', 'HEAD:refs/heads/main')
        self.base = sync.output(self.dest, 'rev-parse', 'main')
        self.row = {'repository': 'example-org/mirror', 'upstream': 'example-source/mirror',
                    'provider': 'gitee', 'upstreamBranch': 'main', 'targetBranch': 'upstream',
                    'mode': 'fast-forward-track', 'frequency': 'monthly'}
        self.target_patch = patch.object(sync, 'repository_url', return_value=str(self.dest))
        self.source_patch = patch.object(sync, 'source_url', return_value=str(self.source))
        self.target_patch.start()
        self.source_patch.start()

    def tearDown(self):
        self.target_patch.stop()
        self.source_patch.stop()
        self.env.stop()
        self.temp.cleanup()

    def commit(self, name, text):
        p = self.source / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8')
        sync.run(self.source, 'add', '-A')
        sync.run(self.source, 'commit', '-qm', text)

    def invoke(self, dry_run=False):
        with tempfile.TemporaryDirectory(dir=self.root) as work:
            return sync.sync_fast_forward(Path(work), self.row, dry_run)

    def test_no_change_skips_fetch(self):
        real = sync.run
        with patch.object(sync, 'run', wraps=real) as spy:
            self.assertEqual(self.invoke()[0], 'no change')
            self.assertFalse(any(call.args[1] in ('init', 'fetch', 'push') for call in spy.call_args_list))

    def test_dry_run_and_fast_forward(self):
        self.commit('file.txt', 'updated')
        self.assertIn('dry-run', self.invoke(True)[0])
        self.assertEqual(sync.output(self.dest, 'rev-parse', 'upstream'), self.base)
        self.assertEqual(self.invoke()[0], 'updated')
        self.assertEqual(sync.output(self.dest, 'rev-parse', 'upstream'), sync.output(self.source, 'rev-parse', 'main'))
        self.assertEqual(sync.output(self.dest, 'rev-parse', 'main'), self.base)

    def test_workflow_history_is_not_imported(self):
        self.commit('.github/workflows/untrusted.yml', 'untrusted')
        with self.assertRaisesRegex(sync.SyncError, 'WORKFLOW_HISTORY_REQUIRES_REVIEW'):
            self.invoke()
        self.assertEqual(sync.output(self.dest, 'rev-parse', 'upstream'), self.base)

    def test_target_mode_policy(self):
        config = {'schema': 1, 'owner': 'example-org', 'repositories': [self.row]}
        sync.validate(config, 'example-org')
        bad = copy.deepcopy(config)
        bad['repositories'][0]['targetBranch'] = 'main'
        with self.assertRaises(sync.SyncError):
            sync.validate(bad, 'example-org')


if __name__ == '__main__':
    unittest.main(verbosity=2)
