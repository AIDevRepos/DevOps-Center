"""私有專案登錄／中央索引。公開日誌僅輸出數量，不輸出私有資料。"""
import argparse
import base64
import concurrent.futures
import datetime as dt
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

INDEX_HOST_KEY='e1d9d465f5d0e32d7eb714001ec797e55b4d0d503bbf739d49cc8c2898d8be3f'
INDEX_BRANCH='upstream-registry-state'
INDEX_PATH='registry.json'
MANIFEST='.github/upstream-sync.json'
MAX=900000
SHA=re.compile(r'[0-9a-f]{40}')
NAME=re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
ROW_FIELDS={'repository','upstream','upstreamBranch','targetBranch','mode','frequency',
            'provider','afterSyncEvent','releasePolicy','selection'}
WORKERS=4


def check(condition):
    if not condition:
        raise ValueError('REGISTRY_INVALID')


def normalized(row):
    return dict({'provider':'github','frequency':'weekly'},**row)


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode('ascii')


def blob_sha(raw):
    return hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()


class Client:
    def __init__(self,token,owner):
        from maintenance_audit import Api,NoRedirect
        self.token=token
        self.owner=owner
        self.api=Api(token)
        self.opener=urllib.request.build_opener(NoRedirect())
        self._inventory=None

    def get(self,path,etag=None,method='GET',data=None):
        headers={'Authorization':'Bearer '+self.token,'Accept':'application/vnd.github+json',
                 'X-GitHub-Api-Version':'2022-11-28','User-Agent':'devops-upstream-registry'}
        if etag:
            headers['If-None-Match']=etag
        if data is not None:
            headers['Content-Type']='application/json'
        req=urllib.request.Request('https://api.github.com/'+path,headers=headers,
                                   method=method,data=canonical(data) if data is not None else None)
        try:
            with self.opener.open(req,timeout=30) as response:
                raw=response.read(3*MAX+1)
                check(len(raw)<=3*MAX)
                return response.status,json.loads(raw),response.headers.get('ETag')
        except urllib.error.HTTPError as e:
            if e.code in (304,404) and method=='GET':
                return e.code,None,None
            raise

    def repository(self,name):
        code,data,_=self.get('repos/'+name)
        check(code==200 and data['full_name'].lower()==name.lower()
              and data['owner']['login'].lower()==self.owner.lower())
        return data

    def inventory(self):
        if self._inventory is None:
            self._inventory=self.api.pages('orgs/'+self.owner+'/repos?type=all&per_page=100')
            check(bool(self._inventory))
        return self._inventory

    def index_host(self):
        matches=[r['full_name'] for r in self.inventory() if hashlib.sha256(
            r['full_name'].lower().encode('ascii')).hexdigest()==INDEX_HOST_KEY]
        check(len(matches)==1)
        return matches[0]

    def content(self,repo,path,ref,etag=None):
        url='repos/'+repo+'/contents/'+path+'?'+urllib.parse.urlencode({'ref':ref})
        code,data,tag=self.get(url,etag)
        if code!=200:
            return code,None,None,tag
        check(data['type']=='file' and data['encoding']=='base64' and SHA.fullmatch(data['sha']))
        raw=base64.b64decode(''.join(data['content'].split()),validate=True)
        check(len(raw)<=MAX and len(raw)==data['size'] and blob_sha(raw)==data['sha'])
        return code,json.loads(raw),data['sha'],tag

    def index(self):
        repo=self.index_host()
        info=self.repository(repo)
        check(info['private'] and not info['archived'] and not info['disabled'])
        code,data,sha,_=self.content(repo,INDEX_PATH,INDEX_BRANCH)
        check(code==200 and isinstance(data,dict) and data.get('schema')==1
              and data.get('status') in ('bootstrap','ready'))
        return data,sha

    def write_index(self,data,previous_sha):
        repo=self.index_host()
        check(self.repository(repo)['private'])
        raw=canonical(data)+b'\n'
        check(len(raw)<=MAX)
        code,result,_=self.get('repos/'+repo+'/contents/'+INDEX_PATH,method='PUT',data={
            'message':'更新私有上游登錄索引 [skip ci]','branch':INDEX_BRANCH,
            'sha':previous_sha,'content':base64.b64encode(raw).decode('ascii')})
        check(code==200 and result['content']['sha']==blob_sha(raw))
        actual,sha=self.index()
        check(actual==data and sha==blob_sha(raw))


def legacy_config(index,owner,legacy_text):
    from upstream_sync import validate
    if index['status']=='bootstrap':
        check(bool(legacy_text))
        legacy=json.loads(legacy_text)
    else:
        check(index['owner']==owner)
        legacy=index['legacy']
    validate(legacy,owner)
    paused=legacy.get('pausedRepositories',[])
    check(isinstance(paused,list))
    seen={r['repository'].lower() for r in legacy['repositories']}
    check(len(seen)==len(legacy['repositories']))
    for row in paused:
        check(isinstance(row,dict) and NAME.fullmatch(row['repository'])
              and row['repository'].split('/')[0]==owner and row['repository'].lower() not in seen
              and row['targetBranch'] in ('main','upstream','upstream-track'))
        seen.add(row['repository'].lower())
    return legacy


def parse_manifest(value,name,legacy,owner):
    from upstream_sync import validate
    check(isinstance(value,dict) and set(value)=={'schema','enabled','sync'}
          and value['schema']==1 and type(value['enabled']) is bool)
    row=value['sync']
    check(isinstance(row,dict) and set(row)<=ROW_FIELDS and row.get('repository')==name)
    validate({'schema':1,'owner':owner,'repositories':[row]},owner)
    old=next((r for r in legacy['repositories'] if r['repository'].lower()==name.lower()),None)
    # 既有直接產品寫入與事件契約必須維持已核准身分；新契約需先由中央實作資格驗證。
    if row['mode']=='source-patch' or row.get('afterSyncEvent'):
        check(old is not None and all(normalized(row).get(k)==normalized(old).get(k)
              for k in ROW_FIELDS if k!='frequency'))
    return {'schema':1,'enabled':value['enabled'],'sync':normalized(row)}


def active_repo(repo,owner):
    check(NAME.fullmatch(repo['full_name']) and repo['full_name'].split('/')[0]==owner
          and type(repo['id']) is int)
    return bool(repo['private'] and not repo['archived'] and not repo['disabled']
                and not repo.get('fork',False))


def read_project(client,repo,cached,legacy,owner):
    name=repo['full_name']
    check(active_repo(repo,owner))
    branch=repo['default_branch']
    check(isinstance(branch,str) and branch)
    cache_ok=cached and cached.get('id')==repo['id'] and cached.get('branch')==branch
    code,value,sha,etag=client.content(name,MANIFEST,branch,cached.get('etag') if cache_ok else None)
    if code==304:
        check(cache_ok and cached.get('blob') and cached.get('manifest'))
        value=cached['manifest']
        sha=cached['blob']
        etag=cached['etag']
    elif code==404:
        # Repo 仍須存在且是可讀私有預設分支；不把失權當成新的登錄。
        fresh=client.repository(name)
        check(active_repo(fresh,owner) and fresh['id']==repo['id'] and fresh['default_branch']==branch)
        return {'id':repo['id'],'branch':branch,'blob':None,'etag':None,'manifest':None}
    else:
        check(code==200)
    manifest=parse_manifest(value,name,legacy,owner)
    if manifest['sync']['targetBranch']==branch:
        check(manifest['sync']['mode']=='source-patch' and branch=='main')
    return {'id':repo['id'],'branch':branch,'blob':sha,'etag':etag,'manifest':manifest}


def discover(client,index,legacy,owner):
    prior=index.get('cache',{}) if index['status']=='ready' else {}
    slots=dict(index.get('slots',{})) if index['status']=='ready' else {
        r['repository']:i for i,r in enumerate(legacy['repositories'],1)}
    check(all(type(v) is int and v>0 for v in slots.values()) and len(set(slots.values()))==len(slots))
    migrated=set(index.get('migrated',[]))
    paused={r['repository'].lower() for r in legacy.get('pausedRepositories',[])}
    inventory=client.inventory()
    repos=[r for r in inventory if active_repo(r,owner)]
    names=[r['full_name'] for r in repos]
    check(len(set(n.lower() for n in names))==len(names))
    # 每日只讀 manifest；存在的相同 ETag 使用快取，無設定不下載 Repo tree。
    def read(repo):
        return repo['full_name'],read_project(client,repo,prior.get(repo['full_name']),legacy,owner)
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        cache=dict(pool.map(read,repos))
    for old in legacy['repositories']:
        name=old['repository']
        entry=cache.get(name)
        if name not in migrated:
            # 首次遷移必須逐筆與真實 Secret 契約一致；缺項不會自動變成新 writer。
            check(entry is not None and entry['manifest'] is not None
                  and entry['manifest']['enabled']
                  and entry['manifest']['sync']==normalized(old))
            migrated.add(name)
    for name in sorted(cache,key=str.lower):
        m=cache[name]['manifest']
        if m and name.lower() not in paused and name not in slots:
            slots[name]=max(slots.values(),default=0)+1
    return {'schema':1,'status':'ready','owner':owner,'legacy':legacy,'cache':cache,
            'slots':slots,'migrated':sorted(migrated),
            'scannedAt':dt.datetime.now(dt.timezone.utc).isoformat()}


def config_from_index(index):
    owner=index['owner']
    legacy=index['legacy']
    paused=list(legacy.get('pausedRepositories',[]))
    paused_names={r['repository'].lower() for r in paused}
    rows=[]
    slots={}
    for name,slot in sorted(index['slots'].items(),key=lambda x:x[1]):
        entry=index['cache'].get(name)
        if not entry or name.lower() in paused_names:
            continue
        manifest=entry['manifest']
        if manifest and manifest['enabled']:
            rows.append(manifest['sync'])
            slots[name]=slot
    return {'schema':1,'owner':owner,'repositories':rows,'pausedRepositories':paused,
            'registrySlots':slots}


def resolve(owner,token,legacy_text='',refresh=False):
    client=Client(token,owner)
    index,_=client.index()
    legacy=legacy_config(index,owner,legacy_text)
    if index['status']=='bootstrap':
        # 切換前舊設定仍是正式 writer；無有效索引時不啟用新項目。
        return legacy
    if refresh:
        index=discover(client,index,legacy,owner)
    else:
        # 不掃全組織。只重查已索引的登錄，確認刪除、暫停、可見性及設定更新。
        prior=index['cache']
        def reread(name):
            entry=prior.get(name)
            if not entry or not entry['manifest']:
                return name,entry
            repo=client.repository(name)
            if not active_repo(repo,owner) or repo['id']!=entry['id']:
                return name,None
            return name,read_project(client,repo,entry,legacy,owner)
        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            checked=dict(pool.map(reread,index['slots']))
        index=dict(index,cache={**prior,**checked})
    return config_from_index(index)


def load_config(owner,token,refresh=False):
    text=os.environ.get('UPSTREAM_CONFIG_JSON','')
    if os.environ.get('UPSTREAM_REGISTRY')=='1':
        return resolve(owner,token,text,refresh)
    return json.loads(text)


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--apply',action='store_true')
    args=p.parse_args()
    owner=os.environ['GITHUB_REPOSITORY_OWNER']
    client=Client(os.environ['GH_SYNC_TOKEN'],owner)
    index,sha=client.index()
    legacy=legacy_config(index,owner,os.environ.get('UPSTREAM_CONFIG_JSON',''))
    result=discover(client,index,legacy,owner)
    cfg=config_from_index(result)
    from upstream_sync import validate
    validate(cfg,owner)
    if args.apply:
        client.write_index(result,sha)
    print('REGISTRY_RESULT repos={} registered={} paused={} migrated={} apply={} verified=true'.format(
        len(result['cache']),len(cfg['repositories']),len(cfg['pausedRepositories']),len(result['migrated']),args.apply),flush=True)


if __name__=='__main__':
    try:
        main()
    except Exception:
        print('REGISTRY_FAILED: private configuration, inventory or index verification failed',flush=True)
        raise SystemExit(1)
