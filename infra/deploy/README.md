# Deploy pipeline: Jenkins + ArgoCD (GitOps)

How code from the demo project reaches its environments. Everything runs on this machine. The environments are
data: people add, change and remove them in **Deployments → Environments** without touching code (see below).

```
human merges MR ──► platform calls Jenkins pay-core-ci (GIT_SHA=<merge sha>, DEPLOY_ENVS=<envs deployed by CI>)
                     Checkout → Test (pytest) → Build & push image → Deploy (GitOps commit per env)
                                                       │                     │
                              pay-registry (127.0.0.1:5001)          pay-core-deploy.git
                                                                            │ (ArgoCD polls, 15 s)
                                                                            ▼
              ArgoCD ApplicationSet `refunds`: one app per overlays/<env> ──► namespace pay-<env>

TESTER checks the QA env → human approves DEVOPS → DEVOPS calls `release(<env>)`
   → platform checks the rules → Jenkins pay-core-promote FROM=<source> TO=<env> TAG=<source's version>
protected env (production): TECH_LEAD/PO clicks "Approve release of <version>" first; used once, expires in 2 h
```

Jenkins never touches the cluster and no agent has a shell there: the only thing that changes an environment is a commit to the GitOps repo.
Version bumps come only from the two Jenkins jobs; the platform itself commits only when a person adds, resizes or removes an environment.

## Environments are data

Each row of the `environments` table (per project) says how versions reach that environment:

| Field | Meaning |
|---|---|
| `auto_deploy` | CI deploys every merge here (passed to `pay-core-ci` as `DEPLOY_ENVS`) |
| `promote_from` | otherwise: released from this environment (its version in Git) |
| `qa` | TESTER verifies merged work here (one environment) |
| `protected`, `approver_roles` | a release needs an approval by one of these roles, for that exact version |
| `replicas`, `node_port` | written into the overlay; the port is the next free one in `node_ports` (30081-30099) |

- **Add** (TECH_LEAD, DEVOPS or a maintainer): the platform writes `overlays/<name>/kustomization.yaml` (namespace `pay-<name>`,
  starting at the source environment's version) and pushes; the ApplicationSet creates `refunds-<name>` and it is up in ~20 s
  at `http://192.168.77.2:<port>`.
- **Change**: release source, QA, protection, approvers (DB only); replicas (rewrites the overlay).
- **Remove**: refused while another environment releases from it, and for a protected one unless you are one of its
  approvers. The overlay is deleted; ArgoCD deletes the app and its resources within ~1 min (the empty namespace stays).
- The rules are checked on the whole set: unique names, every source exists, no cycles, at least one deployed by CI.
- The DEVOPS agent gets `deploy_status` and `release(environment)`; the environment list and rules are in its
  instructions, so nothing changes in the prompt when environments change. Jenkins' `triggerBuild` is not on any
  allowlist and is refused if someone adds it.

## Pieces

| Piece | Where | Notes |
|---|---|---|
| Cluster | minikube profile `pay-mvp` (2 CPU, 3 GB), node `192.168.77.2` | separate from the Jarvis clusters; kube context is left on `minikube` (`--keep-context`), use `kubectl --context pay-mvp` |
| ArgoCD v3.5.1 | namespace `argocd`, UI https://192.168.77.2:30443 | anonymous read-only UI; dex/notifications scaled to 0; reconcile every 15 s |
| ApplicationSet | `argocd/appset.yaml` | git directory generator over `overlays/*` (re-read every 15 s) → app `refunds-<env>`, namespace `pay-<env>`, auto-sync + prune + selfHeal, resources finalizer |
| GitOps repo | `backend/data/remotes/pay-core-deploy.git` (seeded from `gitops/`) | served read-only by `pay-gitops` (`git-server/`) at http://192.168.77.251:8080 (cluster) / http://127.0.0.1:5002 (host) |
| Registry | container `pay-registry` (`registry:2`) | Jenkins pushes to `127.0.0.1:5001`; the cluster pulls `192.168.77.250:5000/pay-refunds:<tag>` (insecure registry) |
| Jenkins jobs | `jenkins/*.Jenkinsfile`, job XML next to them | `pay-core-ci` (params `GIT_SHA`, `DEPLOY_ENVS`), `pay-core-promote` (params `FROM`, `TO`, `TAG`; refuses when `FROM` no longer runs `TAG`) |
| Environments | now dev :30081 → staging :30082 → production :30083 (protected, 2 replicas) | `GET /health` → `{"env", "version"}` |

The image tag is the short commit sha. `jenkins/set-tag.sh` rewrites `newTag` and `APP_VERSION` in one overlay and pushes; with nothing to change it exits 0.

## Platform side

- `projects.deploy_json` (seeded by `db._add_deploy_pipeline` when the GitOps repo exists) names the Jenkins URL, jobs, ArgoCD URL,
  GitOps repo, namespace prefix, URL template and NodePort range; the environments are the `environments` table (`services/environments.py`).
- On a human merge, `api/workspace.on_merged` triggers the CI job with the merge sha and the CI-deployed environments.
- `services/deploy.release` (the DEVOPS agent's `release` tool): DEVOPS only, one release per turn, an environment that has a source,
  a protected one only with an unused, unexpired approval for exactly the source's current version; then Jenkins `FROM/TO/TAG`.
- API under `/api/projects/{id}/deploy`: `GET` (status: each `/health`, the version Git asks for, what is ready, approvals, builds),
  `POST/PATCH/DELETE /environments[/{name}]`, `POST/DELETE /environments/{name}/approve`.

## After a reboot

`pay-registry` and `pay-gitops` restart on their own (`--restart unless-stopped`). Start the cluster:

```bash
minikube start -p pay-mvp --keep-context
kubectl --context pay-mvp -n argocd get pods            # wait until Running
```

ArgoCD then re-syncs every environment from the GitOps repo by itself.

## Re-creating from scratch

```bash
minikube start -p pay-mvp --cpus 2 --memory 3g --subnet 192.168.77.0/24 \
  --insecure-registry 192.168.77.250:5000 --keep-context
docker run -d --name pay-registry --restart unless-stopped -p 127.0.0.1:5001:5000 -v pay-registry-data:/var/lib/registry registry:2
docker network connect --ip 192.168.77.250 pay-mvp pay-registry
docker build -t pay-gitops-server:1 git-server
docker run -d --name pay-gitops --restart unless-stopped -p 127.0.0.1:5002:8080 \
  -v "$PWD/../../backend/data/remotes:/repos:ro" pay-gitops-server:1
docker network connect --ip 192.168.77.251 pay-mvp pay-gitops
kubectl --context pay-mvp create namespace argocd
kubectl --context pay-mvp -n argocd apply --server-side -f https://raw.githubusercontent.com/argoproj/argo-cd/v3.5.1/manifests/install.yaml
kubectl --context pay-mvp -n argocd patch cm argocd-cm --type merge -p \
  '{"data":{"timeout.reconciliation":"15s","timeout.reconciliation.jitter":"0s","users.anonymous.enabled":"true"}}'
kubectl --context pay-mvp -n argocd patch cm argocd-rbac-cm --type merge -p '{"data":{"policy.default":"role:readonly"}}'
kubectl --context pay-mvp -n argocd scale deploy argocd-dex-server argocd-notifications-controller --replicas 0
kubectl --context pay-mvp -n argocd patch svc argocd-server -p \
  '{"spec":{"type":"NodePort","ports":[{"name":"http","port":80,"targetPort":8080,"nodePort":30480},{"name":"https","port":443,"targetPort":8080,"nodePort":30443}]}}'
kubectl --context pay-mvp -n argocd rollout restart deploy argocd-server statefulset argocd-application-controller
kubectl --context pay-mvp apply -f argocd/appset.yaml
```

Then create the two Jenkins jobs from `jenkins/*.config.xml` (`POST /createItem?name=<job>` with the XML body). The pipelines run tools in
`docker run --volumes-from "$(hostname)"` containers and mount the repos by host path, so Jenkins must run as uid 1000.
