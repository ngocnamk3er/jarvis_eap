# Jenkins

One Jenkins at `http://localhost:8080` for every project. The platform makes each project's credential
(`<key>-gitlab`) and jobs (`<key>-mr-ci`, `<key>-ci`, `<key>-promote`, reading their Jenkinsfiles from the
repository) when the project is created; nothing per project is made by hand here.

The image (`Dockerfile`) adds what the generated pipelines run: the Docker CLI + buildx (jobs build images on the
host's Docker through the mounted socket and push to `pay-registry` at `127.0.0.1:5001`), git, kustomize, and the
plugins (Git, Pipeline, Docker Pipeline, GitLab, stage view, **MCP Server** for `/mcp-server/mcp`).

## Start from scratch

```bash
cd infra/jenkins
docker network create citools 2>/dev/null || true     # shared with infra/gitlab: Jenkins reaches GitLab as "gitlab"
getent group docker                                   # its GID must be the one under group_add (973 on this machine)
docker compose up -d --build                          # the plugin layer downloads >100 MB: a while
docker compose exec jenkins cat /var/jenkins_home/secrets/initialAdminPassword
```

Then in `http://localhost:8080`:

1. Unlock with that password → **Install suggested plugins** → create your admin user.
2. **Manage Jenkins → Security**: keep *Jenkins' own user database*, sign-up off, *Logged-in users can do anything*,
   anonymous read off (what this machine has).
3. **Manage Jenkins → Users → Create User** `jarvis-agent`. Log in as it → its **Security** page → **API Token →
   Add new token** (`jarvis-mvp-mcp`) → copy it once. This user + token go into the new-project form (*CI → Jenkins*)
   and into *My Agent & MCPs* for the Jenkins MCP. Keep the token out of git.

```bash
curl -s -u jarvis-agent:<token> http://localhost:8080/whoAmI/api/json      # "name":"jarvis-agent"
curl -s -o /dev/null -w '%{http_code}\n' -u jarvis-agent:<token> http://localhost:8080/mcp-server/mcp   # not 404
```

## Things that must hold

- **uid 1000:** the jobs run their tools in `docker run` containers as uid 1000; the official image's `jenkins`
  user is 1000.
- **docker group:** `group_add` gives the `jenkins` user the host's `docker` group to use `/var/run/docker.sock`.
  On another machine put that machine's GID there.
- **GitLab address:** inside Jenkins GitLab is `http://gitlab:8929` (network `citools`), not `localhost`. That is the
  form's *Pipeline → GitLab URL seen from Jenkins*.
- **Network:** the image is built with `network: host` because this machine's Docker bridge is very slow to the
  internet (see the comment in `docker-compose.yml`).

## Data

Volume `jenkins_jenkins_home`: users, the `jarvis-agent` token, jobs, credentials, build history. Not in
`infra/backup/backup-data.sh`. Losing it means making `jarvis-agent` and its token again; jobs and credentials come
back with each project's setup **Retry** (Jenkins step).

Until 2026-12-25 these files lived in another repository (`~/workspace/jarvis/jenkins`); the running container was
started from there under the same project name, so `docker compose` here manages it as is.
