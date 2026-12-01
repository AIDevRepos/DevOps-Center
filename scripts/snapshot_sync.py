"""Bounded, source-only upstream snapshots for private tracking branches."""
import json
from pathlib import Path


def sync_snapshot(workdir, row, dry_run, run, output, clone, SyncError,
                  private_url=None, upstream_url=None, fetch_depth=256):
    if (row.get('upstreamBranch') != 'main' or row.get('targetBranch') != 'upstream-track'
            or row.get('mode') != 'snapshot-track' or not private_url or not upstream_url):
        raise SyncError('Invalid snapshot configuration')

    present = run(workdir, 'ls-remote', '--exit-code', private_url,
                  'refs/heads/upstream-track', allow_failure=True)
    if present.returncode not in (0, 2):
        raise SyncError('Cannot determine existing upstream-track branch')
    initial = present.returncode == 2
    if initial:
        dest = clone(workdir, row['repository'], 'main', 'private')
        run(dest, 'checkout', '--orphan', 'upstream-track')
    else:
        dest = clone(workdir, row['repository'], 'upstream-track', 'private')
    state_path = dest / '.github' / 'upstream-sync-state.json'
    previous = None
    if not initial:
        if not state_path.is_file():
            raise SyncError('Missing pinned upstream snapshot state')
        state = json.loads(state_path.read_text(encoding='utf-8'))
        if (state.get('schema') != 1 or state.get('repository') != row['upstream']
                or state.get('branch') != 'main' or state.get('mode') != 'snapshot-track'
                or state.get('workflowPolicy') != 'exclude'
                or not isinstance(state.get('upstreamCommit'), str)
                or len(state['upstreamCommit']) != 40
                or any(ch not in '0123456789abcdef' for ch in state['upstreamCommit'])):
            raise SyncError('Invalid pinned upstream snapshot state')
        previous = state['upstreamCommit']

    run(dest, 'fetch', '--quiet', '--no-tags', '--depth', str(fetch_depth),
        upstream_url, 'refs/heads/main')
    current = output(dest, 'rev-parse', 'FETCH_HEAD')
    if previous == current:
        return 'no change', current[:12]
    if previous:
        ancestry = run(dest, 'merge-base', '--is-ancestor', previous, current,
                       allow_failure=True)
        if ancestry.returncode != 0:
            raise SyncError('Upstream history rewrite or change exceeds fetch depth; refusing update')

    # A deterministic, full source-tree snapshot is staged in the *private* tracking
    # branch, but 20k+ unrelated upstream commits are not rewritten on every run.
    run(dest, 'read-tree', '--reset', '-u', current)
    run(dest, 'rm', '-rq', '--cached', '--ignore-unmatch', '.github/workflows')
    if output(dest, 'ls-files', '--', '.github/workflows'):
        raise SyncError('Upstream workflow paths were not excluded')

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state = {'schema': 1, 'repository': row['upstream'], 'branch': 'main',
             'upstreamCommit': current, 'mode': 'snapshot-track',
             'workflowPolicy': 'exclude'}
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    run(dest, 'add', '--', '.github/upstream-sync-state.json')
    if dry_run:
        return ('dry-run: initial snapshot prepared' if initial
                else 'dry-run: new snapshot prepared'), current[:12]
    run(dest, 'config', 'user.name', 'github-actions[bot]')
    run(dest, 'config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com')
    run(dest, 'commit', '--quiet', '-m',
        'chore: track upstream source snapshot (exclude workflows)')
    run(dest, 'push', '--quiet', 'origin', 'HEAD:refs/heads/upstream-track')
    verified = output(dest, 'ls-remote', '--exit-code', 'origin', 'refs/heads/upstream-track').split()
    if verified != [output(dest, 'rev-parse', 'HEAD'), 'refs/heads/upstream-track']:
        raise SyncError('REMOTE_VERIFICATION_FAILED')
    return ('initialized upstream-track' if initial
            else 'updated upstream-track'), current[:12]
