# The throwaway container Jenkins jobs run git in (set-tag.sh, get-tag.sh, clones): git + python, as uid 1000 like
# Jenkins. Build once on the Jenkins host:  docker build -t jarvis-ci-tools:1 infra/ci-tools
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/* \
 && git config --system safe.directory '*'
USER 1000:1000
