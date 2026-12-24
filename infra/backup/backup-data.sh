#!/usr/bin/env bash
# Off-machine backup of backend/data (database, bare repos, workspaces, screenshots, earlier DB backups).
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

# 2. archive + encrypt
tar -C "$WORK/snap" -czf "$WORK/data.tar.gz" data
gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-file "$PASS_FILE" \
    --symmetric --cipher-algo AES256 -o "$WORK/push/$NAME" "$WORK/data.tar.gz"
SIZE=$(du -m "$WORK/push/$NAME" | cut -f1)
[ "$SIZE" -lt 95 ] || { echo "backup is ${SIZE} MB: over GitHub's 100 MB file limit" >&2; exit 1; }

# 3. push as the single commit of the backup branch
cat > "$WORK/push/README.md" <<EOF
# backup-data

Encrypted backup of \`backend/data\` (gpg AES-256), made $STAMP. Only the latest backup is kept on this branch.

    git clone --single-branch -b $BRANCH $REMOTE backup && cd backup
    gpg --batch --pinentry-mode loopback --passphrase-file ~/.config/jarvis-mvp/backup-passphrase -d $NAME | tar -xzf -
EOF
git -C "$WORK/push" init -q -b "$BRANCH"
git -C "$WORK/push" add -A
git -C "$WORK/push" -c user.name="jarvis-mvp backup" -c user.email="backup@jarvis.local" commit -q -m "Backup $STAMP"
git -C "$WORK/push" push -q -f "$REMOTE" "$BRANCH:$BRANCH"

# 4. verify from GitHub
git clone -q --depth 1 --single-branch -b "$BRANCH" "$REMOTE" "$WORK/check"
gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$PASS_FILE" -d "$WORK/check/$NAME" > "$WORK/check.tar.gz"
mkdir "$WORK/restored" && tar -C "$WORK/restored" -xzf "$WORK/check.tar.gz"
FILES=$(find "$WORK/restored" -type f | wc -l)
OK=$(sqlite3 "$WORK/restored/data/platform.db" "PRAGMA integrity_check")
PROJECT=$(sqlite3 "$WORK/restored/data/platform.db" "SELECT id FROM projects LIMIT 1")
echo "pushed $NAME (${SIZE} MB) to $BRANCH; verified from GitHub: $FILES files, db $OK, project $PROJECT"
