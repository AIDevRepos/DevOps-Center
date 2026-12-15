"""唯讀選擇性版本來源，僅寫入核准的隔離追蹤分支；不執行上游程式。"""
import hashlib
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET

MODE = 'selective-release-track'
STATE = 'upstream-selection-state.json'
SHA = re.compile(r'[0-9a-f]{40}')
REPO = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
SEGMENT = re.compile(r'[A-Za-z0-9_.+@() -]+')
MAX_FILES = 10000
MAX_BLOB = 16 * 1024 * 1024
MAX_BYTES = 128 * 1024 * 1024
MAX_XML = 2 * 1024 * 1024


class SelectiveError(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise SelectiveError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=True).encode('ascii')).hexdigest()


def blob_sha(data):
    return hashlib.sha1(b'blob '+str(len(data)).encode('ascii')+b'\0'+data).hexdigest()


def safe_repo(name):
    return isinstance(name, str) and REPO.fullmatch(name) and all(p not in ('.','..') for p in name.split('/'))


def safe_path(path):
    if not isinstance(path, str) or not path or len(path) > 700:
        return False
    parts = path.split('/')
    lower = [p.lower() for p in parts]
    return (all(SEGMENT.fullmatch(p) and p not in ('.','..') and not p.endswith(('.', ' '))
                for p in parts) and '.git' not in lower
            and not any(a=='.github' and b=='workflows' for a,b in zip(lower,lower[1:])))


def paths_ok(paths):
    require(isinstance(paths,list) and 0<len(paths)<=256, 'SELECTIVE_CONFIG')
    require(all(isinstance(p,str) and safe_path(p[:-1] if p.endswith('/') else p)
                for p in paths), 'SELECTIVE_CONFIG')
    require(len(set(paths))==len(paths), 'SELECTIVE_CONFIG')
    for i,p in enumerate(paths):
        for q in paths[i+1:]:
            require(p.rstrip('/')!=q.rstrip('/') and not
                    (p.endswith('/') and q.startswith(p)) and not
                    (q.endswith('/') and p.startswith(q)), 'SELECTIVE_CONFIG')


def tag_version(tag, policy):
    m=re.fullmatch(re.escape(policy['tagPrefix']+policy['series']+'.')+r'(0|[1-9][0-9]{0,8})',tag)
    return int(m[1]) if m else None


def validate_selective(row):
    require(row.get('mode')==MODE and row.get('targetBranch')=='upstream-track'
            and row.get('provider','github')=='github' and row.get('upstreamBranch') is None
            and row.get('afterSyncEvent') is None and safe_repo(row.get('repository'))
            and safe_repo(row.get('upstream')) and row['repository'].lower()!=row['upstream'].lower(),
            'SELECTIVE_CONFIG')
    p=row.get('releasePolicy')
    require(isinstance(p,dict) and set(p)=={'refType','tagPrefix','series','baselineTag','baselineSha'},
            'SELECTIVE_CONFIG')
    require(p['refType'] in ('stable-tags','github-releases')
            and all(isinstance(p[k],str) for k in p)
            and re.fullmatch(r'[A-Za-z0-9_-]{0,24}',p['tagPrefix'])
            and re.fullmatch(r'(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})',p['series'])
            and SHA.fullmatch(p['baselineSha']) and tag_version(p['baselineTag'],p) is not None,
            'SELECTIVE_CONFIG')
    sel=row.get('selection')
    require(isinstance(sel,dict) and set(sel)=={'paths','dependencies'},'SELECTIVE_CONFIG')
    paths_ok(sel['paths'])
    deps=sel['dependencies']
    require(isinstance(deps,list) and len(deps)<=8,'SELECTIVE_CONFIG')
    ids={'primary'}
    for dep in deps:
        require(isinstance(dep,dict) and set(dep)=={'id','repository','pin','paths'},'SELECTIVE_CONFIG')
        require(isinstance(dep['id'],str) and re.fullmatch(r'[a-z][a-z0-9-]{0,31}',dep['id'])
                and dep['id'] not in ids and safe_repo(dep['repository'])
                and dep['repository'].lower()!=row['repository'].lower(),'SELECTIVE_CONFIG')
        ids.add(dep['id'])
        paths_ok(dep['paths'])
        pin=dep['pin']
        require(isinstance(pin,dict) and set(pin)=={'manifestPath','dependencyNames','sourceMapping'},
                'SELECTIVE_CONFIG')
        names=pin['dependencyNames']
        require(isinstance(pin['manifestPath'],str) and pin['manifestPath'] in sel['paths']
                and not pin['manifestPath'].endswith('/')
                and isinstance(names,list) and 0<len(names)<=32
                and all(isinstance(n,str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,200}',n) for n in names)
                and len(set(names))==len(names)
                and (pin['sourceMapping'] is None or
                     isinstance(pin['sourceMapping'],str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',pin['sourceMapping'])),
                'SELECTIVE_CONFIG')


def parse_tags(raw, policy):
    direct, peeled = {}, {}
    for line in raw.splitlines():
        fields=line.split('\t')
        require(len(fields)==2 and SHA.fullmatch(fields[0]) and fields[1].startswith('refs/tags/'),
                'SELECTIVE_TAG_INVALID')
        sha,ref=fields
        tag=ref[len('refs/tags/'):]
        is_peeled=tag.endswith('^{}')
        if is_peeled:
            tag=tag[:-3]
        if tag_version(tag,policy) is None:
            continue
        into=peeled if is_peeled else direct
        require(tag not in into,'SELECTIVE_TAG_INVALID')
        into[tag]=sha
    require(set(peeled)<=set(direct),'SELECTIVE_TAG_INVALID')
    return {tag:peeled.get(tag,sha) for tag,sha in direct.items()}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise SelectiveError('SELECTIVE_RELEASE_READ_FAILED')


def github_releases(repo):
    """只列正式 GitHub Releases；不將草稿、預覽或其他系列當正式版本。"""
    opener=urllib.request.build_opener(NoRedirect())
    seen=set()
    tags=set()
    for page in range(1,101):
        url='https://api.github.com/repos/'+repo+'/releases?per_page=100&page='+str(page)
        headers={'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28',
                 'User-Agent':'devops-selective-tracker'}
        # 既有 token 只用於 GitHub API，不送往來源 Git remote 或 redirect。
        token=os.environ.get('GH_SYNC_TOKEN')
        if token:
            headers['Authorization']='Bearer '+token
        with opener.open(urllib.request.Request(url,headers=headers),timeout=30) as response:
            data=response.read(16*1024*1024+1)
        require(len(data)<=16*1024*1024,'SELECTIVE_RELEASE_READ_FAILED')
        rows=json.loads(data)
        require(isinstance(rows,list) and len(rows)<=100,'SELECTIVE_RELEASE_READ_FAILED')
        for row in rows:
            require(type(row['id']) is int and row['id'] not in seen
                    and isinstance(row['tag_name'],str)
                    and type(row['draft']) is bool and type(row['prerelease']) is bool,
                    'SELECTIVE_RELEASE_READ_FAILED')
            seen.add(row['id'])
            if not row['draft'] and not row['prerelease'] and row.get('published_at'):
                tags.add(row['tag_name'])
        if len(rows)<100:
            return tags
    raise SelectiveError('SELECTIVE_RELEASE_READ_FAILED')


def choose_tag(tags,policy,old=None,released=None):
    baseline=policy['baselineTag']
    require(tags.get(baseline)==policy['baselineSha'],'SELECTIVE_BASELINE_CHANGED')
    allowed=set(tags) if released is None else set(tags)&released
    require(baseline in allowed,'SELECTIVE_BASELINE_CHANGED')
    floor=tag_version(baseline,policy)
    if old:
        tag=old['releaseTag']
        require(tag in allowed and tags[tag]==old['releaseSha']
                and tag_version(tag,policy) is not None,'SELECTIVE_TAG_CHANGED')
        floor=max(floor,tag_version(tag,policy))
    choices=[t for t in allowed if tag_version(t,policy) is not None and tag_version(t,policy)>=floor]
    require(bool(choices),'SELECTIVE_TAG_INVALID')
    tag=max(choices,key=lambda t:tag_version(t,policy))
    return tag,tags[tag]


def mapped_pin(data,dep):
    require(len(data)<=MAX_XML and b'<!DOCTYPE' not in data.upper()
            and b'<!ENTITY' not in data.upper(),'SELECTIVE_PIN_INVALID')
    try:
        root=ET.fromstring(data)
    except ET.ParseError:
        raise SelectiveError('SELECTIVE_PIN_INVALID') from None
    require(root.tag=='Dependencies','SELECTIVE_PIN_INVALID')
    pins=set()
    for name in dep['pin']['dependencyNames']:
        found=[n for n in root.iter('Dependency') if n.get('Name')==name]
        require(len(found)==1,'SELECTIVE_PIN_INVALID')
        n=found[0]
        uris=n.findall('Uri')
        shas=n.findall('Sha')
        require(len(uris)==len(shas)==1 and uris[0].text and shas[0].text
                and uris[0].text.strip().lower()==('https://github.com/'+dep['repository']).lower()
                and SHA.fullmatch(shas[0].text.strip()),'SELECTIVE_PIN_INVALID')
        pins.add(shas[0].text.strip())
    require(len(pins)==1,'SELECTIVE_PIN_INVALID')
    sha=next(iter(pins))
    mapping=dep['pin']['sourceMapping']
    if mapping is not None:
        matches=[n for n in root.findall('Source') if n.get('Mapping')==mapping]
        require(len(matches)==1 and (matches[0].get('Uri') or '').lower()==
                ('https://github.com/'+dep['repository']).lower()
                and matches[0].get('Sha')==sha,'SELECTIVE_PIN_INVALID')
    return sha


def selected_entries(run,repo,sha,paths):
    # 不 checkout、不執行任何來源；只讀核准的 Git tree 範圍。
    data=run(repo,'ls-tree','-r','-z','--full-tree',sha,'--',
             *[p.rstrip('/') for p in paths],binary=True).stdout
    entries={}
    for line in data.split(b'\0'):
        if not line:
            continue
        try:
            meta,path=line.split(b'\t',1)
            mode,kind,blob=meta.decode('ascii').split()
            path=path.decode('utf-8')
        except (ValueError,UnicodeError):
            raise SelectiveError('SELECTIVE_TREE_INVALID') from None
        require(safe_path(path) and mode in ('100644','100755') and kind=='blob'
                and SHA.fullmatch(blob) and path not in entries,'SELECTIVE_TREE_INVALID')
        require(any(path.startswith(p) if p.endswith('/') else path==p for p in paths),
                'SELECTIVE_TREE_INVALID')
        entries[path]=(mode,blob)
    require(0<len(entries)<=MAX_FILES and all(any(
        path.startswith(p) if p.endswith('/') else path==p for path in entries)
        for p in paths),'SELECTIVE_SCOPE_MISSING')
    return entries


def batch_data(run,repo,entries,remaining):
    hashes=sorted({sha for _,sha in entries.values()})
    # 部分 clone 的 blob 以批次請求，避免完整下載巨大歷史或逐檔網路呼叫。
    for i in range(0,len(hashes),200):
        part=hashes[i:i+200]
        run(repo,'fetch','--quiet','--no-tags','--no-write-fetch-head',
            '--recurse-submodules=no','--filter=blob:none','--stdin','origin',
            stdin=('\n'.join(part)+'\n').encode('ascii'),binary=True)
    req=('\n'.join(hashes)+'\n').encode('ascii')
    sizes=run(repo,'cat-file','--batch-check',stdin=req,binary=True).stdout.splitlines()
    require(len(sizes)==len(hashes),'SELECTIVE_BLOB_INVALID')
    size_map={}
    for sha,line in zip(hashes,sizes):
        parts=line.decode('ascii').split()
        require(len(parts)==3 and parts[:2]==[sha,'blob'] and parts[2].isdigit(),
                'SELECTIVE_BLOB_INVALID')
        size_map[sha]=int(parts[2])
        require(size_map[sha]<=MAX_BLOB,'SELECTIVE_SCOPE_LIMIT')
    total=sum(size_map[sha] for _,sha in entries.values())
    require(total<=remaining,'SELECTIVE_SCOPE_LIMIT')
    raw=run(repo,'cat-file','--batch',stdin=req,binary=True).stdout
    data={}
    offset=0
    for sha in hashes:
        header='{} blob {}\n'.format(sha,size_map[sha]).encode('ascii')
        require(raw[offset:offset+len(header)]==header,'SELECTIVE_BLOB_INVALID')
        offset+=len(header)
        value=raw[offset:offset+size_map[sha]]
        offset+=size_map[sha]
        require(raw[offset:offset+1]==b'\n' and blob_sha(value)==sha,'SELECTIVE_BLOB_INVALID')
        offset+=1
        data[sha]=value
    require(offset==len(raw),'SELECTIVE_BLOB_INVALID')
    return data,total


def fetch_selected(workdir,alias,url,sha,paths,run,output,remaining):
    src=workdir/alias
    run(workdir,'init','--quiet','--bare',str(src))
    run(src,'remote','add','origin',url)
    run(src,'config','remote.origin.promisor','true')
    run(src,'config','remote.origin.partialclonefilter','blob:none')
    run(src,'fetch','--quiet','--depth=1','--filter=blob:none','--no-tags',
        '--recurse-submodules=no','origin',sha)
    require(output(src,'rev-parse','FETCH_HEAD^{commit}')==sha,'SELECTIVE_SOURCE_MOVED')
    entries=selected_entries(run,src,sha,paths)
    data,total=batch_data(run,src,entries,remaining)
    return entries,data,total


def state_identity(row):
    return {'repository':row['upstream'],'releasePolicy':row['releasePolicy'],'mode':MODE}


def old_state(dest,old,row,run,output):
    try:
        raw=run(dest,'cat-file','blob',old+':'+STATE,binary=True).stdout
        state=json.loads(raw)
        require(state['schema']==1 and state['identity']==state_identity(row)
                and isinstance(state['files'],list) and len(state['files'])<=MAX_FILES
                and SHA.fullmatch(state['releaseSha'])
                and tag_version(state['releaseTag'],row['releasePolicy']) is not None,
                'SELECTIVE_BASELINE_REVIEW')
        wanted={STATE:('100644',blob_sha(raw))}
        for f in state['files']:
            name=f['targetPath']
            require(safe_path(name) and name.startswith('sources/') and name not in wanted
                    and f['mode'] in ('100644','100755') and SHA.fullmatch(f['blobSha']),
                    'SELECTIVE_BASELINE_REVIEW')
            wanted[name]=(f['mode'],f['blobSha'])
        actual={}
        tree=run(dest,'ls-tree','-r','-z','--full-tree',old,binary=True).stdout
        for line in tree.split(b'\0'):
            if not line:
                continue
            meta,path=line.split(b'\t',1)
            mode,kind,sha=meta.decode('ascii').split()
            require(kind=='blob','SELECTIVE_BASELINE_REVIEW')
            actual[path.decode('utf-8')]=(mode,sha)
        require(actual==wanted,'SELECTIVE_BASELINE_REVIEW')
        return state
    except Exception:
        raise SelectiveError('SELECTIVE_BASELINE_REVIEW') from None


def sync_selective(workdir,row,dry_run,run,output,remote_branch_sha,repository_url,
                   release_reader=github_releases):
    validate_selective(row)
    target='refs/heads/'+row['targetBranch']
    url=repository_url(row['repository'])
    source=repository_url(row['upstream'])
    dest=workdir/'target.git'
    run(workdir,'init','--quiet','--bare',str(dest))
    run(dest,'remote','add','origin',url)
    old=remote_branch_sha(dest,'origin',target)
    previous=None
    if old:
        run(dest,'fetch','--quiet','--no-tags','origin',target+':'+target)
        require(output(dest,'rev-parse',target)==old,'SELECTIVE_TARGET_MOVED')
        previous=old_state(dest,old,row,run,output)
    policy=row['releasePolicy']
    def tags():
        return parse_tags(output(workdir,'ls-remote','--tags',source,
                                 'refs/tags/'+policy['tagPrefix']+policy['series']+'.*'),policy)
    initial_tags=tags()
    released=release_reader(row['upstream']) if policy['refType']=='github-releases' else None
    tag,sha=choose_tag(initial_tags,policy,previous,released)
    def verify_refs():
        current=tags()
        require(current.get(policy['baselineTag'])==policy['baselineSha'] and current.get(tag)==sha
                and (not previous or current.get(previous['releaseTag'])==previous['releaseSha']),
                'SELECTIVE_TAG_CHANGED')
        if policy['refType']=='github-releases':
            confirmed=release_reader(row['upstream'])
            require({policy['baselineTag'],tag}<=confirmed and
                    (not previous or previous['releaseTag'] in confirmed),'SELECTIVE_TAG_CHANGED')
        require(remote_branch_sha(dest,'origin',target)==old,'SELECTIVE_TARGET_MOVED')
    remaining=MAX_BYTES
    files=[]
    pins=[]
    index=[]
    primary={}
    def capture(alias,name,commit,paths):
        nonlocal remaining
        entries,data,total=fetch_selected(workdir,alias,repository_url(name),commit,paths,run,output,remaining)
        remaining-=total
        require(len(files)+len(entries)<=MAX_FILES,'SELECTIVE_SCOPE_LIMIT')
        pins.append({'id':alias,'repository':name,'commit':commit})
        for path,(mode,blob) in sorted(entries.items()):
            value=data[blob]
            out='sources/'+alias+'/'+path
            stored=run(dest,'hash-object','-w','--stdin',stdin=value,binary=True).stdout.decode('ascii').strip()
            require(stored==blob,'SELECTIVE_BLOB_INVALID')
            index.append('{} {}\t{}\0'.format(mode,blob,out))
            files.append({'targetPath':out,'sourcePath':path,'sourceId':alias,'mode':mode,
                          'blobSha':blob,'sha256':hashlib.sha256(value).hexdigest(),'bytes':len(value)})
            if alias=='primary':
                primary[path]=value
    capture('primary',row['upstream'],sha,row['selection']['paths'])
    for dep in row['selection']['dependencies']:
        pin=mapped_pin(primary[dep['pin']['manifestPath']],dep)
        capture(dep['id'],dep['repository'],pin,dep['paths'])
    state={'schema':1,'identity':state_identity(row),'releaseTag':tag,'releaseSha':sha,
           'selectionSha256':digest(row['selection']),'sources':pins,
           'files':sorted(files,key=lambda f:f['targetPath'])}
    # 同一版及同一選擇範圍為 no change；來源與選擇變更在 Git diff 保留。
    if previous==state:
        verify_refs()
        return 'no change',sha[:12]
    raw=(json.dumps(state,sort_keys=True,indent=2,ensure_ascii=True)+'\n').encode('ascii')
    stored=run(dest,'hash-object','-w','--stdin',stdin=raw,binary=True).stdout.decode('ascii').strip()
    require(stored==blob_sha(raw),'SELECTIVE_BLOB_INVALID')
    index.append('100644 {}\t{}\0'.format(stored,STATE))
    run(dest,'read-tree','--empty')
    run(dest,'update-index','-z','--index-info',stdin=''.join(index).encode('utf-8'),binary=True)
    tree=output(dest,'write-tree')
    require(SHA.fullmatch(tree),'SELECTIVE_TREE_INVALID')
    verify_refs()
    if dry_run:
        return 'dry-run: selective release prepared',sha[:12]
    run(dest,'config','user.name','github-actions[bot]')
    run(dest,'config','user.email','41898282+github-actions[bot]@users.noreply.github.com')
    args=['commit-tree',tree]
    if old:
        args+=['-p',old]
    args+=['-m','chore: track selected release '+tag]
    commit=output(dest,*args)
    require(SHA.fullmatch(commit),'SELECTIVE_TREE_INVALID')
    # 明確父節點 + exact lease：僅允許從本次讀到的舊 tip 接續，或初建不存在的 ref。
    require(output(dest,'rev-list','--parents','-n','1',commit).split()==
            ([commit,old] if old else [commit]),'SELECTIVE_TARGET_MOVED')
    run(dest,'push','--quiet','--force-with-lease='+target+':'+(old or ''),'origin',commit+':'+target)
    require(remote_branch_sha(dest,'origin',target)==commit,'REMOTE_VERIFICATION_FAILED')
    return ('updated ' if old else 'initialized ')+row['targetBranch'],sha[:12]
