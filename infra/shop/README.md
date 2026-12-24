# SHOP: GitLab + Jenkins + ArgoCD for a project made from the Dev template

The SHOP project (key `SHOP`) uses only tools outside the platform: its code and its GitOps repository are in the
local GitLab, Jenkins tests and builds it, ArgoCD deploys it from GitLab. Same flow as Pay-Core (`infra/deploy/`),
but nothing of SHOP is kept in `backend/data/`.

```
agent pushes a branch to GitLab shop/shop-demo ──► webhook ──► Jenkins shop-mr-ci: pytest, status "jenkins-ci" on the commit
                                                                  (the MR shows it; REVIEWER waits for it)
human merges the MR ──► platform starts Jenkins shop-ci (GIT_SHA, DEPLOY_ENVS)
                          checkout → test → build & push 127.0.0.1:5001/shop-app:<sha> → GitOps commit per env
                                                                     │
                                        GitLab shop/shop-deploy (the cluster reads it at 192.168.77.1:8929)
                                                                     │ ArgoCD ApplicationSet `shop`
                                                                     ▼
                                                   app shop-<env> in namespace shop-<env>, NodePort 30100-30199
DEVOPS agent release(<env>) ──► Jenkins shop-promote FROM/TO/TAG ──► GitOps commit
```

| Piece | Where |
|---|---|
| App repository | GitLab `http://localhost:8929/shop/shop-demo` (Jenkins reaches it as `gitlab:8929`); starter code in `starter/` |
| Jenkins jobs | `shop-mr-ci` (GitLab push trigger), `shop-ci` (`GIT_SHA`, `DEPLOY_ENVS`), `shop-promote` (`FROM`, `TO`, `TAG`); pipelines in `jenkins/*.Jenkinsfile`, job XML made by `jenkins/make-config.py` |
| Jenkins credential | `shop-gitlab-token` (Secret text): the Developer access token; clones both repositories, posts commit statuses, pushes version bumps to shop-deploy |
| GitOps repository | GitLab `shop/shop-deploy`, seeded with `gitops/base` (Deployment/Service `shop`, image `shop-app`, port 8080). The platform writes overlays with the project's code host token; Jenkins runs `infra/deploy/jenkins/set-tag.sh` with `DEPLOY_URL` |
| ArgoCD | `argocd/appset.yaml` on cluster `pay-mvp`, plus a repository secret (`argocd.argoproj.io/secret-type: repository`) with a token that can read `shop/shop-deploy` |
| Image | built by Jenkins as `127.0.0.1:5001/shop-app:<sha>`, pulled by the cluster as `192.168.77.250:5000/shop-app:<sha>` |

## Values for "New project" (Dev template)

Version control: GitLab, URL `http://localhost:8929`, path `shop/shop-demo`, the project access token, branch `main`.
CI: Jenkins `http://localhost:8080`, job `shop-ci`. CD: ArgoCD `https://192.168.77.2:30443`, GitOps repository
`http://localhost:8929/shop/shop-deploy.git`, release job `shop-promote`, prefix `shop-`, URL
`http://192.168.77.2:{node_port}`, ports `30100-30199`.

Environments are on the form (under CD): dev (deployed by CI) → test (QA) → staging → production (approved by
TECH_LEAD or PO, 2 replicas). All of them wait with version `0000000` (their pods cannot pull an image yet) until the
first merge deploys dev and releases move the version along.

On another machine: `docs/HANDOVER.md`, "Dựng lại trên máy khác" (`RESTORE_DIR` pushes the backed-up repositories).

## Updating a job

Edit `jenkins/<job>.Jenkinsfile`, run `python3 jenkins/make-config.py`, then
`curl -u <user>:<api-token> -X POST -H 'Content-Type: application/xml' --data-binary @jenkins/<job>.config.xml http://localhost:8080/job/<job>/config.xml`.
