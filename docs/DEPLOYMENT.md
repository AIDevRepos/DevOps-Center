# Deployment and qualification

Status: staged, not the production authority. No scheduled writes yet.

## Public control plane

All independently triggered controller workflows use standard GitHub-hosted Linux. The private caller router is reusable only by private repositories in this organization; it does not give this repository access to internal runners. No fork PR trigger consumes credentials. Protect the default branch and do not grant write access to untrusted contributors.

## Private configuration and authentication

Create scoped organization-owned GitHub Apps, install only with the required permissions and selected repositories. A separate sync App has repository Contents: write (Metadata: read). The route App has organization Administration: read, Self-hosted runners: read and Variables: write; avoid unrelated repository permissions. App installation token is short-lived. Store client IDs as repository Actions variables and private keys as repository Actions secrets. Do not place credentials or private configuration in source, dispatch inputs or logs.

| Type | Name | Purpose |
|---|---|---|
| variable | SYNC_APP_CLIENT_ID | Sync GitHub App client ID |
| secret | SYNC_APP_PRIVATE_KEY | Sync GitHub App PEM |
| secret | UPSTREAM_CONFIG_JSON | Private approved sync configuration |
| variable | ROUTE_APP_CLIENT_ID | Route GitHub App client ID |
| secret | ROUTE_APP_PRIVATE_KEY | Route GitHub App PEM |
| secret | ROUTE_CONFIG_JSON | Private observer configuration |
| variable | UPSTREAM_SYNC_ACTIVE | Set true only after verified writer cutover |
| variable | ROUTE_CONTROL_ACTIVE | Set true only after routing qualification |

Example format (fictional repository identities only):

```json
{"schema":1,"owner":"example-org","repositories":[{"repository":"example-org/private-project","upstream":"example-source/project","provider":"gitee","upstreamBranch":"main","targetBranch":"upstream","mode":"fast-forward-track","frequency":"monthly"}]}
```

The actual approved registry must remain private. Other supported modes are source-patch (approved main target only), sanitized-track, snapshot-track. Existing paused source-mirror remains paused. Downstream localization handoff is not yet qualified; entries with afterSyncEvent are dry-run only. GitHub/Gitee fast-forward mode checks remote SHAs before fetching, rejects rewritten history and refuses incoming workflow history. No force push. Each slot reports generic status, not repository names, SHAs or detailed private errors.

Route observer example (fictional runner):

```json
{"runnerName":"example-runner","includedComputeUsd":12,"safetyReserveUsd":1,"expectedWindowsMinutes":30}
```

Use the actual approved allowance or omit it to let the existing observer infer only known plan allowances. Billing summary is an estimate, not proof of hosted allocation. Read-only observe is the default. Apply modes update only the existing privately scoped CI_ROUTER_BOOTSTRAP variable, read it back, and do not change billing budgets. Explicit restore is not yet a replacement for the existing monthly state and watchdog.

## Cutover sequence

1. Verify offline qualification and authenticate read-only/dry-run against a single registered private target.
2. Compare the prepared result to the existing production engine. Verify all active modes and existing downstream dispatch contract before migrating each writer.
3. Coordinate old schedule removal and new scheduling for each target; no overlapping writers. Retain weekly and monthly frequency groups. Proposed weekly Sunday 03:17 UTC, monthly day 1 01:17 UTC (09:17 Taipei).
4. Qualify central route observation, privately scoped variable update, private caller workflow outputs, monthly recovery and a real VM/hosted run. Migrate caller refs only after this evidence; existing private router/Watchdog are still authoritative.
5. After verified replacement, retire former centralized control workflows, preserving the original product CI.

The repository does not yet activate scheduled synchronization, automatic route policy, watchdog, onboarding migration or localization handoff. These must be qualified before old infrastructure is retired.
