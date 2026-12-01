#!/usr/bin/env python3
"""組織預設分支 CI Artifact 引用稽核，不修改 Repo，不輸出私有路徑。"""
import base64
import os
import re
import urllib.parse
from weekly_cleanup import CleanupApi, repo_name

PATTERN = re.compile(r'(?:actions/(?:(?:upload|download)-artifact|upload-pages-artifact|deploy-pages)(?:@|\b)|@actions/artifact\b)', re.I)

def workflow_file(path):
    return bool(re.fullmatch(r'\.github/workflows/[^/]+\.ya?ml', path, re.I)
                or re.search(r'(?:^|/)action\.ya?ml$', path, re.I))

def references_artifacts(content):
    return any(PATTERN.search(line) for line in content.splitlines()
               if not line.lstrip().startswith('#'))

def audit(api, owner):
    repos = api.pages('orgs/'+owner+'/repos?type=all&per_page=100')
    if not repos:
        raise ValueError('NO_REPOS')
    files = violations = 0
    for repo in repos:
        prefix = 'repos/' + repo_name(repo, owner)
        ref = urllib.parse.quote(repo['default_branch'], safe='')
        tree = api.get(prefix + '/git/trees/' + ref + '?recursive=1')
        if tree.get('truncated') is not False or not isinstance(tree.get('tree'), list):
            raise ValueError('TREE_INCOMPLETE')
        for entry in tree['tree']:
            if entry.get('type') != 'blob' or not workflow_file(entry['path']):
                continue
            sha = entry['sha']
            if not re.fullmatch(r'[0-9a-f]{40}', sha):
                raise ValueError('BLOB_INVALID')
            blob = api.get(prefix + '/git/blobs/' + sha)
            if blob.get('encoding') != 'base64' or blob.get('sha') != sha:
                raise ValueError('BLOB_INVALID')
            content = base64.b64decode(blob['content']).decode('utf-8-sig')
            files += 1
            violations += int(references_artifacts(content))
    print('CI_ARTIFACT_AUDIT repos={} files={} violations={}'.format(len(repos),files,violations), flush=True)
    return int(violations != 0)

if __name__ == '__main__':
    try:
        owner = os.environ.get('GITHUB_REPOSITORY_OWNER','')
        token = os.environ.get('GH_SYNC_TOKEN','')
        if not token or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}',owner):
            raise ValueError('CONFIG_MISSING')
        raise SystemExit(audit(CleanupApi(token),owner))
    except Exception:
        print('CI_ARTIFACT_AUDIT_INCOMPLETE',flush=True)
        raise SystemExit(1)
