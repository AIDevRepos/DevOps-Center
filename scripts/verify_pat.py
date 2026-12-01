#!/usr/bin/env python3
"""Verify private access without printing private repository data or credentials."""
import datetime
import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from upstream_sync import repository_url, remote_branch_sha


def main():
    token = os.environ.get('GH_SYNC_TOKEN', '')
    owner = os.environ.get('GITHUB_REPOSITORY_OWNER', '')
    if not token or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', owner):
        print('PAT_AUTH=MISSING')
        return 1

    def get(path):
        req = urllib.request.Request(
            'https://api.github.com/' + path,
            headers={'Authorization': 'Bearer ' + token,
                     'Accept': 'application/vnd.github+json',
                     'X-GitHub-Api-Version': '2022-11-28',
                     'User-Agent': 'devops-authorization-probe'})
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, None
        except Exception:
            return 0, None

    def check(label, path, valid):
        status, payload = get(path)
        ok = status == 200 and valid(payload)
        print('{}={}'.format(label, 'READ_OK' if ok else 'HTTP_' + str(status)))
        return ok, payload

    org = 'orgs/' + owner
    private_ok, repos = check('PRIVATE_REPO_API', org + '/repos?type=private&per_page=1',
                             lambda rows: isinstance(rows, list) and bool(rows)
                             and isinstance(rows[0], dict) and rows[0].get('private') is True)
    git_ok = False
    if private_ok:
        entry = repos[0]
        repo = entry.get('full_name', '')
        branch = entry.get('default_branch', '')
        if (re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo)
                and repo.split('/')[0].lower() == owner.lower()
                and isinstance(branch, str) and branch and not branch.startswith('-')):
            try:
                os.environ['SYNC_TARGET_URL'] = repository_url(repo)
                with tempfile.TemporaryDirectory() as directory:
                    git_ok = bool(remote_branch_sha(Path(directory), repository_url(repo),
                                                    'refs/heads/' + branch))
            except Exception:
                pass
            finally:
                os.environ.pop('SYNC_TARGET_URL', None)
    print('PRIVATE_GIT_READ=' + ('READ_OK' if git_ok else 'UNVERIFIED'))
    date = datetime.datetime.now(datetime.timezone.utc)
    billing_ok, _ = check('BILLING_READ',
                          'organizations/{}/settings/billing/usage/summary?year={}&month={}'.format(
                              owner, date.year, date.month),
                          lambda x: isinstance(x, dict) and isinstance(x.get('usageItems'), list))
    runners_ok, _ = check('RUNNER_INVENTORY_READ', org + '/actions/runners?per_page=1',
                          lambda x: isinstance(x, dict) and isinstance(x.get('runners'), list))
    vars_ok, _ = check('ORG_VARIABLES_READ', org + '/actions/variables?per_page=1',
                       lambda x: isinstance(x, dict) and isinstance(x.get('variables'), list))
    status, current = get(org + '/actions/variables/CI_ROUTER_BOOTSTRAP')
    print('ROUTE_VARIABLE=' + ('PRESENT' if status == 200 and isinstance(current, dict)
                               else 'HTTP_' + str(status)))
    print('WRITE_PERMISSION=NOT_TESTED')
    return 0 if all((private_ok, git_ok, billing_ok, runners_ok, vars_ok)) else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        print('PAT_AUTH_PROBE_FAILED')
        raise SystemExit(1)
