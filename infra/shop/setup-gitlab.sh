#!/usr/bin/env bash
# Set up GitLab for SHOP and connect it to Jenkins and ArgoCD. Run once, from this directory:
#   ADMIN_TOKEN_FILE=<file with a GitLab root token, scope api> JENKINS_AUTH=<user:api-token> ./setup-gitlab.sh
# Makes group `shop` with projects shop-demo (code, starter app on main) and shop-deploy (GitOps, base on main),
# protects main, adds a group access token (Developer) for Jarvis/Jenkins/ArgoCD, the Jenkins credential
# `shop-gitlab-token`, the GitLab -> Jenkins push webhook of shop-mr-ci and ArgoCD's repository secret.
# The Developer token is written to $OUT_DIR/shop-gitlab-developer.token (mode 600), never printed.
# On a new machine, RESTORE_DIR=<backup>/extras/gitlab pushes the backed-up repositories (all branches) instead of
# the starter code.
set -euo pipefail
cd "$(dirname "$0")"
GITLAB=${GITLAB:-http://localhost:8929}
JENKINS=${JENKINS:-http://localhost:8080}
OUT_DIR=${OUT_DIR:-.}
RESTORE_DIR=${RESTORE_DIR:-}
ADMIN=$(cat "${ADMIN_TOKEN_FILE:?file with a GitLab root token}")
: "${JENKINS_AUTH:?user:api-token of a Jenkins admin}"
umask 077

api() {  # api METHOD PATH [curl args...] -> JSON body; fails on HTTP errors
  local m=$1 p=$2; shift 2
  curl -sS -f -X "$m" -H "PRIVATE-TOKEN: $ADMIN" "$GITLAB/api/v4$p" "$@"
}
json() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }

# 1. Group and projects
gid=$(api GET "/groups?search=shop" | json "next((g['id'] for g in d if g['full_path']=='shop'), '')")
[ -n "$gid" ] || gid=$(api POST /groups --data-urlencode name=shop --data-urlencode path=shop -d visibility=private | json "d['id']")
echo "group shop: $gid"
project() {  # project <path> [extra form fields...] -> id
  local path=$1; shift
  local id
  id=$(api GET "/projects/shop%2F$path" 2>/dev/null | json "d['id']" || true)
  [ -n "$id" ] || id=$(api POST /projects -d "namespace_id=$gid" --data-urlencode "name=$path" --data-urlencode "path=$path" \
    -d visibility=private -d initialize_with_readme=false "$@" | json "d['id']")
  echo "$id"
}
app_id=$(project shop-demo -d only_allow_merge_if_pipeline_succeeds=true)
deploy_id=$(project shop-deploy)
echo "projects: shop-demo $app_id, shop-deploy $deploy_id"

# 2. First commit of each (skipped when main exists)
seed() {  # seed <project path> <dir>
  local path=$1 dir=$2 tmp
  if api GET "/projects/shop%2F$path/repository/branches/main" >/dev/null 2>&1; then echo "$path: main exists"; return; fi
  if [ -n "$RESTORE_DIR" ] && [ -f "$RESTORE_DIR/shop_$path.bundle" ]; then
    tmp=$(mktemp -d)
    git clone -q --bare "$RESTORE_DIR/shop_$path.bundle" "$tmp/repo.git"
    git -C "$tmp/repo.git" push -q "${GITLAB/:\/\//://oauth2:$ADMIN@}/shop/$path.git" --all
    git -C "$tmp/repo.git" push -q "${GITLAB/:\/\//://oauth2:$ADMIN@}/shop/$path.git" --tags
    rm -rf "$tmp"
    echo "$path: restored from the backup"
    return
  fi
  tmp=$(mktemp -d)
  cp -r "$dir"/. "$tmp"/
  git -C "$tmp" init -q -b main
  git -C "$tmp" add -A
  git -C "$tmp" -c user.name="Jarvis setup" -c user.email=setup@jarvis.local commit -qm "Initial commit"
  git -C "$tmp" push -q "${GITLAB/:\/\//://oauth2:$ADMIN@}/shop/$path.git" main
  rm -rf "$tmp"
  echo "$path: pushed main"
}
seed shop-demo starter
deploy_src=$(mktemp -d); cp -r gitops/base "$deploy_src/"
cat > "$deploy_src/README.md" <<'EOF'
# shop-deploy

GitOps repository of the SHOP project. `base/` is the service; each `overlays/<env>/` is one environment, written by
the platform (Deployments → Environments). Jenkins (`shop-ci`, `shop-promote`) changes only the version lines.
ArgoCD's ApplicationSet `shop` turns every overlay into app `shop-<env>` in namespace `shop-<env>`.
EOF
seed shop-deploy "$deploy_src"; rm -rf "$deploy_src"

# 3. main: code merges only through merge requests (Maintainers merge); GitOps main takes pushes from Developers
protect() {  # protect <id> <push level> <merge level>
  api DELETE "/projects/$1/protected_branches/main" >/dev/null 2>&1 || true
  api POST "/projects/$1/protected_branches" -d name=main -d "push_access_level=$2" -d "merge_access_level=$3" >/dev/null
}
protect "$app_id" 0 40
protect "$deploy_id" 30 30
echo "main protected"

# 4. Group access token for Jarvis, Jenkins and ArgoCD (Developer: push branches, open MRs, post statuses; no merge)
TOKEN_FILE="$OUT_DIR/shop-gitlab-developer.token"
if [ ! -s "$TOKEN_FILE" ]; then
  api POST "/groups/$gid/access_tokens" --data-urlencode name=jarvis-shop -d access_level=30 \
    -d "scopes[]=api" -d "scopes[]=write_repository" -d "expires_at=$(date -d '+364 days' +%F)" | json "d['token']" > "$TOKEN_FILE"
  echo "group token jarvis-shop written to $TOKEN_FILE"
fi
DEV=$(cat "$TOKEN_FILE")

# 5. Jenkins: credential shop-gitlab-token, and an API token for GitLab's webhook
python3 - "$DEV" > /tmp/shop-cred.json <<'EOF'
import json, sys
print(json.dumps({"": "0", "credentials": {"scope": "GLOBAL", "id": "shop-gitlab-token", "secret": sys.argv[1],
      "description": "GitLab group shop, Developer token (jarvis-shop)",
      "$class": "org.jenkinsci.plugins.plaincredentials.impl.StringCredentialsImpl"}}))
EOF
curl -sS -f -o /dev/null -u "$JENKINS_AUTH" -X POST "$JENKINS/credentials/store/system/domain/_/createCredentials" \
  --data-urlencode "json@/tmp/shop-cred.json" \
  || curl -sS -f -o /dev/null -u "$JENKINS_AUTH" -X POST \
       "$JENKINS/credentials/store/system/domain/_/credential/shop-gitlab-token/updateSubmit" \
       --data-urlencode "json@/tmp/shop-cred.json" \
  && echo "Jenkins credential shop-gitlab-token set"
rm -f /tmp/shop-cred.json
hook_token=$(curl -sS -f -u "$JENKINS_AUTH" -X POST \
  "$JENKINS/me/descriptorByName/jenkins.security.ApiTokenProperty/generateNewToken" --data-urlencode newTokenName=shop-gitlab-webhook \
  | json "d['data']['tokenValue']")
jenkins_user=${JENKINS_AUTH%%:*}
if ! api GET "/projects/$app_id/hooks" | json "any('/project/shop-mr-ci' in h['url'] for h in d)" | grep -q True; then
  api POST "/projects/$app_id/hooks" --data-urlencode "url=http://$jenkins_user:$hook_token@jenkins:8080/project/shop-mr-ci" \
    -d push_events=true -d enable_ssl_verification=false >/dev/null
fi
echo "webhook shop-demo -> Jenkins shop-mr-ci"

# 6. ArgoCD reads shop-deploy with the Developer token
kubectl --context pay-mvp -n argocd apply -f - <<EOF
apiVersion: v1
kind: Secret
metadata:
  name: repo-shop-deploy
  namespace: argocd
  labels: {argocd.argoproj.io/secret-type: repository}
stringData:
  type: git
  url: http://192.168.77.1:8929/shop/shop-deploy.git
  username: oauth2
  password: "$DEV"
EOF
kubectl --context pay-mvp apply -f argocd/appset.yaml

# 7. First build (image only; no environment yet)
curl -sS -f -o /dev/null -u "$JENKINS_AUTH" -X POST "$JENKINS/job/shop-ci/buildWithParameters" -d DEPLOY_ENVS=
echo "shop-ci started: $JENKINS/job/shop-ci/"
