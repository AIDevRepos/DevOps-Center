# DevOps-Center

Organization-level DevOps automation and control plane.

## Responsibilities

- Upstream source synchronization (including external Git providers).
- Private CI runner routing and capacity observation.
- Future organization automation, as separately adopted.

All controller jobs run independently on standard GitHub-hosted runners in this public repository. Internal self-hosted runners remain available only to their existing private repositories. Private CI keeps ownership of compilation, tests and releases.

## Rollout

This repository owns the independent upstream schedules, runner capacity control, common watchdog implementation and CI onboarding. Private caller workflows continue to own product compilation and tests. The previous scheduled writers have been replaced with compatibility requests. Never enable two scheduled writers for one target branch.

Private repository names, upstream mappings, internal runner identities, credentials and detailed private logs must not be committed or emitted into public workflow logs or artifacts. Use scoped credentials and a private configuration source. Do not run source or credential-bearing workflows on pull requests from forks. No paid-overage or billing setting changes.

See [deployment notes](docs/DEPLOYMENT.md) for the initial workflow contracts and remaining activation steps.
