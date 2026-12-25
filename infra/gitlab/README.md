# GitLab

GitLab CE 17.5.2 at `http://localhost:8929` for every project: the code repository and the GitOps repository. With
*GitLab: create new repositories* on the new-project form the platform makes, per project, a group `<key>`, the
repositories `<key>/<key>` (with a starter app) and `<key>/<key>-deploy`, the branch protection, and a group token
for itself. Nothing per project is made by hand here.

## Start from scratch

```bash
cd infra/gitlab
docker network create citools 2>/dev/null || true     # shared with infra/jenkins
docker compose up -d                                  # first start takes ~5 minutes (healthcheck start_period)
docker compose exec gitlab cat /etc/gitlab/initial_root_password   # deleted after 24 h
```

Log in as `root` with that password and change it.

## For each new project: a setup token

The form asks for a **setup token**, used once and not kept: a personal access token with scope `api` of a user who
may make the group (root, or an Owner/Maintainer of the parent group you give). In GitLab: avatar → **Edit profile →
Access tokens → Add new token**, scope `api`, short expiry. Revoke it after the project is created; the platform has
its own group token by then.

## One GitLab, four addresses

| Who | Address | Form field |
|---|---|---|
| The platform, your browser | `http://localhost:8929` | *Version control → GitLab URL* |
| Jenkins (network `citools`) | `http://gitlab:8929` | *Pipeline → GitLab URL seen from Jenkins* |
| ArgoCD in minikube `pay-mvp` | `http://192.168.77.1:8929` (this host on the `pay-mvp` network) | *CD → GitLab URL seen from ArgoCD* |
| Agent sandboxes (`kata-poc`) | `http://192.168.67.1:8929` (`localhost` swapped for `sandbox_host_address`, `infra/sandbox/README.md`) | — |

SSH is on port 2224; the platform uses HTTP only.

## Notes

- The container registry on `:5050` and `registry['token_realm']` come from an earlier setup; the platform does not
  use them (images go to `pay-registry`, `infra/deploy`).
- GitLab 17.5.2 answers 500 to `GET /merge_requests/:iid/diffs?per_page=…`; the platform falls back to `/changes`
  (`backend/app/services/code_host.py`).

## Data

Volumes `gitlab_gitlab_config`, `gitlab_gitlab_data` (all repositories), `gitlab_gitlab_logs`. **Not** in
`infra/backup/backup-data.sh`: losing `gitlab_gitlab_data` loses the projects' code. Back it up with GitLab's own
`docker compose exec gitlab gitlab-backup create` (writes to `/var/opt/gitlab/backups` in that volume; copy it off
together with `/etc/gitlab/gitlab-secrets.json`).

Until 2026-12-25 these files lived in another repository (`~/workspace/jarvis/gitlab`); the running container was
started from there under the same project name, so `docker compose` here manages it as is.
