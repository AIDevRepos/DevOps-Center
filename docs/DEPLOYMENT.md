# Deployment and qualification

Status: production upstream schedules and independent runner control activated; consumer and watchdog migration qualification remains in progress.

## Public control plane

All independently triggered controller workflows use standard GitHub-hosted Linux. The private caller router is reusable only by private repositories in this organization; it does not give this repository access to internal runners. No fork PR trigger consumes credentials. Protect the default branch and do not grant write access to untrusted contributors.

## Private configuration and authentication

The existing organization fine-grained PAT is reused as the Actions secret `CI_ROUTER_TOKEN`. It must be available to this public repository, and its resource owner and approved repositories must cover the intended private targets. Keep existing private callers authorized during migration. The current shared PAT has broad repository access; restrict write access to the public controller, protect its default branch and never attach the credential to fork PRs. Do not log credentials or private configuration. The read-only authorization probe checks real API/Git access without exposing repository names, IDs, usage, runner identities or SHA values. Successful read tests do not prove write authorization.

| Type | Name | Purpose |
|---|---|---|
| organization secret | CI_ROUTER_TOKEN | Existing fine-grained PAT |
| secret | UPSTREAM_CONFIG_JSON | Private approved sync configuration |
| secret | ROUTE_CONFIG_JSON | Private observer configuration |

Example format (fictional repository identities only):

```json
{"schema":1,"owner":"example-org","repositories":[{"repository":"example-org/private-project","upstream":"example-source/project","provider":"gitee","upstreamBranch":"main","targetBranch":"upstream","mode":"fast-forward-track","frequency":"monthly"}]}
```

The actual approved registry must remain private. Other supported modes are source-patch (approved main target only), sanitized-track, snapshot-track. Existing paused source-mirror remains paused. Downstream localization handoff preserves the existing schema-1 event contract, including exact source, owner, and workflow SHAs. A successful source write is retained if dispatch fails; the next sync may retry it. GitHub/Gitee fast-forward mode checks remote SHAs before fetching, rejects rewritten history and refuses incoming workflow history. No force push. Each slot reports generic status, not repository names, SHAs or detailed private errors.

Route observer example (fictional runner):

```json
{"runnerName":"example-runner","includedComputeUsd":12,"safetyReserveUsd":1,"expectedWindowsMinutes":30}
```

Use the actual approved allowance or omit it to let the existing observer infer only known plan allowances. Billing summary is an estimate, not proof of hosted allocation. Read-only observe is the default. The independent controller observes capacity every 15 minutes and updates only the existing privately scoped CI_ROUTER_BOOTSTRAP variable. It selects VM for low estimated headroom when a VM is online, hosted for sufficient estimated headroom, and preserves the route when the estimate is unknown or capacity is unavailable. It uses current UTC-month billing data; it does not change budgets. Existing private callers will be migrated to consume this variable before allocation.

Ordinary pushes run offline qualification; an upstream workflow change triggers a dry run, except the explicitly named initial production activation commit. Scheduled and explicit manual sync run against approved private targets. Runner-control changes verify write permission without changing the current route. Public logs contain only coarse results.

## Cutover sequence

1. Verify offline qualification and authenticate read-only/dry-run against a single registered private target.
2. Compare the prepared result to the existing production engine. Verify all active modes and existing downstream dispatch contract before migrating each writer.
3. Coordinate old schedule removal and new scheduling for each target; no overlapping writers. Retain weekly and monthly frequency groups. Proposed weekly Sunday 03:17 UTC, monthly day 1 01:17 UTC (09:17 Taipei).
4. Qualify central route observation, privately scoped variable update, private caller workflow outputs, monthly recovery and a real VM/hosted run. Migrate caller refs only after this evidence; existing private router/Watchdog are still authoritative.
5. After verified replacement, retire former centralized control workflows, preserving the original product CI.

The old upstream schedules and direct writer entry points have been replaced by forwarding requests. Weekly and monthly cohorts now run independently in this repository. The existing product CI, private caller compatibility, watchdog, onboarding and advisory migrations must be qualified before retiring the remaining old infrastructure.
