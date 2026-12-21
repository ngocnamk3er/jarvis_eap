#!/bin/sh
# get-tag.sh <env>: print the image tag overlays/<env> runs.
set -eu
git clone -q /deploy.git /tmp/d && sed -n -E 's/^ *newTag: "?([0-9a-f]+)"?/\1/p' "/tmp/d/overlays/$1/kustomization.yaml"
