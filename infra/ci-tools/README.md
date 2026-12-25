# CI tools

What the Jenkins jobs of every project share. They mount this folder read-only at `/ci` in a throwaway
`jarvis-ci-tools:1` container (git + python, uid 1000):

```bash
docker build -t jarvis-ci-tools:1 infra/ci-tools        # once, on the machine Jenkins runs on
```

| Script | What it does |
|---|---|
| `set-tag.sh <env> <tag> <message>` | Points `overlays/<env>` of the GitOps repository at image tag `<tag>` (and `APP_VERSION`) and pushes; a rejected push starts again from the new tip. No change: exits 0 |
| `get-tag.sh <env>` | Prints the image tag `overlays/<env>` runs |

Both read the GitOps repository from `DEPLOY_URL` (credentials included, e.g.
`http://oauth2:<token>@gitlab:8929/shop/shop-deploy.git`). The platform writes the same repository when people add or
remove environments; Jenkins changes only the two version lines.
