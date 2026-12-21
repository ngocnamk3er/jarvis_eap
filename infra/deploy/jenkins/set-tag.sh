#!/bin/sh
# set-tag.sh <env> <tag> <message>: point overlays/<env> at image tag <tag> and push the GitOps repo.
# Runs in a throwaway container with the bare GitOps repo mounted at /deploy.git.
set -eu
env="$1"; tag="$2"; msg="$3"
case "$tag" in *[!0-9a-f]*|"") echo "bad tag: $tag"; exit 1;; esac
git clone -q /deploy.git /tmp/d && cd /tmp/d
f="overlays/$env/kustomization.yaml"
sed -i -E "s/^( *newTag: ).*/\1\"$tag\"/; s/^( *- APP_VERSION=).*/\1$tag/" "$f"
git add "$f"
if git diff --cached --quiet; then echo "$env already runs $tag"; exit 0; fi
git -c user.name="jenkins" -c user.email="jenkins@jarvis.local" commit -qm "$msg"
git push -q origin HEAD:main
echo "GitOps: $env -> $tag ($(git rev-parse --short HEAD)); ArgoCD rolls it out within ~15 s"
