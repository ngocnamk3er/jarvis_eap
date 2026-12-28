# infra: what the platform runs on

Everything the platform needs besides its own code (`backend/`, `frontend/`). The backend does not read these
folders while it runs; they are the recipe to set the machine up again, and their `.env` files hold the secrets.
Nothing here is per project (a project with Docker as CD needs no `deploy`: the platform runs its containers on this
machine's Docker): the platform makes each project's repositories, Jenkins jobs, ArgoCD ApplicationSet
and sandboxes itself when the project is created.

| Folder | What | Where it runs | Restarts by itself |
|---|---|---|---|
| [postgres](postgres/README.md) | The platform's database and the agents' checkpoints (`jarvis-postgres`) | `127.0.0.1:5433` | yes |
| [gitlab](gitlab/README.md) | GitLab CE 17.5.2: code and GitOps repositories | `localhost:8929` (SSH 2224) | yes |
| [jenkins](jenkins/README.md) | Jenkins + MCP Server plugin: MR CI, CI, release jobs. Only for projects that pick Jenkins as CI (the default, Platform build, needs none) | `localhost:8080` | yes |
| [deploy](deploy/README.md) | minikube `pay-mvp` with ArgoCD, and the image registry `pay-registry` | ArgoCD `https://192.168.77.2:30443`, registry push `127.0.0.1:5001` | registry yes; cluster `minikube start` |
| [sandbox](sandbox/README.md) | minikube `kata-poc`: a locked-down sandbox pod per agent, sandbox router, workspace image, Preview | router `192.168.67.2:30880` | no: `minikube start` + remount `/dev/shm` |
| [mermaid](mermaid/README.md) | Mermaid MCP (BA, DEV check their diagrams) | `127.0.0.1:1122/mcp` | yes |
| [drawio](drawio/README.md) | draw.io MCP (BA, DEV make `.drawio`) and the viewer of the Specification page | MCP `127.0.0.1:3001/mcp`, viewer `127.0.0.1:8095` | yes |
| [playwright](playwright/README.md) | Playwright MCP: a headless browser the TESTER drives on the environments | `127.0.0.1:8931/mcp` | yes |
| [penpot](penpot/README.md) | Penpot + its MCP (BA draws wireframes), and the bridge tab | UI `localhost:9001`, MCP `127.0.0.1:4401/mcp` | Penpot yes; bridge no (`node bridge.mjs`) |
| [backup](backup/backup-data.sh) | Encrypted backup of the database, `backend/data` and every `.env` to the GitHub branch `backup-data` | run by hand | — |

Most of these listen on loopback only. **GitLab** (8929, 2224, 5050) and **Jenkins** (8080, 50000) listen on all
interfaces: GitLab has to, since ArgoCD and the sandboxes reach it at this host's address on the minikube networks
(`192.168.77.1`, `192.168.67.1`); Jenkins does not need to. Keep the machine's firewall closed to the LAN for them,
or bind them to those addresses.

## Setting up a machine from nothing

In this order (each README has the commands):

1. **postgres**: write `.env`, `docker compose up -d`; put `DATABASE_URL` in `backend/.env`.
2. **gitlab**, then **jenkins**: `docker network create citools` once, both `docker compose up -d`; in Jenkins make
   the user `jarvis-agent` and its API token.
3. **deploy**: minikube `pay-mvp`, `pay-registry` on it at `192.168.77.250`, ArgoCD, the ArgoCD account `jarvis` and
   its token in `deploy/.env`.
4. **sandbox**: minikube `kata-poc` (no Kata since 2026-12-28), agent-sandbox, the router (token in `sandbox/.env` and
   `backend/.env`), the workspace image; connect `kata-poc` to the `pay-mvp` network (`--ip 192.168.77.3`).
5. **mermaid**, **drawio**, **playwright** (before creating a Dev project: the TESTER's browser), and **penpot** if
   the projects use it.
6. The platform: `backend/.env` (model key, `DATABASE_URL`, `SANDBOX_ROUTER_TOKEN`), backend, Jira MCP, frontend:
   `README.md` at the top and `docs/HANDOVER.md`, section 3, which also has the order after every reboot.

With a backup, step 0 is restoring the `.env` files and the database from it (`docs/HANDOVER.md`, section 7).

## Secrets: the `.env` files

Never in git (`.gitignore`), mode 600, copied encrypted by `backup/backup-data.sh`.

| File | Holds |
|---|---|
| `postgres/.env` | `POSTGRES_PASSWORD` |
| `deploy/.env` | `ARGOCD_TOKEN` (account `jarvis`: may create applicationsets and repositories) |
| `sandbox/.env` | `SANDBOX_ROUTER_TOKEN` (the same value is in `backend/.env`) |
| `penpot/.env` | `PENPOT_SECRET_KEY`, the bot account and its MCP key |

How to generate or change each self-made one: `docs/HANDOVER.md`, section 7, "Secret tự sinh".

Tokens kept elsewhere: the Jenkins `jarvis-agent` token lives in Jenkins (and in each project's settings once used);
a GitLab setup token is used once at project creation and should be revoked after.

## Data and what the backup covers

| Data | Where | In `backup-data.sh` |
|---|---|---|
| Projects, tickets, chats, agent checkpoints | volume `jarvis-pgdata` | yes (`pg_dump`) |
| Every `.env` | the folders above, `backend/.env` | yes (encrypted) |
| Repositories (code + GitOps) | volume `gitlab_gitlab_data` | **no**: `gitlab-backup create`, see [gitlab](gitlab/README.md) |
| Jenkins users, token, jobs, build history | volume `jenkins_jenkins_home` | no (jobs come back with the project setup's Retry) |
| Agent workspaces | PVCs in `kata-poc`, namespace `jarvis-ws` | no (the code is in GitLab) |
| Images | volume `pay-registry-data` | no (CI builds them again) |
| Penpot designs | Penpot's volumes | no |
