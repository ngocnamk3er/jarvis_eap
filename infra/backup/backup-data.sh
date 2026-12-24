#!/usr/bin/env bash
# Off-machine backup of backend/data (database, bare repos, workspaces, screenshots, earlier DB backups), plus a
# second file of what lives elsewhere and cannot be rebuilt from git ("extras"):
#   - every .env of the repo (secrets: model keys, Penpot MCP key, ...), at its path in the repo;
#   - Penpot: a pg_dump of its database and a tar of its assets volume (the designs);
#   - Jenkins: configuration, users, credentials (+ the secrets that decrypt them), job configs, plugin list;
#   - GitLab: a git bundle (all branches) of each GitLab project's repository and of its GitOps repository, read
#     with the token the project has in the database. GitLab itself (13 GB) is not copied: it is rebuilt by
#     infra/shop/setup-gitlab.sh, which pushes these bundles back (RESTORE_DIR).
#
# 1. snapshot: the live SQLite database through its backup API (consistent while the backend runs), the rest copied
#    as is, minus what can be reinstalled (.venv, node_modules, caches);
# 2. tar + gzip, then gpg AES-256 with the passphrase in $PASS_FILE: nothing in it is readable on GitHub;
# 3. pushed as the only commit of branch `backup-data` of the GitHub repo (force-push: only the latest backup is
#    kept, so the repo does not grow);
# 4. verified: fetched back, decrypted, archive listed, database integrity-checked.
#
# Restore: see docs/HANDOVER.md, "Sao lưu".
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DATA="$ROOT/backend/data"
REMOTE="${BACKUP_REMOTE:-git@github.com:ngocnamk3er/jarvis_eap.git}"
BRANCH="${BACKUP_BRANCH:-backup-data}"
PASS_FILE="${BACKUP_PASS_FILE:-$HOME/.config/jarvis-mvp/backup-passphrase}"
STAMP="$(date +%Y-%m-%d-%H%M)"
NAME="jarvis-mvp-data-$STAMP.tar.gz.gpg"
EXTRAS="jarvis-mvp-extras-$STAMP.tar.gz.gpg"

[ -d "$DATA" ] || { echo "no $DATA" >&2; exit 1; }
if [ ! -s "$PASS_FILE" ]; then
  mkdir -p "$(dirname "$PASS_FILE")" && chmod 700 "$(dirname "$PASS_FILE")"
  (umask 077 && python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$PASS_FILE")
  echo "new passphrase written to $PASS_FILE (copy it to your password manager)"
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/snap/data" "$WORK/push"

# 1. snapshot
tar -C "$DATA" --exclude=.venv --exclude=node_modules --exclude=__pycache__ --exclude=.pytest_cache \
    --exclude=./platform.db --exclude=./platform.db-journal --exclude=./platform.db-wal --exclude=./platform.db-shm \
    --exclude=./checkpoints.sqlite --exclude=./checkpoints.sqlite-wal --exclude=./checkpoints.sqlite-shm \
    -cf - . | tar -C "$WORK/snap/data" -xf -
sqlite3 "$DATA/platform.db" ".backup '$WORK/snap/data/platform.db'"
# agent conversations (LangGraph checkpoints), written live in WAL mode
[ ! -f "$DATA/checkpoints.sqlite" ] || sqlite3 "$DATA/checkpoints.sqlite" ".backup '$WORK/snap/data/checkpoints.sqlite'"

# 1b. extras
X="$WORK/xsnap/extras"
mkdir -p "$X/env" "$X/penpot" "$X/gitlab"
(cd "$ROOT" && find . -name .env -not -path '*/node_modules/*' -not -path './backend/data/*' -not -path '*/.venv/*' \
   -exec cp --parents {} "$X/env/" \;)
echo "extras: .env files: $(cd "$X/env" && find . -type f | sed 's|^\./||' | tr '\n' ' ')"
if docker ps --format '{{.Names}}' | grep -qx penpot-penpot-postgres-1; then
  docker exec penpot-penpot-postgres-1 pg_dump -U penpot -Fc penpot > "$X/penpot/penpot.dump"
  docker run --rm -v penpot_penpot_assets:/a:ro alpine tar -C /a -cf - . > "$X/penpot/assets.tar"
  echo "extras: penpot database + assets"
else
  echo "extras: Penpot is not running, its designs are NOT in this backup" >&2
fi
# Jenkins: its configuration, users (API tokens), credentials with the keys that decrypt them, and each job's
# config.xml; no build history, plugins or caches. plugins.txt (name:version) reinstalls the plugins.
mkdir -p "$X/jenkins"
if docker ps --format '{{.Names}}' | grep -qx jenkins-jenkins-1; then
  docker exec jenkins-jenkins-1 sh -c 'cd /var/jenkins_home && tar -cf - --exclude="jobs/*/builds" \
      --exclude="jobs/*/workspace*" --exclude="jobs/*/lastStable" --exclude="jobs/*/lastSuccessful" \
      --exclude="jobs/*/nextBuildNumber" --exclude="jobs/*/scm-polling.log" \
      *.xml users secrets jobs' > "$X/jenkins/home.tar"
  docker exec jenkins-jenkins-1 sh -c 'cd /var/jenkins_home/plugins && for m in */META-INF/MANIFEST.MF; do
      n=${m%%/*}; v=$(sed -n "s/^Plugin-Version: //p" "$m" | tr -d "\r"); echo "$n:$v"; done' > "$X/jenkins/plugins.txt"
  echo "extras: jenkins ($(wc -l < "$X/jenkins/plugins.txt") plugins listed)"
else
  echo "extras: Jenkins is not running, it is NOT in this backup" >&2
fi
# GitLab repositories of the projects that use GitLab; the token goes through git's environment, not argv or URLs
python3 - "$WORK/snap/data/platform.db" <<'PY' > "$WORK/gitlab-repos"
import json, sqlite3, sys
from urllib.parse import urlparse
db = sqlite3.connect(sys.argv[1])
for base, path, token, deploy in db.execute(
        "SELECT git_base_url, git_project_path, git_token, deploy_json FROM projects WHERE git_mode = 'gitlab'"):
    repos = [path]
    gitops = (json.loads(deploy or "{}") or {}).get("gitops_repo", "")
    if gitops.startswith(base.rstrip("/") + "/"):
        repos.append(urlparse(gitops).path.strip("/").removesuffix(".git"))
    for r in repos:
        print(base.rstrip("/"), r, token)
PY
while read -r base repo token; do
  auth=$(printf 'oauth2:%s' "$token" | base64 -w0)
  out="$X/gitlab/$(echo "$repo" | tr / _).bundle"
  if GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="Authorization: Basic $auth" \
       git clone -q --mirror "$base/$repo.git" "$WORK/mirror" && git -C "$WORK/mirror" bundle create -q "$out" --all; then
    echo "extras: gitlab $repo"
  else
    echo "extras: could not read $base/$repo, it is NOT in this backup" >&2
  fi
  rm -rf "$WORK/mirror"
done < "$WORK/gitlab-repos"
rm -f "$WORK/gitlab-repos"

# 2. archive + encrypt (two files: each must stay under GitHub's 100 MB limit)
seal() {  # seal <dir> <member> <out>
  tar -C "$1" -czf "$WORK/$2.tar.gz" "$2"
  gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-file "$PASS_FILE" \
      --symmetric --cipher-algo AES256 -o "$WORK/push/$3" "$WORK/$2.tar.gz"
  rm -f "$WORK/$2.tar.gz"
  local size; size=$(du -m "$WORK/push/$3" | cut -f1)
  [ "$size" -lt 95 ] || { echo "$3 is ${size} MB: over GitHub's 100 MB file limit" >&2; exit 1; }
}
seal "$WORK/snap" data "$NAME"
seal "$WORK/xsnap" extras "$EXTRAS"
SIZE=$(du -cm "$WORK/push/"*.gpg | tail -1 | cut -f1)

# 3. push as the single commit of the backup branch
cat > "$WORK/push/README.md" <<EOF
# backup-data

Encrypted backup (gpg AES-256), made $STAMP. Only the latest backup is kept on this branch.

- \`$NAME\`: \`backend/data\`.
- \`$EXTRAS\`: .env files, Penpot database + assets, GitLab repository bundles.

    git clone --single-branch -b $BRANCH $REMOTE backup && cd backup
    for f in *.gpg; do gpg --batch --pinentry-mode loopback --passphrase-file ~/.config/jarvis-mvp/backup-passphrase -d "\$f" | tar -xzf -; done

Then follow docs/HANDOVER.md, "Sao lưu".
EOF
git -C "$WORK/push" init -q -b "$BRANCH"
git -C "$WORK/push" add -A
git -C "$WORK/push" -c user.name="jarvis-mvp backup" -c user.email="backup@jarvis.local" commit -q -m "Backup $STAMP"
git -C "$WORK/push" push -q -f "$REMOTE" "$BRANCH:$BRANCH"

# 4. verify from GitHub
git clone -q --depth 1 --single-branch -b "$BRANCH" "$REMOTE" "$WORK/check"
mkdir "$WORK/restored"
for f in "$NAME" "$EXTRAS"; do
  gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$PASS_FILE" -d "$WORK/check/$f" | tar -C "$WORK/restored" -xzf -
done
for b in "$WORK/restored/extras/gitlab/"*.bundle; do [ -e "$b" ] && git bundle verify -q "$b" >/dev/null; done
FILES=$(find "$WORK/restored" -type f | wc -l)
OK=$(sqlite3 "$WORK/restored/data/platform.db" "PRAGMA integrity_check")
PROJECT=$(sqlite3 "$WORK/restored/data/platform.db" "SELECT id FROM projects LIMIT 1")
echo "pushed $NAME + $EXTRAS (${SIZE} MB) to $BRANCH; verified from GitHub: $FILES files, db $OK, project $PROJECT"
