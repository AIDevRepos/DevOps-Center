#!/usr/bin/env python3
"""每週組織清理；公開日誌只輸出統計。手動資格驗證預設唯讀。"""
import argparse
import base64
import collections
import datetime as dt
import json
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from maintenance_audit import Api, branch_category, protected_targets, ref_in_repo
from upstream_sync import run, repository_url, remote_branch_sha

KEEP_PATH = '.github/maintenance-keep.json'
AGE = dt.timedelta(days=7)
RUN_FIELDS = ('id', 'workflow_id', 'status', 'conclusion', 'head_sha',
              'run_attempt', 'created_at', 'updated_at', 'event')


def instant(s):
    value = dt.datetime.fromisoformat(s.replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError('TIMESTAMP_INVALID')
    return value.astimezone(dt.timezone.utc)


def repo_name(repo, owner):
    full = repo['full_name']
    if (not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', full)
            or full.split('/')[0].lower() != owner.lower()):
        raise ValueError('REPO_SCOPE')
    return full


class CleanupApi(Api):
    def request(self, path, method='GET', optional=False):
        if not path or path.startswith('/') or '://' in path:
            raise ValueError('API_PATH')
        req = urllib.request.Request('https://api.github.com/' + path, method=method,
            headers={'Authorization':'Bearer '+self.token,
                     'Accept':'application/vnd.github+json',
                     'X-GitHub-Api-Version':'2022-11-28',
                     'User-Agent':'devops-weekly-maintenance'})
        try:
            with self.opener.open(req, timeout=30) as response:
                if method == 'DELETE':
                    if response.status != 204:
                        raise ValueError('DELETE_NOT_ACKNOWLEDGED')
                    return None
                return json.load(response)
        except urllib.error.HTTPError as error:
            if optional and method == 'GET' and error.code == 404:
                return None
            raise

    def get(self, path, optional=False):
        return self.request(path, optional=optional)

    def delete_run(self, prefix, run_id):
        if not isinstance(run_id, int) or run_id <= 0:
            raise ValueError('RUN_ID_INVALID')
        self.request(prefix + '/actions/runs/' + str(run_id), method='DELETE')


def read_keep_manifest(api, repos, owner):
    # 私有清單所在 Repo 由實際組織清單發現，不在公開程式內寫入私有名稱。
    manifests = []
    for repo in repos:
        if not repo['private']:
            continue
        prefix = 'repos/' + repo_name(repo, owner)
        ref = urllib.parse.quote(repo['default_branch'], safe='')
        item = api.get(prefix + '/contents/' + KEEP_PATH + '?ref=' + ref, optional=True)
        if item is None:
            continue
        if item.get('type') != 'file' or item.get('encoding') != 'base64':
            raise ValueError('KEEP_MANIFEST_INVALID')
        config = json.loads(base64.b64decode(item['content']))
        if (config.get('schema') != 1 or config.get('scope') != 'organization'
                or config.get('owner') != owner
                or not isinstance(config.get('keepRunIds'), list)
                or not config['keepRunIds']
                or any(type(i) is not int or i <= 0 for i in config['keepRunIds'])):
            raise ValueError('KEEP_MANIFEST_INVALID')
        manifests.append(set(config['keepRunIds']))
    if len(manifests) != 1:
        raise ValueError('KEEP_MANIFEST_REQUIRED')
    return manifests[0]


def branch_candidate(repo, branch, prs, targets, runs, cutoff):
    # fork 的跨 Repo PR 可能不在本 Repo pulls API；不自動刪除。
    if repo.get('fork') or branch_category(repo, branch, prs, targets) != 'ELIGIBLE':
        return False
    name = branch['name']
    if any(r['status'] != 'completed' and r.get('head_branch') == name for r in runs):
        return False
    related = [p for p in prs if ref_in_repo(p['head'], repo['full_name'], name)]
    if not related or any(instant(p['merged_at']) > cutoff for p in related):
        return False
    return True


def run_candidates(runs, keep_ids, cutoff):
    groups = collections.defaultdict(list)
    for r in runs:
        if type(r['id']) is not int or type(r['workflow_id']) is not int:
            raise ValueError('RUN_SCHEMA')
        groups[r['workflow_id']].append(r)
    result = []
    for group in groups.values():
        ordered = sorted(group, key=lambda r: (instant(r['created_at']), r['id']), reverse=True)
        success = next((r for r in ordered if r['status']=='completed' and r['conclusion']=='success'), None)
        if success is None:
            continue
        keep = keep_ids | {ordered[0]['id'], success['id']}
        for r in ordered:
            if r['id'] in keep or r['status'] != 'completed':
                continue
            # 發布用途保留；其他已交付 Artifact 在確認失效前亦保留。
            if r['event'] == 'release' or re.search(r'release|publish|deploy|發布|發佈|部署', r.get('name') or '', re.I):
                continue
            if instant(r['created_at']) <= cutoff and instant(r['updated_at']) <= cutoff:
                result.append(r)
    return result


def has_live_artifact(api, prefix, run_id):
    artifacts = api.pages(prefix + '/actions/runs/' + str(run_id) + '/artifacts?per_page=100', 'artifacts')
    return any(a.get('expired') is not True for a in artifacts)


def make_plan(api, repos, owner, targets, keep_ids, cutoff):
    plan = []
    for repo in repos:
        full = repo_name(repo, owner)
        if repo.get('archived') or repo.get('disabled'):
            continue
        prefix = 'repos/' + full
        bs = api.pages(prefix + '/branches?per_page=100')
        prs = api.pages(prefix + '/pulls?state=all&per_page=100')
        rs = api.pages(prefix + '/actions/runs?per_page=100', 'workflow_runs')
        for b in bs:
            if branch_candidate(repo, b, prs, targets, rs, cutoff):
                plan.append(('branch', full, b))
        for r in run_candidates(rs, keep_ids, cutoff):
            if not has_live_artifact(api, prefix, r['id']):
                plan.append(('run', full, r))
    return plan


def delete_branch_lease(full, name, sha):
    if not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise ValueError('BRANCH_SHA')
    ref = 'refs/heads/' + name
    url = repository_url(full)
    previous = os.environ.get('SYNC_TARGET_URL')
    os.environ['SYNC_TARGET_URL'] = url
    try:
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            run(cwd, 'check-ref-format', ref)
            run(cwd, 'init', '--bare', '--quiet')
            # 不使用無條件 REST DELETE；伺服端檢查預期 SHA。
            run(cwd, 'push', '--quiet', '--force-with-lease='+ref+':'+sha, url, ':'+ref)
            if remote_branch_sha(cwd, url, ref) is not None:
                raise ValueError('BRANCH_READBACK_FAILED')
    finally:
        if previous is None:
            os.environ.pop('SYNC_TARGET_URL', None)
        else:
            os.environ['SYNC_TARGET_URL'] = previous


def apply_item(api, item, owner, targets, keep_ids, cutoff):
    kind, full, old = item
    prefix = 'repos/' + full
    repo = api.get(prefix)
    if (repo_name(repo, owner).lower() != full.lower()
            or repo.get('archived') or repo.get('disabled')):
        return False
    if kind == 'branch':
        name = old['name']
        path = prefix + '/branches/' + urllib.parse.quote(name, safe='')
        fresh = api.get(path, optional=True)
        if fresh is None or fresh['name'] != name or fresh['commit']['sha'] != old['commit']['sha']:
            return False
        prs = api.pages(prefix + '/pulls?state=all&per_page=100')
        runs = api.pages(prefix + '/actions/runs?per_page=100', 'workflow_runs')
        if not branch_candidate(repo, fresh, prs, targets, runs, cutoff):
            return False
        # PR 查詢後再確認 GitHub 保護與 SHA；Git lease 原子檢查 ref。
        current = api.get(path, optional=True)
        if current is None or current['name'] != name or current['protected'] or current['commit']['sha'] != old['commit']['sha']:
            return False
        delete_branch_lease(full, name, old['commit']['sha'])
        return True
    if kind != 'run':
        raise ValueError('ITEM_INVALID')
    path = prefix + '/actions/runs/' + str(old['id'])
    rs = api.pages(prefix + '/actions/workflows/' + str(old['workflow_id']) + '/runs?per_page=100', 'workflow_runs')
    if not any(r['id'] == old['id'] for r in run_candidates(rs, keep_ids, cutoff)):
        return False
    if has_live_artifact(api, prefix, old['id']):
        return False
    fresh = api.get(path, optional=True)
    if fresh is None or any(fresh[k] != old[k] for k in RUN_FIELDS):
        return False
    api.delete_run(prefix, old['id'])
    if api.get(path, optional=True) is not None:
        raise ValueError('RUN_READBACK_FAILED')
    return True


def main():
    from upstream_registry import load_config
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    owner = os.environ.get('GITHUB_REPOSITORY_OWNER', '')
    token = os.environ.get('GH_SYNC_TOKEN', '')
    if not token or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', owner):
        raise ValueError('CONFIG_MISSING')
    config = load_config(owner, token)
    targets = protected_targets(config, owner)
    api = CleanupApi(token)
    cutoff = dt.datetime.now(dt.timezone.utc) - AGE
    repos = api.pages('orgs/'+owner+'/repos?type=all&per_page=100')
    if not repos:
        raise ValueError('NO_REPOS')
    keep_ids = read_keep_manifest(api, repos, owner)
    # 全組織盤點及 Artifact 查詢完整成功之前不寫入任何 Repo。
    plan = make_plan(api, repos, owner, targets, keep_ids, cutoff)
    counts = collections.Counter(x[0] for x in plan)
    print('CLEANUP_PLAN repos={} protected_runs={} branches={} runs={} apply={}'.format(
        len(repos), len(keep_ids), counts['branch'], counts['run'], args.apply), flush=True)
    if not args.apply:
        return 0
    result = collections.Counter()
    for item in plan:
        try:
            done = apply_item(api, item, owner, targets, keep_ids, cutoff)
            result[item[0] + ('_deleted' if done else '_skipped')] += 1
        except Exception:
            # API/Git 失敗不打印私有名稱或回應；停止後續寫入。
            result['failed'] += 1
            break
    print('CLEANUP_RESULT branches_deleted={} runs_deleted={} branches_skipped={} runs_skipped={} failed={} not_attempted={}'.format(
        result['branch_deleted'], result['run_deleted'], result['branch_skipped'],
        result['run_skipped'], result['failed'], len(plan)-sum(result.values())), flush=True)
    return 1 if result['failed'] else 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        print('CLEANUP_FAILED: configuration or incomplete inventory; no cleanup started', flush=True)
        raise SystemExit(1)
