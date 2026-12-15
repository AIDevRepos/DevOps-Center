#!/usr/bin/env python3
"""組織維護盤點：僅 GET，不提供刪除功能。公開日誌僅輸出彙總數字。"""
import argparse
import collections
import json
import os
import re
import urllib.parse
import urllib.request
from upstream_sync import validate

RESERVED = frozenset(('main', 'master', 'net48', 'develop', 'development',
                      'production', 'ci-runner-state', 'wpfui-source-archives',
                      'upstream', 'upstream-track', 'upstream-registry-state'))


def ref_in_repo(side, repo, branch):
    return (isinstance(side, dict) and side.get('ref') == branch
            and (side.get('repo') or {}).get('full_name', '').lower() == repo.lower())


def protected_targets(config, owner):
    validate(config, owner)
    result = collections.defaultdict(set)
    for key in ('repositories', 'pausedRepositories'):
        rows = config.get(key, [])
        if not isinstance(rows, list):
            raise ValueError('CONFIG_INVALID')
        for row in rows:
            repo, branch = row['repository'], row['targetBranch']
            if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo) or repo.split('/')[0] != owner or not isinstance(branch, str) or not branch:
                raise ValueError('CONFIG_INVALID')
            result[repo.lower()].add(branch)
    return result


def branch_category(repo, branch, prs, targets):
    name, sha = branch['name'], branch['commit']['sha']
    full = repo['full_name']
    if (repo.get('archived') or repo.get('disabled') or branch['protected']
            or name == repo['default_branch'] or name.lower() in RESERVED
            or name in targets.get(full.lower(), ())):
        return 'KEEP'
    if any(p['state'] == 'open' and
           (ref_in_repo(p['head'], full, name) or ref_in_repo(p['base'], full, name))
           for p in prs):
        return 'OPEN'
    related = [p for p in prs if ref_in_repo(p['head'], full, name)]
    if any(not p.get('merged_at') for p in related):
        return 'REVIEW'
    if any(p['state'] == 'closed' and p.get('merged_at') and p['head']['sha'] == sha
           for p in related):
        return 'ELIGIBLE'
    return 'REVIEW'


def run_inventory(runs):
    """只盤點；保留每個 Workflow 最新一次、最近成功一次及所有非完成 Run。
    不推定保存天數或個別驗證紀錄已可刪除。"""
    groups = collections.defaultdict(list)
    for run in runs:
        groups[run['workflow_id']].append(run)
    counts = collections.Counter()
    for group in groups.values():
        ordered = sorted(group, key=lambda r: (r['created_at'], r['id']), reverse=True)
        keep = {ordered[0]['id']}
        latest_success = next((r for r in ordered if r['status'] == 'completed'
                               and r['conclusion'] == 'success'), None)
        if latest_success:
            keep.add(latest_success['id'])
        else:
            # 沒有成功證據的 Workflow，完整保留，供除錯。
            keep.update(r['id'] for r in ordered)
        for run in ordered:
            if run['status'] != 'completed':
                counts['ACTIVE'] += 1
            elif run['id'] in keep:
                counts['KEEP'] += 1
            else:
                counts['REVIEW'] += 1
    return counts


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('API_REDIRECT')


class Api:
    def __init__(self, token):
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect())

    def pages(self, path, key=None):
        url = 'https://api.github.com/' + path
        seen = set()
        rows = []
        expected = None
        while url:
            parsed = urllib.parse.urlsplit(url)
            if (parsed.scheme != 'https' or parsed.netloc != 'api.github.com'
                    or url in seen or len(seen) >= 1000):
                raise ValueError('API_PAGE_INVALID')
            seen.add(url)
            req = urllib.request.Request(url, method='GET', headers={
                'Authorization': 'Bearer ' + self.token,
                'Accept': 'application/vnd.github+json',
                'X-GitHub-Api-Version': '2022-11-28',
                'User-Agent': 'devops-maintenance-audit'})
            with self.opener.open(req, timeout=30) as response:
                payload = json.load(response)
                if key:
                    count = payload['total_count']
                    if expected is None:
                        expected = count
                    elif count != expected:
                        raise ValueError('API_COUNT_CHANGED')
                    page = payload[key]
                else:
                    page = payload
                if not isinstance(page, list):
                    raise ValueError('API_SHAPE')
                rows.extend(page)
                links = response.headers.get('Link', '')
                next_urls = re.findall(r'<([^>]+)>;\s*rel="next"', links)
                if len(next_urls) > 1:
                    raise ValueError('API_PAGE_INVALID')
                url = next_urls[0] if next_urls else None
        identities = [r.get('id', r.get('name')) for r in rows]
        if len(set(identities)) != len(rows) or None in identities:
            raise ValueError('API_DUPLICATE_OR_MISSING')
        if expected is not None and len(rows) != expected:
            raise ValueError('API_INCOMPLETE')
        return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--scope', choices=('branches', 'runs', 'all'), default='all')
    args = parser.parse_args()
    owner = os.environ.get('GITHUB_REPOSITORY_OWNER', '')
    token = os.environ.get('GH_TOKEN', '')
    if not token or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', owner):
        raise ValueError('CONFIG_MISSING')
    from upstream_registry import load_config
    targets = protected_targets(load_config(owner,token), owner)
    api = Api(token)
    repos = api.pages('orgs/{}/repos?type=all&per_page=100'.format(owner))
    if not repos:
        raise ValueError('NO_REPOS')
    branches, runs = collections.Counter(), collections.Counter()
    failed = 0
    for repo in repos:
        try:
            full = repo['full_name']
            if (not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', full)
                    or full.split('/')[0].lower() != owner.lower()):
                raise ValueError('REPO_SCOPE')
            prefix = 'repos/' + full
            if args.scope in ('branches', 'all'):
                bs = api.pages(prefix + '/branches?per_page=100')
                prs = api.pages(prefix + '/pulls?state=all&per_page=100')
                # 不先計入部分 Repo 結果；分類完整後才合併。
                branch_counts = collections.Counter(branch_category(repo, b, prs, targets) for b in bs)
            if args.scope in ('runs', 'all'):
                rs = api.pages(prefix + '/actions/runs?per_page=100', 'workflow_runs')
                run_counts = run_inventory(rs)
            if args.scope in ('branches', 'all'):
                branches.update(branch_counts)
            if args.scope in ('runs', 'all'):
                runs.update(run_counts)
        except Exception:
            failed += 1
    print('AUDIT_REPOS={} FAILED={} READ_ONLY=true'.format(len(repos), failed))
    if failed:
        print('AUDIT_INCOMPLETE: partial counts omitted')
        return 1
    if args.scope in ('branches', 'all'):
        print('BRANCH_AUDIT total={} keep={} open={} review={} eligible={}'.format(
            sum(branches.values()), branches['KEEP'], branches['OPEN'], branches['REVIEW'], branches['ELIGIBLE']))
    if args.scope in ('runs', 'all'):
        print('RUN_AUDIT total={} active={} keep={} review={}'.format(
            sum(runs.values()), runs['ACTIVE'], runs['KEEP'], runs['REVIEW']))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        print('AUDIT_FAILED: configuration or read error; no writes')
        raise SystemExit(1)
