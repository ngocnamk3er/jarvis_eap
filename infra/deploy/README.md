# Deploy pipeline: Jenkins + ArgoCD (GitOps)

How code from the demo project reaches DEV, STAGING and PRODUCTION. Everything runs on this machine.

```
human merges MR ──► platform calls Jenkins pay-core-ci (GIT_SHA=<merge sha>)
                     Checkout → Test (pytest) → Build & push image → Deploy to DEV (GitOps commit)
                                                       │                     │
                              pay-registry (127.0.0.1:5001)          pay-core-deploy.git
                                                                            │ (ArgoCD polls, 15 s)
                                                                            ▼
                                       ArgoCD in cluster pay-mvp ──► pay-dev / pay-staging / pay-production

TESTER checks DEV → human approves DEVOPS → DEVOPS runs pay-core-promote TARGET=staging
human writes "…production" → DEVOPS runs pay-core-promote TARGET=production
```

Jenkins never touches the cluster and no agent has a shell there: the only thing that changes an environment is a commit to the GitOps repo,
and only the two Jenkins jobs make those commits.

## Pieces

| Piece | Where | Notes |
|---|---|---|
| Cluster | minikube profile `pay-mvp` (2 CPU, 3 GB), node `192.168.77.2` | separate from the Jarvis clusters; kube context is left on `minikube` (`--keep-context`), use `kubectl --context pay-mvp` |
| ArgoCD v3.5.1 | namespace `argocd`, UI https://192.168.77.2:30443 | anonymous read-only UI; dex/notifications/applicationset scaled to 0; reconcile every 15 s |
| Applications | `argocd/app-{dev,staging,production}.yaml` | `overlays/<env>` → namespace `pay-<env>`, auto-sync + prune + selfHeal |
| GitOps repo | `backend/data/remotes/pay-core-deploy.git` (seeded from `gitops/`) | served read-only by `pay-gitops` (`git-server/`) at http://192.168.77.251:8080 (cluster) / http://127.0.0.1:5002 (host) |
| Registry | container `pay-registry` (`registry:2`) | Jenkins pushes to `127.0.0.1:5001`; the cluster pulls `192.168.77.250:5000/pay-refunds:<tag>` (insecure registry) |
| Jenkins jobs | `jenkins/*.Jenkinsfile`, job XML next to them | `pay-core-ci` (param `GIT_SHA`), `pay-core-promote` (param `TARGET`) |
| Environments | dev http://192.168.77.2:30081 · staging :30082 · production :30083 (2 replicas) | `GET /health` → `{"env", "version"}` |

The image tag is the short commit sha. `jenkins/set-tag.sh` rewrites `newTag` and `APP_VERSION` in one overlay and pushes; with nothing to change it exits 0.

## Platform side

- `projects.deploy_json` (seeded by `db._add_deploy_pipeline` when the GitOps repo exists) names the Jenkins URL, jobs, ArgoCD URL and environments.
- On a human merge, `api/workspace.on_merged` triggers the CI job with the merge sha.
- The DEVOPS agent's Jenkins MCP allowlist includes `triggerBuild`, checked by `services/deploy.check_promotion`: DEVOPS only, the promote job only,
  `TARGET` staging or production, one release per turn, production only if the human's message in that turn says "prod"/"production".
- `GET /api/projects/{id}/deploy` feeds the Deployments view (version from each `/health`, last Jenkins builds).

## After a reboot

`pay-registry` and `pay-gitops` restart on their own (`--restart unless-stopped`). Start the cluster:

```bash
minikube start -p pay-mvp --keep-context
kubectl --context pay-mvp -n argocd get pods            # wait until Running
```

ArgoCD then re-syncs the three apps from the GitOps repo by itself.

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
kubectl --context pay-mvp -n argocd scale deploy argocd-dex-server argocd-notifications-controller argocd-applicationset-controller --replicas 0
kubectl --context pay-mvp -n argocd patch svc argocd-server -p \
  '{"spec":{"type":"NodePort","ports":[{"name":"http","port":80,"targetPort":8080,"nodePort":30480},{"name":"https","port":443,"targetPort":8080,"nodePort":30443}]}}'
kubectl --context pay-mvp -n argocd rollout restart deploy argocd-server statefulset argocd-application-controller
kubectl --context pay-mvp apply -f argocd/
```

Then create the two Jenkins jobs from `jenkins/*.config.xml` (`POST /createItem?name=<job>` with the XML body). The pipelines run tools in
`docker run --volumes-from "$(hostname)"` containers and mount the repos by host path, so Jenkins must run as uid 1000.
