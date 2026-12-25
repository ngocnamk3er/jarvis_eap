#!/bin/sh
# get-tag.sh <env>: print the image tag overlays/<env> runs (repository: DEPLOY_URL).
set -eu
git clone -q "${DEPLOY_URL:?set DEPLOY_URL to the GitOps repository}" /tmp/d && sed -n -E 's/^ *newTag: "?([0-9a-f]+)"?/\1/p' "/tmp/d/overlays/$1/kustomization.yaml"
