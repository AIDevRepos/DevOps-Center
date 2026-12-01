# Deployment and operation

Status: independent public controller active. Product code and its CI remain project-owned and private.

## Controller responsibilities

| Workflow | Trigger | Execution |
|---|---|---|
| upstream-sync | Sunday 03:17 UTC; monthly day 1 01:17 UTC; manual | Public standard Linux |
| runner-control | Every 15 minutes (minutes 7/22/37/52); manual | Public standard Linux |
| org-ci-onboarding | Daily 02:37 UTC; manual; push dry run | Public standard Linux |
| qualification | Main pushes to scripts/tests/qualification; manual | Public standard Linux, offline fixtures |
| runner-router | Reusable workflow, private caller only | Private caller selected Windows runner |
| org-runner-watchdog | Reusable workflow, private caller only | Existing private VM recovery jobs |
| request-upstream-sync | Reusable workflow, private caller only | Submit a request to the independently triggered public controller |

No public repository is granted access to an internal VM. Reusable runner and watchdog jobs run in their private callers. They are not a way to make private builds free. The controller independently handles capacity even if private hosted jobs cannot allocate. Detailed private billing and source-reuse advisory remain private.

## Private configuration and credentials

The existing organization fine-grained PAT is provided through `CI_ROUTER_TOKEN`. It is broad in scope; restrict write access to the controller's default branch and never run credential-bearing workflows on untrusted PRs. Keep registry and internal identities outside the public repository. No credential, private filename, private commit ID or private repository name belongs in public logs or artifacts.

| Secret | Purpose |
|---|---|
| CI_ROUTER_TOKEN | Existing organization PAT |
| UPSTREAM_CONFIG_JSON | Approved active registry, modes, frequency and paused records |
| ROUTE_CONFIG_JSON | Private runner identity and conservative capacity threshold |

Registry format (fictional example):

```json
{"schema":1,"owner":"example-org","repositories":[{"repository":"example-org/private-project","upstream":"example-source/project","provider":"gitee","upstreamBranch":"main","targetBranch":"upstream","mode":"fast-forward-track","frequency":"monthly"}]}
```

Existing source-patch, sanitized-track and snapshot-track semantics remain supported. The paused source-mirror is not automatically enabled. Fast-forward mode compares remote SHAs first, refuses divergent history and incoming workflow history, and verifies the target. Source-patch is permitted only for a configured main target. Other modes do not merge product branches. A configured downstream event is sent only after a verified sanitized-tracking result and never on dry run; a handoff failure does not roll back verified source. The event consumer owns product integration and tests.

Manual sync supports all/weekly/monthly or one private registry slot; the key selector is an opaque hash used by private forwarding callers. The default manual run is a real sync; uncheck apply for dry run. Dispatch acceptance is not completion. Ordinary pushes no longer trigger the one-time production sync. All scheduled and manual writes use the same concurrency group.

Runner config (fictional example):

```json
{"runnerName":"example-runner","safetyReserveUsd":1,"expectedWindowsMinutes":30}
```

The controller reads current UTC-month billing data and VM status. It sets the existing privately scoped `CI_ROUTER_BOOTSTRAP` to self-hosted when low estimated headroom and online VM justify it, or github-hosted when estimated headroom is sufficient. Unknown capacity preserves the route. No budget, payment or runner-group settings are changed. This is conservative estimation, not an authoritative balance or guarantee of hosted allocation. At the next UTC month, the same policy uses the new month's data. The private caller uses the variable in runs-on before runner allocation. A private push/PR rerun (attempt > 1) selects VM, independently of the normal organization route.

The watchdog retains separate completed-preallocation-failure and >=30-minute queued-stall guards, current-source checks, one retry and cancellation confirmation. No real product/test failure is treated as a platform allocation failure. Private queued recovery is not proof of exhausted quota. New onboarding preserves review-only PR proposals; no automatic merge. Public onboarding logs expose only aggregate results.

## Qualification and cutover evidence

- PAT read checks and unchanged-value organization variable PATCH/readback passed.
- 19 Git regressions, capacity observer, watchdog classification/mock lifecycle and onboarding self-tests passed.
- Actual upstream dry run: seven configured targets, zero failures.
- Actual first production synchronization: [run 46693336398](https://github.com/AIDevRepos/DevOps-Center/actions/runs/46693336398), seven targets, three updated, four unchanged, zero failures, dry_run=False. Downstream dispatch accepted; downstream product completion is independently verified by its owner.
- Actual automatic route update: [run 46694448060](https://github.com/AIDevRepos/DevOps-Center/actions/runs/46694448060), hosted selected and readback verified.
- Actual private hosted template smoke passed. Explicit VM qualification was queued at the cutover checkpoint; do not infer VM execution success from label selection.
- Onboarding real read-only audit: [run 46694176710](https://github.com/AIDevRepos/DevOps-Center/actions/runs/46694176710), 22 repositories, 19 eligible, zero errors.

Former scheduled upstream/onboarding writers were replaced by forwarding entries. Private default-branch runner/watchdog consumers were repointed, with legacy reusable forwarding compatibility for historical branch callers. The former product's CI keeps its own build, packaging and GUI tests. Detailed billing and source-reuse advisory remain private; no public transfer of private source. Subsequent normal private CI and the real VM qualification still provide per-environment evidence.
