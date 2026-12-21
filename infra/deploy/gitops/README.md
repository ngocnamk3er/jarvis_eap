# pay-core-deploy (GitOps)

ArgoCD deploys `overlays/<env>` to namespace `pay-<env>` of the `pay-mvp` cluster, on every commit.
Nobody edits the image tags by hand:

- `pay-core-ci` (Jenkins, after each merge to main): tests, builds and pushes the image, then sets
  `overlays/dev` to the new tag → ArgoCD rolls out DEV.
- `pay-core-promote` (Jenkins, TARGET=staging|production, started by the DEVOPS agent after a human
  approves): copies dev's tag to staging, or staging's tag to production.
