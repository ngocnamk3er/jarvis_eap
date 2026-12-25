# Deploy cluster: minikube `pay-mvp` + registry + ArgoCD

Where the projects' environments run. Each project brings its own pipeline: code and
GitOps repository in GitLab, Jenkins jobs that test, build and bump versions (generated with the project:
`backend/app/services/pipeline.py`), an ArgoCD
ApplicationSet that turns each `overlays/<env>` of the GitOps repository into an app. The environments are data: people
add, change and remove them in **Deployments → Environments** (or on the project form) without touching code.

```
human merges the MR in GitLab ──► platform starts Jenkins <key>-ci (GIT_SHA, DEPLOY_ENVS)
                                   test → build & push 127.0.0.1:5001/<image>:<sha> → set_tag per env
                                                                        │
                                                   GitOps repository in GitLab
                                                                        │ ArgoCD (polls every 15 s)
                                                                        ▼
                                       app <key>-<env> in namespace <key>-<env>, NodePort from the project's range
DEVOPS agent release(<env>) ──► Jenkins <key>-promote FROM/TO/TAG ──► set_tag (GitOps commit)
protected env (production): TECH_LEAD/PO approves that exact version in Deployments first (used once, 2 h)
```

Jenkins never touches the cluster and no agent has a shell there: an environment changes only through a commit to the
GitOps repository. Versions come only from the two Jenkins jobs; the platform commits only when a person adds,
resizes or removes an environment.

## Environments are data

Each row of the `environments` table (per project) says how versions reach that environment:

| Field | Meaning |
|---|---|
| `auto_deploy` | CI deploys every merge here (passed to `<key>-ci` as `DEPLOY_ENVS`) |
| `promote_from` | otherwise: released from this environment (its version in Git) |
| `qa` | TESTER verifies merged work here (one environment) |
| `protected`, `approver_roles` | a release needs an approval by one of these roles, for that exact version |
| `replicas`, `node_port` | written into the overlay; the port is the next free one in the project's `node_ports` range |

The rules are checked on the whole set: unique names, every source exists, no cycles, at least one deployed by CI.
The DEVOPS agent gets `deploy_status` and `release(environment)`; Jenkins' `triggerBuild` is on no allowlist.

## Pieces

| Piece | Where | Notes |
|---|---|---|
| Cluster | minikube profile `pay-mvp` (2 CPU, 3 GB), node `192.168.77.2` | kube context stays on `minikube` (`--keep-context`); use `kubectl --context pay-mvp` |
| ArgoCD v3.5.1 | namespace `argocd`, UI https://192.168.77.2:30443 | anonymous read-only UI; dex/notifications scaled to 0; reconcile every 15 s |
| Registry | container `pay-registry` (`registry:2`) | Jenkins pushes to `127.0.0.1:5001`; the cluster pulls `192.168.77.250:5000/<image>:<tag>` (insecure registry) |
| GitLab | reached from the cluster at `192.168.77.1:8929` | ArgoCD reads each project's GitOps repository with a repository secret |

## After a reboot

`pay-registry` restarts on its own (`--restart unless-stopped`). Start the cluster:

```bash
minikube start -p pay-mvp --keep-context
kubectl --context pay-mvp -n argocd get pods            # wait until Running
```

## Re-creating from scratch

```bash
minikube start -p pay-mvp --cpus 2 --memory 3g --subnet 192.168.77.0/24 \
  --insecure-registry 192.168.77.250:5000 --keep-context
docker run -d --name pay-registry --restart unless-stopped -p 127.0.0.1:5001:5000 -v pay-registry-data:/var/lib/registry registry:2
docker network connect --ip 192.168.77.250 pay-mvp pay-registry
kubectl --context pay-mvp create namespace argocd
kubectl --context pay-mvp -n argocd apply --server-side -f https://raw.githubusercontent.com/argoproj/argo-cd/v3.5.1/manifests/install.yaml
kubectl --context pay-mvp -n argocd patch cm argocd-cm --type merge -p \
  '{"data":{"timeout.reconciliation":"15s","timeout.reconciliation.jitter":"0s","users.anonymous.enabled":"true"}}'
kubectl --context pay-mvp -n argocd patch cm argocd-rbac-cm --type merge -p '{"data":{"policy.default":"role:readonly"}}'
kubectl --context pay-mvp -n argocd scale deploy argocd-dex-server argocd-notifications-controller --replicas 0
kubectl --context pay-mvp -n argocd patch svc argocd-server -p \
  '{"spec":{"type":"NodePort","ports":[{"name":"http","port":80,"targetPort":8080,"nodePort":30480},{"name":"https","port":443,"targetPort":8080,"nodePort":30443}]}}'
kubectl --context pay-mvp -n argocd rollout restart deploy argocd-server statefulset argocd-application-controller
```

Jenkins must run as uid 1000: the jobs run tools in `docker run` containers with that uid.

## Once: an ArgoCD account for the platform

The platform registers each project's GitOps repository and creates its ApplicationSet through ArgoCD's API
(`backend/app/services/argocd.py`, setup step "ArgoCD: repository and ApplicationSet"). It signs in with the API token
of a local account `jarvis` that may only create and update applicationsets (project `default`) and repositories:

```bash
kubectl --context pay-mvp -n argocd patch cm argocd-cm --type merge -p '{"data":{"accounts.jarvis":"apiKey"}}'
kubectl --context pay-mvp -n argocd patch cm argocd-rbac-cm --type merge -p '{"data":{"policy.csv":"p, role:jarvis-platform, applicationsets, *, default/*, allow\np, role:jarvis-platform, repositories, *, *, allow\ng, jarvis, role:jarvis-platform\n"}}'
# a token for it (signed in as admin; the password is in secret argocd-initial-admin-secret)
argocd account generate-token --account jarvis --id jarvis-platform
```

On this machine the token is in `infra/deploy/.env` (`ARGOCD_TOKEN`, mode 600, not in git). It goes on the project
form (CD → "ArgoCD API token"), with "GitLab URL seen from ArgoCD" `http://192.168.77.1:8929` (the cluster does not
reach `localhost`). The form's "Check" signs in with it and checks both permissions.

## Per project, before "+ New project"

The platform makes the Jenkins jobs, the pipeline merge request, the GitOps base and overlays and (with the ArgoCD
token) the repository registration and the ApplicationSet. For the repositories, pick one on the form (Version
control):

- **GitLab: create new repositories** (nothing to do beforehand): give a parent group (or none: a top-level group)
  and a setup token of an Owner or Maintainer of it (scope `api`). On Create the platform makes group
  `<parent>/<key>` with `<key>` (code: a starter app the pipeline tests, builds and deploys as it is) and
  `<key>-deploy` (GitOps), protects `main` (code: push no one, merge Maintainer; GitOps: Developers push) and makes a
  group access token with role Developer that the project keeps. The setup token is used once and not stored
  (`backend/app/services/repo_setup.py`, `starter.py`).
- **GitLab** (existing repositories), made by hand: the code repository (`main` protected: push no one, merge
  Maintainer; "pipelines must succeed" off until the "Add CI pipeline" merge request is merged), an empty GitOps
  repository on the same GitLab (`main` takes pushes from Developers), and a project or group access token with role
  Developer (scopes `api`, `write_repository`) that reaches both.

Without the ArgoCD token, make the repository secret and ApplicationSet by hand (`<key>` is the project key in lower
case, `<group>` its GitLab group):

```bash
kubectl --context pay-mvp -n argocd apply -f - <<EOF
apiVersion: v1
kind: Secret
metadata:
  name: repo-<key>-deploy
  namespace: argocd
  labels: {argocd.argoproj.io/secret-type: repository}
stringData:
  type: git
  url: http://192.168.77.1:8929/<group>/<key>-deploy.git
  username: oauth2
  password: "<Developer token>"
EOF
```

```yaml
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata: {name: <key>, namespace: argocd}
spec:
  goTemplate: true
  goTemplateOptions: ["missingkey=error"]
  generators:
    - git:
        repoURL: http://192.168.77.1:8929/<group>/<key>-deploy.git
        revision: main
        directories: [{path: overlays/*}]
        requeueAfterSeconds: 15
  template:
    metadata:
      name: '<key>-{{.path.basename}}'
      finalizers: [resources-finalizer.argocd.argoproj.io]
    spec:
      project: default
      source:
        repoURL: http://192.168.77.1:8929/<group>/<key>-deploy.git
        targetRevision: main
        path: '{{.path.path}}'
      destination: {server: https://kubernetes.default.svc, namespace: '<key>-{{.path.basename}}'}
      syncPolicy:
        automated: {prune: true, selfHeal: true}
        syncOptions: [CreateNamespace=true]
```
