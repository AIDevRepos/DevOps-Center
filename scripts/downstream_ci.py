#!/usr/bin/env python3
"""下游 CI 驗收：依確切事件身分唯讀查詢，公開輸出僅序號及分類。"""
import argparse
import concurrent.futures
import collections
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from weekly_cleanup import CleanupApi
from upstream_sync import validate

TERMINAL = {'SUCCESS', 'ALREADY_INTEGRATED', 'FAILED', 'CANCELLED', 'SUPERSEDED',
            'UNVERIFIED', 'NOT_APPLICABLE', 'NO_CHANGE', 'DRY_RUN', 'HANDOFF_FAILED'}
GOOD = {'SUCCESS', 'ALREADY_INTEGRATED', 'NOT_APPLICABLE', 'NO_CHANGE', 'DRY_RUN'}
SHA = re.compile(r'[a-f0-9]{40}')


def title(payload):
    run = payload['run']
    return 'sync {} {}/{} {} {} {} {}'.format(
        run['repository'], run['id'], run['attempt'], payload['tracking_sha'],
        payload['owner_sha'], payload['source_sha'], payload['sync_workflow_sha'])


def instant(value):
    result = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('invalid time')
    return result


def validate_receipt(row, cfg):
    if row['repository'] != cfg['repository'] or row['kind'] not in ('none', 'push', 'dispatch'):
        raise ValueError('receipt scope')
    if row['kind'] == 'none' or not row['verified']:
        return
    if row['kind'] == 'dispatch' and not row.get('accepted'):
        return
    if not SHA.fullmatch(row['head_sha']) or row['branch'] != 'main':
        raise ValueError('receipt head')
    instant(row['started'])
    if row['kind'] == 'push':
        if cfg['mode'] != 'source-patch' or row['workflow'] != '.github/workflows/ci.yml':
            raise ValueError('push scope')
    else:
        p = row['payload']
        if (not cfg.get('afterSyncEvent') or row['workflow'] != '.github/workflows/localize-upstream.yml'
                or p['schema'] != 1 or p['tracking_branch'] != cfg['targetBranch']
                or p['source_repository'] != cfg['upstream']
                or p['owner_sha'] != row['head_sha']
                or any(not SHA.fullmatch(p[k]) for k in ('tracking_sha','owner_sha','source_sha','sync_workflow_sha'))
                or p['run'] != {'repository':os.environ.get('GITHUB_REPOSITORY',''),
                                'id':os.environ.get('GITHUB_RUN_ID',''),
                                'attempt':os.environ.get('GITHUB_RUN_ATTEMPT','')}):
            raise ValueError('dispatch scope')


def match_run(run, row):
    # 時間只是額外排除舊事件；必須同時核對 Workflow、事件、branch、完整 SHA。
    if (run.get('path') != row['workflow'] or run.get('head_branch') != row['branch']
            or run.get('head_sha') != row['head_sha']
            or run.get('event') != ('push' if row['kind'] == 'push' else 'repository_dispatch')
            or instant(run['created_at']) < instant(row['started']).replace(microsecond=0)):
        return False
    if row['kind'] == 'dispatch':
        return run.get('display_title') == title(row['payload'])
    return True


def terminal_run(api, prefix, run, row):
    if run['status'] != 'completed':
        return 'PENDING'
    conclusion = run.get('conclusion')
    if conclusion == 'cancelled':
        return 'CANCELLED'
    if conclusion in ('failure','timed_out','action_required','startup_failure','stale'):
        return 'FAILED'
    if conclusion != 'success':
        return 'UNVERIFIED'
    jobs = api.pages(prefix+'/actions/runs/'+str(run['id'])+'/attempts/'+str(run['run_attempt'])+'/jobs?per_page=100', 'jobs')
    if not jobs or any(j['status'] != 'completed' for j in jobs):
        return 'UNVERIFIED'
    if row['kind'] == 'push':
        # 不將全數略過的綠燈視為產品驗收；目前來源直接寫入專案的既有 build job。
        build = [j for j in jobs if j['name'] == 'build' and j['conclusion'] == 'success']
        if len(build) != 1:
            return 'UNVERIFIED'
        names = {s['name'] for s in build[0].get('steps', []) if s['conclusion'] == 'success'}
        return 'SUCCESS' if {'Build','Test','Format check'} <= names else 'UNVERIFIED'
    integrate = [j for j in jobs if j['name'] == 'integrate' and j['conclusion'] == 'success']
    if len(integrate) != 1:
        return 'UNVERIFIED'
    names = {s['name'] for s in integrate[0].get('steps', []) if s['conclusion'] == 'success'}
    outcomes = {'Downstream receipt - published': 'SUCCESS',
                'Downstream receipt - already integrated': 'ALREADY_INTEGRATED',
                'Downstream receipt - superseded': 'SUPERSEDED'}
    matched = [outcome for name,outcome in outcomes.items() if name in names]
    if len(matched) != 1:
        return 'UNVERIFIED'
    if matched[0] == 'SUCCESS' and not {'Test the prepared candidate','Typecheck and build the prepared candidate',
            'Publish the tested commit or preserve a reproducible review'} <= names:
        return 'UNVERIFIED'
    return matched[0]


def observe(api, row):
    prefix = 'repos/'+row['repository']
    event = 'push' if row['kind'] == 'push' else 'repository_dispatch'
    # 查詢使用精確 workflow 檔名與 head SHA，分頁完整才採信。
    query = urllib.parse.urlencode({'event':event,'branch':row['branch'],
                                   'head_sha':row['head_sha'],'per_page':100})
    path = prefix+'/actions/workflows/'+row['workflow'].split('/')[-1]+'/runs?'+query
    runs = api.pages(path,'workflow_runs')
    matches = [r for r in runs if match_run(r,row)]
    if not matches:
        return 'NOT_FOUND'
    # 多個相同事件不能挑選其中的綠燈；須明確回報。
    if len(matches) != 1:
        return 'UNVERIFIED'
    return terminal_run(api,prefix,matches[0],row)


def initial(row, dry):
    if dry:
        return 'DRY_RUN'
    if row['kind'] == 'dispatch' and row['verified'] and not row.get('accepted'):
        return 'HANDOFF_FAILED'
    if row['source'] == 'FAILED' or (row['kind'] != 'none' and not row['verified']):
        return 'UNVERIFIED'
    if row['kind'] == 'none':
        return 'NO_CHANGE' if row['source'] == 'NO_CHANGE' else 'NOT_APPLICABLE'
    return 'PENDING'


def monitor(api, rows, dry, budget=1800, interval=30, clock=time.monotonic, sleep=time.sleep):
    states = {r['slot']:initial(r,dry) for r in rows}
    deadline = clock()+budget
    def poll(row):
        if clock() >= deadline:
            return row['slot'],states[row['slot']]
        try:
            return row['slot'],observe(api,row)
        except Exception:
            return row['slot'],'READ_ERROR'
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        while any(v not in TERMINAL for v in states.values()):
            pending=[row for row in rows if states[row['slot']] not in TERMINAL]
            for slot,value in pool.map(poll,pending):
                states[slot]=value
            if all(v in TERMINAL for v in states.values()) or clock() >= deadline:
                break
            sleep(min(interval,max(0,deadline-clock())))
    return {k:('UNVERIFIED' if v=='READ_ERROR' else v) for k,v in states.items()}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--receipt-file',type=Path,required=True)
    args=parser.parse_args()
    owner=os.environ['GITHUB_REPOSITORY_OWNER']
    data=json.loads(args.receipt_file.read_text(encoding='utf-8'))
    config=data['config'] if 'config' in data else json.loads(os.environ['UPSTREAM_CONFIG_JSON'])
    validate(config,owner)
    slots_by_id={config.get('registrySlots',{}).get(r['repository'],i):r for i,r in enumerate(config['repositories'],1)}
    rows=data['rows']
    if data['schema']!=1 or type(data['dry_run']) is not bool or not rows:
        raise ValueError('invalid receipt')
    slots=set()
    for row in rows:
        i=row['slot']
        if type(i) is not int or i not in slots_by_id or i in slots:
            raise ValueError('invalid slot')
        slots.add(i)
        validate_receipt(row,slots_by_id[i])
    states=monitor(CleanupApi(os.environ['GH_SYNC_TOKEN']),rows,data['dry_run'])
    counts=collections.Counter(states.values())
    lines=['## 下游 CI 驗收','','| 同步序號 | 來源結果 | 產品驗收 |','|---|---|---|']
    for row in rows:
        state=states[row['slot']]
        print('slot={} source={} downstream={}'.format(row['slot'],row['source'],state),flush=True)
        lines.append('| {} | {} | {} |'.format(row['slot'],row['source'],state))
    print('DOWNSTREAM_RESULT '+ ' '.join('{}={}'.format(k,v) for k,v in sorted(counts.items())),flush=True)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as s:
            s.write('\n'.join(lines)+'\n')
    return int(any(v not in GOOD for v in states.values()))


if __name__=='__main__':
    try:
        sys.exit(main())
    except Exception:
        print('DOWNSTREAM_UNVERIFIED: receipt or API unavailable',flush=True)
        sys.exit(1)
