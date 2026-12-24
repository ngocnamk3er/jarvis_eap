# pay-core-deploy (GitOps)

ArgoCD's ApplicationSet `refunds` deploys every `overlays/<env>` to namespace `pay-<env>` of the `pay-mvp` cluster, on
every commit. Nobody edits these files by hand:

- The platform adds, resizes and removes environments (Deployments → Environments) by writing or deleting
  `overlays/<env>/kustomization.yaml`.
- `pay-core-ci` (Jenkins, after each merge to main): tests, builds and pushes the image, then sets the new tag in the
  environments deployed by CI (dev).
- `pay-core-promote` (Jenkins, FROM/TO/TAG, started by the platform when the DEVOPS agent releases and the environment's
  rules allow it): copies one environment's tag to another.
