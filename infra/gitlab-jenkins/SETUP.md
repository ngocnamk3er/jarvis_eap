# Connecting a project to the GitLab + Jenkins on this machine

The platform works without this (Code settings → "Local repository"). These steps switch the demo project to the
real GitLab CE (:8929) and Jenkins (:8080) already running in Docker.

Who can do what once it is set up:

| Who | Push branch | Open MR / comment | Approve | Merge into `main` |
|---|---|---|---|---|
| Agents (bot token, **Developer**) | yes | yes | yes (informational) | **no**: `main` is protected |
| Maintainer (a human) | yes | yes | yes | yes, once Jenkins is green |

## 1. GitLab (in the UI, as root)

1. Create group `jarvis-demo` and an **empty** project `pay-core` (untick "Initialize with a README").
2. Project → Settings → Access tokens → add a **project access token**: role **Developer**, scopes `api`,
   `write_repository`. This creates a bot user. Copy the token.
3. Project → Settings → Repository → Protected branches → `main`: *Allowed to merge* = Maintainers,
   *Allowed to push and merge* = **No one**.
4. Project → Settings → Merge requests → tick **Pipelines must succeed**.
5. Add the human reviewer (the tech lead) to the project as **Maintainer**.

Token creation has to be done in the UI: creating credentials from scripts was refused before (see
STAGING-CICD-NOTES.md).

## 2. Jarvis

1. Code & Reviews → Repository settings → GitLab: URL `http://localhost:8929`, path `jarvis-demo/pay-core`,
   paste the token, Save, Test.
2. Set up server workspaces. The workspaces are already git repos (from local mode), so this only re-points
   `origin`. The bot cannot create `main`, so push it once yourself as a maintainer:
   `git -C backend/data/workspaces/srv-nam-dev push -u origin main` (the report prints this command).
3. Add `infra/gitlab-jenkins/Jenkinsfile` to the repo root in that first push.

## 3. Jenkins

1. Credentials → add *Secret text* `jarvis-gitlab-status-token`: a token that can post commit statuses
   (the bot token from step 1.2 is enough).
2. New job `jarvis-demo-ci` from `job-config.xml`
   (`docker exec -i jenkins-jenkins-1 ... create-job` or New Item → Pipeline, then paste the trigger and SCM settings).
3. Copy the job's GitLab webhook URL + secret token into GitLab: Project → Settings → Webhooks, trigger
   *Push events*, URL `http://jenkins:8080/project/jarvis-demo-ci`.

## How the flow looks after that

DEV agent pushes `PAY-xxx-...` → webhook → Jenkins runs pytest → commit status on the MR → REVIEWER agent reads
diff + status (`mr_get`, `mr_diff`) and approves or requests changes → a maintainer merges in GitLab → Jarvis notices
the merge (Code view refresh, every 20 s) → the ticket thread waits for approval to start QA on the TEST server.

Deploy (merge → image → GitOps bump → ArgoCD) is not wired yet: it would reuse the existing Jenkinsfile stages of
jarvis-backend (build, push to :5050, kustomize bump in `jarvis-deploy`).
