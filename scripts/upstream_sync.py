#!/usr/bin/env python3
"""Private-configured source synchronization on an independent public controller."""
import argparse
import concurrent.futures
import datetime as dt
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from snapshot_sync import sync_snapshot
from selective_release_sync import MODE as SELECTIVE_MODE, SelectiveError, validate_selective, sync_selective


class SyncError(Exception):
    pass


# Public workflow logs must never include remote URLs, Git stderr, filenames,
# private commit IDs, payloads or detailed source errors.
def run(cwd, *args, stdin=None, allow_failure=False, binary=False):
    env = dict(os.environ)
    env.update(GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL=os.devnull, FILTER_BRANCH_SQUELCH_WARNING='1')
    env.pop('GIT_ASKPASS', None)
    env.pop('GH_SYNC_TOKEN', None)
    env.pop('UPSTREAM_CONFIG_JSON', None)
    for key in list(env):
        if key.startswith(('GIT_TRACE', 'GIT_CONFIG_KEY_', 'GIT_CONFIG_VALUE_')):
            env.pop(key)
    env.pop('GIT_CONFIG_PARAMETERS', None)
    # Authentication is scoped to the exact destination URL, never Gitee or
    # other upstream repositories. No credential is stored in argv or Git config.
    token = os.environ.get('GH_SYNC_TOKEN')
    target = os.environ.get('SYNC_TARGET_URL')
    config = [('credential.helper', ''), ('core.hooksPath', os.devnull),
              ('http.followRedirects', 'false')]
    if token and target:
        auth = base64.b64encode(('x-access-token:' + token).encode()).decode()
        config.append(('http.' + target + '.extraHeader', 'Authorization: Basic ' + auth))
    env['GIT_CONFIG_COUNT'] = str(len(config))
    for index, (key, value) in enumerate(config):
        env['GIT_CONFIG_KEY_' + str(index)] = key
        env['GIT_CONFIG_VALUE_' + str(index)] = value
    text_options = {} if binary else {'text': True, 'encoding': 'utf-8', 'errors': 'replace'}
    result = subprocess.run(['git', *args], cwd=str(cwd), input=stdin, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **text_options)
    if result.returncode and not allow_failure:
        raise SyncError('GIT_' + args[0].upper().replace('-', '_') + '_FAILED')
    return result


def output(cwd, *args):
    return run(cwd, *args).stdout.strip()


def repository_url(name):
    return 'https://github.com/{}.git'.format(name)


def source_url(row):
    if row.get('provider', 'github') == 'gitee':
        return 'https://gitee.com/{}.git'.format(row['upstream'])
    return repository_url(row['upstream'])


def clone(workdir, name, branch, destination):
    path = workdir / destination
    run(workdir, 'clone', '--quiet', '--no-tags', '--single-branch', '--branch', branch,
        repository_url(name), str(path))
    return path


def validate(config, owner):
    if not isinstance(config, dict) or config.get('schema') != 1 or config.get('owner') != owner:
        raise SyncError('INVALID_CONFIG')
    rows = config.get('repositories')
    if not isinstance(rows, list) or not rows:
        raise SyncError('INVALID_CONFIG')
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise SyncError('INVALID_CONFIG')
        repo, upstream = row.get('repository'), row.get('upstream')
        target, source = row.get('targetBranch'), row.get('upstreamBranch')
        mode, provider = row.get('mode'), row.get('provider', 'github')
        if mode == SELECTIVE_MODE:
            if source is not None:
                raise SyncError('INVALID_MODE_TARGET')
            source = 'release-tags'  # internal validation only; no moving branch is used
        if not all(isinstance(x, str) for x in (repo, upstream, target, source, mode, provider)):
            raise SyncError('INVALID_CONFIG')
        name_pattern = r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+'
        if (not re.fullmatch(name_pattern, repo) or not re.fullmatch(name_pattern, upstream)
                or repo.split('/')[0] != owner or repo in seen
                or repo == os.environ.get('GITHUB_REPOSITORY')
                or repo.lower() == upstream.lower() and provider == 'github'
                or any(x in ('.', '..') for x in (repo + '/' + upstream).split('/'))
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', source)
                or '..' in source or source.endswith(('.', '.lock'))
                or row.get('frequency', 'weekly') not in ('weekly', 'monthly', 'manual')):
            raise SyncError('INVALID_CONFIG')
        seen.add(repo)
        valid = ((mode == SELECTIVE_MODE and target == 'upstream-track' and provider == 'github')
                 or (mode == 'source-patch' and target == 'main' and provider == 'github')
                 or (mode == 'snapshot-track' and target == 'upstream-track'
                     and provider == 'github' and source == 'main')
                 or (mode == 'sanitized-track' and target in ('upstream', 'upstream-track')
                     and provider == 'github')
                 or (mode == 'fast-forward-track' and target in ('upstream', 'upstream-track')
                     and provider in ('github', 'gitee')))
        if not valid:
            raise SyncError('INVALID_MODE_TARGET')
        if mode == SELECTIVE_MODE:
            validate_selective(row)
        # Downstream event consumers must be qualified for the new controller
        # before activation; source-only dry runs are still supported.
        event = row.get('afterSyncEvent')
        if event is not None and (mode != 'sanitized-track' or
                not isinstance(event, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,79}', event)):
            raise SyncError('INVALID_HANDOFF')


def sync_patch(workdir, row, dry_run, receipt=None):
    dest = clone(workdir, row['repository'], 'main', 'private')
    upstream_ref = 'refs/remotes/upstream/source'
    run(dest, 'remote', 'add', 'upstream', source_url(row))
    run(dest, 'fetch', '--quiet', '--no-tags', 'upstream',
        '+refs/heads/{}:{}'.format(row['upstreamBranch'], upstream_ref))
    upstream_sha = output(dest, 'rev-parse', upstream_ref)
    state_file = dest / '.github' / 'upstream-sync-state.json'
    if state_file.exists():
        state = json.loads(state_file.read_text(encoding='utf-8'))
        if (state.get('schema') != 1 or state.get('repository') != row['upstream']
                or state.get('branch') != row['upstreamBranch']
                or state.get('workflowPolicy') != 'exclude'
                or not re.fullmatch(r'[0-9a-f]{40}', str(state.get('upstreamCommit', '')))):
            raise SyncError('Unknown upstream baseline; manual review required')
        base = state['upstreamCommit']
    else:
        result = run(dest, 'merge-base', 'HEAD', upstream_ref, allow_failure=True)
        if result.returncode:
            raise SyncError('No shared upstream ancestor; manual bootstrap required')
        base = result.stdout.strip()
    run(dest, 'cat-file', '-e', '{}^{{commit}}'.format(base))
    if run(dest, 'merge-base', '--is-ancestor', base, upstream_ref, allow_failure=True).returncode:
        raise SyncError('Upstream rewritten/diverged; refusing update')
    if base == upstream_sha:
        return 'no change', upstream_sha[:12]
    patch = run(dest, 'diff', '--binary', '--no-ext-diff', base, upstream_sha,
                '--', '.', ':(exclude).github/workflows',
                ':(exclude).github/upstream-sync-state.json',
                ':(exclude).github/upstream-sync.json', binary=True).stdout
    if patch:
        result = run(dest, 'apply', '--3way', '--index', '--whitespace=nowarn',
                     stdin=patch, allow_failure=True, binary=True)
        if result.returncode or output(dest, 'ls-files', '-u'):
            raise SyncError('Source conflict (no push); reviewed integration required: '
                            + result.stderr.decode('utf-8', errors='replace').strip()[-240:])
    changes = output(dest, 'diff', '--cached', '--name-only')
    if any(p.startswith('.github/workflows/') or p.lower() == '.github/upstream-sync.json' for p in changes.splitlines()):
        raise SyncError('Upstream workflow change reached staging; refusing push')
    state = {'schema': 1, 'repository': row['upstream'],
             'branch': row['upstreamBranch'], 'upstreamCommit': upstream_sha,
             'workflowPolicy': 'exclude'}
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, indent=2) + '\n', encoding='utf-8')
    run(dest, 'add', '--', '.github/upstream-sync-state.json')
    run(dest, 'diff', '--cached', '--check', '--', '.github/upstream-sync-state.json')
    if dry_run:
        return 'dry-run: changes prepared', upstream_sha[:12]
    run(dest, 'config', 'user.name', 'github-actions[bot]')
    run(dest, 'config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com')
    run(dest, 'commit', '--quiet', '-m', 'chore: sync upstream source (exclude workflows)')
    target_sha = output(dest, 'rev-parse', 'HEAD')
    if receipt is not None:
        receipt.update(kind='push', head_sha=target_sha, branch='main', workflow='.github/workflows/ci.yml', started=dt.datetime.now(dt.timezone.utc).isoformat())
    run(dest, 'push', '--quiet', 'origin', 'HEAD:refs/heads/main')
    if remote_branch_sha(dest, 'origin', 'refs/heads/main') != output(dest, 'rev-parse', 'HEAD'):
        raise SyncError('REMOTE_VERIFICATION_FAILED')
    if receipt is not None:
        receipt['verified'] = True
    return 'updated main', upstream_sha[:12]


def remote_branch_sha(cwd, remote, ref):
    result = run(cwd, 'ls-remote', '--exit-code', '--heads', remote, ref,
                 allow_failure=True)
    if result.returncode == 2:
        return None
    if result.returncode:
        raise SyncError('REMOTE_BRANCH_READ_FAILED')
    fields = result.stdout.strip().split()
    if len(fields) != 2 or fields[1] != ref or not re.fullmatch(r'[0-9a-f]{40}', fields[0]):
        raise SyncError('Unexpected remote tracking branch response')
    return fields[0]


def dispatch_tracking_ready(cwd, row, tracking_sha, source_sha, dry_run, receipt=None):
    """Only a verified tracking result may hand off to its configured owner."""
    if dry_run or not row.get('afterSyncEvent'):
        return False
    if row['mode'] != 'sanitized-track':
        raise SyncError('INVALID_HANDOFF')
    if receipt is not None:
        receipt.update(kind='dispatch', verified=True, accepted=False)
    try:
        owner_sha = remote_branch_sha(cwd, repository_url(row['repository']), 'refs/heads/main')
        workflow_sha = output(Path(__file__).resolve().parents[1], 'rev-parse', 'HEAD')
        if any(not re.fullmatch(r'[0-9a-f]{40}', str(value or ''))
               for value in (tracking_sha, source_sha, owner_sha, workflow_sha)):
            raise SyncError('HANDOFF_METADATA_FAILED')
        token = os.environ.get('GH_SYNC_TOKEN')
        if not token:
            raise SyncError('HANDOFF_METADATA_FAILED')
        payload = {'event_type': row['afterSyncEvent'], 'client_payload': {
            'schema': 1, 'tracking_branch': row['targetBranch'],
            'tracking_sha': tracking_sha, 'source_repository': row['upstream'],
            'source_sha': source_sha, 'owner_sha': owner_sha,
            'sync_workflow_sha': workflow_sha,
            'run': {'repository': os.environ.get('GITHUB_REPOSITORY', ''),
                    'id': os.environ.get('GITHUB_RUN_ID', ''),
                    'attempt': os.environ.get('GITHUB_RUN_ATTEMPT', '')}}}
        if receipt is not None:
            receipt.update(head_sha=owner_sha, branch='main', workflow='.github/workflows/localize-upstream.yml',
                           payload=payload['client_payload'], started=dt.datetime.now(dt.timezone.utc).isoformat())
        request = urllib.request.Request(
            'https://api.github.com/repos/{}/dispatches'.format(row['repository']),
            data=json.dumps(payload, ensure_ascii=True).encode('utf-8'), method='POST',
            headers={'Authorization': 'Bearer ' + token,
                     'Accept': 'application/vnd.github+json',
                     'Content-Type': 'application/json',
                     'X-GitHub-Api-Version': '2022-11-28'})
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 204:
                raise SyncError('HANDOFF_DISPATCH_FAILED')
    except Exception:
        # The tracking branch has already been verified. Preserve it; retry the
        # existing sync entry later to re-dispatch on the no-change path.
        raise SyncError('TRACKING_VERIFIED_HANDOFF_FAILED') from None
    if receipt is not None:
        receipt['accepted'] = True
    return True


def sync_track(workdir, row, dry_run, receipt=None):
    """Bootstrap or advance only a sanitized tracking branch, never product code."""
    target = row['targetBranch']
    target_ref = 'refs/heads/' + target
    source_ref = 'refs/heads/' + row['upstreamBranch']
    dest = workdir / 'private.git'
    run(workdir, 'init', '--quiet', '--bare', str(dest))
    run(dest, 'remote', 'add', 'origin', repository_url(row['repository']))
    old_sha = remote_branch_sha(dest, 'origin', target_ref)
    if old_sha:
        run(dest, 'fetch', '--quiet', '--no-tags', 'origin',
            target_ref + ':' + target_ref)
        if output(dest, 'rev-parse', target_ref) != old_sha:
            raise SyncError('Tracking branch changed while fetching; retry with its new head')

    # No worktree/index assumptions and no host Shell argument forwarding.
    # subprocess passes every native argument, including '--', as one list item.
    upstream = workdir / 'upstream.git'
    run(workdir, 'clone', '--quiet', '--no-tags', '--bare', '--single-branch',
        '--branch', row['upstreamBranch'], source_url(row), str(upstream))
    # Historical trees can contain names a Windows worktree cannot represent.
    # This isolated bare clone uses only an index-filter, never a tree checkout;
    # retain those source entries and relax NTFS checks only in its local config.
    run(upstream, 'config', '--local', 'core.protectNTFS', 'false')
    original_sha = output(upstream, 'rev-parse', source_ref)
    os.environ['FILTER_BRANCH_SQUELCH_WARNING'] = '1'
    run(upstream, 'filter-branch', '--force', '--index-filter',
        'git rm -rq --cached --ignore-unmatch .github/workflows',
        '--prune-empty', '--', source_ref)
    sanitized_sha = output(upstream, 'rev-parse', source_ref)
    if output(upstream, 'ls-tree', '-r', '--name-only', sanitized_sha,
              '--', '.github/workflows'):
        raise SyncError('Workflow paths remain after upstream sanitization')
    if output(upstream, 'log', '--full-history', '--format=%H', sanitized_sha,
              '--', '.github/workflows'):
        raise SyncError('Workflow history remains after upstream sanitization')
    run(upstream, 'diff', '--exit-code', '--no-ext-diff', original_sha, sanitized_sha,
        '--', '.', ':(exclude).github/workflows')
    run(dest, 'fetch', '--quiet', '--no-tags', str(upstream),
        source_ref + ':refs/remotes/sanitized/source')
    if output(dest, 'rev-parse', 'refs/remotes/sanitized/source') != sanitized_sha:
        raise SyncError('Fetched sanitized SHA does not match the validated source')
    if old_sha == sanitized_sha:
        dispatch_tracking_ready(dest, row, sanitized_sha, original_sha, dry_run, receipt)
        return 'no change', original_sha[:12]
    if old_sha and run(dest, 'merge-base', '--is-ancestor', old_sha, sanitized_sha,
           allow_failure=True).returncode:
        raise SyncError('Sanitized history diverged; refusing non-fast-forward push')
    if dry_run:
        return ('dry-run: fast-forward prepared' if old_sha
                else 'dry-run: tracking branch bootstrap prepared'), original_sha[:12]
    run(dest, 'push', '--quiet', 'origin',
        '{}:{}'.format(sanitized_sha, target_ref))
    if remote_branch_sha(dest, 'origin', target_ref) != sanitized_sha:
        raise SyncError('Remote tracking branch SHA does not match the pushed source')
    dispatch_tracking_ready(dest, row, sanitized_sha, original_sha, dry_run, receipt)
    return ('updated ' if old_sha else 'initialized ') + target, original_sha[:12]


def sync_fast_forward(workdir, row, dry_run):
    """Exact upstream commits; never force-push or introduce workflow history."""
    dest = repository_url(row['repository'])
    source = source_url(row)
    target_ref = 'refs/heads/' + row['targetBranch']
    source_ref = 'refs/heads/' + row['upstreamBranch']
    before = remote_branch_sha(workdir, dest, target_ref)
    wanted = remote_branch_sha(workdir, source, source_ref)
    if not before or not wanted:
        raise SyncError('REVIEW_REQUIRED_BASELINE')
    if before == wanted:
        return 'no change', wanted[:12]
    run(workdir, 'init', '--quiet', '--bare')
    run(workdir, 'fetch', '--quiet', '--no-tags', dest, target_ref + ':refs/heads/target')
    if output(workdir, 'rev-parse', 'refs/heads/target') != before:
        raise SyncError('TARGET_MOVED')
    run(workdir, 'fetch', '--quiet', '--no-tags', source, source_ref + ':refs/heads/source')
    if output(workdir, 'rev-parse', 'refs/heads/source') != wanted:
        raise SyncError('SOURCE_MOVED')
    if run(workdir, 'merge-base', '--is-ancestor', before, wanted, allow_failure=True).returncode:
        raise SyncError('NON_FAST_FORWARD')
    if (output(workdir, 'ls-tree', '-r', '--name-only', wanted, '--', '.github/workflows')
            or output(workdir, 'log', '--full-history', '--format=%H', wanted, '--', '.github/workflows')):
        raise SyncError('WORKFLOW_HISTORY_REQUIRES_REVIEW')
    if dry_run:
        return 'dry-run: fast-forward prepared', wanted[:12]
    run(workdir, 'push', '--quiet', dest, wanted + ':' + target_ref)
    if remote_branch_sha(workdir, dest, target_ref) != wanted:
        raise SyncError('REMOTE_VERIFICATION_FAILED')
    return 'updated', wanted[:12]


def sync_one(task):
    i, row, tmp, apply = task
    failed = False
    workspace = Path(tmp) / ('repo' + str(i))
    workspace.mkdir()
    os.environ['SYNC_TARGET_URL'] = repository_url(row['repository'])
    receipt = {'slot': i, 'repository': row['repository'], 'kind': 'none', 'verified': False, 'source': 'FAILED'}
    try:
        mode = row['mode']
        if mode == 'source-patch':
            result, _ = sync_patch(workspace, row, not apply, receipt)
        elif mode == 'sanitized-track':
            result, _ = sync_track(workspace, row, not apply, receipt)
        elif mode == 'snapshot-track':
            result, _ = sync_snapshot(workspace, row, not apply, run,
                                      output, clone, SyncError,
                                      repository_url(row['repository']), source_url(row))
        elif mode == SELECTIVE_MODE:
            result, _ = sync_selective(workspace, row, not apply, run, output,
                                       remote_branch_sha, repository_url)
        else:
            result, _ = sync_fast_forward(workspace, row, not apply)
        receipt['source'] = 'NO_CHANGE' if result == 'no change' else ('UPDATED' if apply else 'PREPARED')
        message = 'slot={} status={}'.format(i, receipt['source'])
    except Exception as exc:
        failed = True
        # Fixed allowlisted categories only; never emit arbitrary exception text.
        code = 'SYNC_FAILED'
        if isinstance(exc, SelectiveError):
            if re.fullmatch(r'SELECTIVE_(?:CONFIG|TAG_INVALID|RELEASE_READ_FAILED|BASELINE_CHANGED|TAG_CHANGED|PIN_INVALID|TREE_INVALID|SCOPE_MISSING|BLOB_INVALID|SCOPE_LIMIT|SOURCE_MOVED|BASELINE_REVIEW|TARGET_MOVED)', str(exc)):
                code = str(exc)
            elif str(exc) == 'REMOTE_VERIFICATION_FAILED':
                code = str(exc)
        elif isinstance(exc, SyncError):
            message = str(exc)
            if re.fullmatch(r'GIT_(?:CLONE|FETCH|INIT|CONFIG|REV_PARSE|FILTER_BRANCH|DIFF|APPLY|CAT_FILE|READ_TREE|RM|PUSH|COMMIT|ADD|CHECKOUT|LOG|LS_TREE|LS_FILES|MERGE_BASE|REMOTE)_FAILED', message):
                code = message
            elif message in ('REMOTE_BRANCH_READ_FAILED', 'REVIEW_REQUIRED_BASELINE',
                             'TARGET_MOVED', 'SOURCE_MOVED', 'NON_FAST_FORWARD',
                             'WORKFLOW_HISTORY_REQUIRES_REVIEW', 'REMOTE_VERIFICATION_FAILED',
                             'TRACKING_VERIFIED_HANDOFF_FAILED'):
                code = message
            elif message.startswith('Source conflict'):
                code = 'SOURCE_CONFLICT'
            elif 'diverged' in message or 'rewrite' in message:
                code = 'HISTORY_REVIEW'
            elif 'baseline' in message or 'snapshot state' in message:
                code = 'BASELINE_REVIEW'
        if code == 'TRACKING_VERIFIED_HANDOFF_FAILED':
            receipt['source'] = 'VERIFIED_HANDOFF_FAILED'
        message = 'slot={} status=FAILED code={}'.format(i, code)
    finally:
        os.environ.pop('SYNC_TARGET_URL', None)
    return receipt, failed, message


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cohort', choices=('all', 'weekly', 'monthly'), default='all')
    parser.add_argument('--slot', type=int, default=0, help='1-based private configuration row; 0 selects cohort')
    parser.add_argument('--key', default='', help='SHA256 of exact registered repository name')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--receipt-file', type=Path)
    args = parser.parse_args()
    if not os.environ.get('GH_SYNC_TOKEN'):
        raise SyncError('CONFIG_OR_CREDENTIAL_MISSING')
    owner = os.environ.get('GITHUB_REPOSITORY_OWNER', '')
    from upstream_registry import load_config
    config = load_config(owner, os.environ['GH_SYNC_TOKEN'])
    validate(config, owner)
    if args.key and (args.slot or not re.fullmatch(r'[0-9a-f]{64}', args.key)):
        raise SyncError('INVALID_TARGET_KEY')
    slots = config.get('registrySlots', {})
    def select():
        return [(slots.get(row['repository'],i),row) for i,row in enumerate(config['repositories'],1)
                if (hashlib.sha256(row['repository'].encode()).hexdigest() == args.key if args.key else
                    slots.get(row['repository'],i) == args.slot if args.slot else
                    args.cohort == 'all' or row.get('frequency','weekly') == args.cohort)]
    rows = select()
    if not rows:
        raise SyncError('NO_SELECTED_ROWS')
    failures = 0
    receipts = []
    if args.receipt_file:
        args.receipt_file.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='upstream-sync-') as tmp:
        # 獨立 process：每個 Repo 的 Git 認證環境、工作區、派送及錯誤互不污染。
        with concurrent.futures.ProcessPoolExecutor(max_workers=min(3,len(rows))) as pool:
            for receipt, failed, message in pool.map(sync_one, [(i,row,tmp,args.apply) for i,row in rows]):
                receipts.append(receipt)
                failures += int(failed)
                print(message, flush=True)
    if args.receipt_file:
        fd = os.open(args.receipt_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump({'schema': 1, 'dry_run': not args.apply, 'rows': receipts, 'config': config}, stream)
    print('SYNC_RESULT rows={} failures={} dry_run={}'.format(len(rows), failures, not args.apply))
    return 1 if failures else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        print('SYNC_SETUP_FAILED: check private configuration and credentials', file=sys.stderr)
        sys.exit(1)
