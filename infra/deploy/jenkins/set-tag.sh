#!/bin/sh
# set-tag.sh <env> <tag> <message>: point overlays/<env> at image tag <tag> and push the GitOps repo.
# Runs in a throwaway container with the bare GitOps repo mounted at /deploy.git, or with DEPLOY_URL set to the
# repository's URL (credentials included) when it lives on GitLab. The platform also commits there (adding or removing
# environments), so a rejected push starts again from the new tip.
set -eu
env="$1"; tag="$2"; msg="$3"
case "$tag" in *[!0-9a-f]*|"") echo "bad tag: $tag"; exit 1;; esac
for attempt in 1 2 3; do
  rm -rf /tmp/d
  git clone -q "${DEPLOY_URL:-/deploy.git}" /tmp/d && cd /tmp/d
  f="overlays/$env/kustomization.yaml"
  [ -f "$f" ] || { echo "no environment $env (overlays/$env is missing)"; exit 1; }
  sed -i -E "s/^( *newTag: ).*/\1\"$tag\"/; s/^( *- APP_VERSION=).*/\1$tag/" "$f"
  git add "$f"
  if git diff --cached --quiet; then echo "$env already runs $tag"; exit 0; fi
  git -c user.name="jenkins" -c user.email="jenkins@jarvis.local" commit -qm "$msg"
  if git push -q origin HEAD:main; then
    echo "GitOps: $env -> $tag ($(git rev-parse --short HEAD)); ArgoCD rolls it out within ~15 s"
    exit 0
  fi
  echo "push rejected (attempt $attempt), retrying"
  cd /
done
echo "could not push to the GitOps repo"; exit 1
