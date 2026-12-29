"""The starter app a new code repository gets when the platform creates it: a small Python web service with no
dependencies that fits the generated pipeline as it comes (tests with pytest in python:3.13-slim, a Dockerfile at the
root, the port and health check path of the form). Each environment sets APP_ENV and APP_VERSION (the GitOps
overlay), which the service shows, so a deploy can be checked at a glance. The team replaces it with the real
product.
"""
from __future__ import annotations

import json


def files(name: str, key: str, port: int, health_path: str, ci: str = "jenkins") -> dict[str, str]:
    title = json.dumps(name)  # a Python string literal, safe for any project name
    ci_note = ("Every merge request commit is tested by the Jarvis platform (status `jarvis-ci` on the commit); every "
               "merge to\n`main` is tested, built and deployed by it. Builds and logs: Deployments in Jarvis."
               if ci == "builtin" else
               f"Every merge request commit is tested by Jenkins (`{key.lower()}-mr-ci`, status `jenkins-ci` on the "
               f"commit); every merge to\n`main` is built and deployed by `{key.lower()}-ci` once the merge request "
               "\"Add CI pipeline\" is merged.")
    k = key.lower()
    health = "/" + health_path.lstrip("/")
    return {
        "app.py": f'''"""{name.replace('"', "'")}: starter service made by Jarvis with the project. GET {health} tells which
environment and version run. Replace it with the real product."""
import html
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

NAME = {title}
HEALTH_PATH = {json.dumps(health)}


def health() -> dict:
    return {{"status": "ok", "env": os.environ.get("APP_ENV", "local"), "version": os.environ.get("APP_VERSION", "dev")}}


def page() -> str:
    h = health()
    return (f"<!doctype html><title>{{html.escape(NAME)}}</title><h1>{{html.escape(NAME)}}</h1>"
            f"<p>Environment <b>{{html.escape(h['env'])}}</b>, version <code>{{html.escape(h['version'])}}</code></p>")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == HEALTH_PATH:
            body, kind = json.dumps(health()).encode(), "application/json"
        elif self.path == "/":
            body, kind = page().encode(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "{port}"))), Handler).serve_forever()
''',
        "test_app.py": '''import app


def test_health_reports_env_and_version(monkeypatch):
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("APP_VERSION", "abc1234")
    assert app.health() == {"status": "ok", "env": "dev", "version": "abc1234"}


def test_page_shows_the_version(monkeypatch):
    monkeypatch.setenv("APP_VERSION", "abc1234")
    assert "abc1234" in app.page()
''',
        "Dockerfile": f'''FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE {port}
CMD ["python", "-u", "app.py"]
''',
        "requirements.txt": "# Python packages the app and its tests need, one per line. CI installs them before the tests\n"
                            "# and the Dockerfile into the image.\n",
        ".dockerignore": ".git\n__pycache__\n.pytest_cache\ntest_*.py\ndocs\n",
        ".gitignore": "__pycache__/\n.pytest_cache/\n",
        "README.md": f'''# {name}

Starter service made by Jarvis with the project: `python app.py` serves on :{port}; `GET {health}` returns
`{{"status", "env", "version"}}` (the platform's Deployments page reads it). Tests: `python -m pytest -q`.
Dependencies go in `requirements.txt` (none yet): CI installs it before the tests and the Dockerfile into the image.

{ci_note}

The product's specification is in `docs/spec/` (kept by the BA agent; spec and code are merged together).
''',
        "docs/spec/README.md": f'''# {name}: specification

The source of truth for how the product behaves. The BA agent keeps it up to date with each story, on the story's
branch, so spec and code are reviewed and merged together in one merge request.

## Contents

No spec yet: the first story adds its file here, one line each, e.g.
`- [Expenses](expenses.md): add, list and delete expenses (R-EXP-*)`.

## Conventions

- One Markdown file per feature area. Rules have IDs `R-<AREA>-<n>` (R-EXP-1, R-EXP-2...); an ID is never reused.
- Acceptance criteria refer to the rules they check. API: method, path, request, responses with status codes.
- Diagrams: ```mermaid blocks in the text; larger ones (architecture, deployment) as `diagrams/*.drawio`.
- Every change adds a line to [changelog.md](changelog.md).
''',
        "docs/spec/changelog.md": "# Spec changelog\n\nOne line per change, newest last: date, ticket, what changed.\n\n"
                                  "- Spec started (empty), with the project.\n",
    }


def gitops_readme(name: str, key: str, cd: str = "argocd") -> str:
    k = key.lower()
    runs = (f"The Jarvis platform runs each overlay as a Docker container `jarvis-{k}-<env>` on its machine (the image, "
            "version and port of the overlay; `base/` is not used by Docker, it is there should the project move to a "
            "cluster).") if cd == "docker" else f"ArgoCD's ApplicationSet `{k}` turns every overlay into an app."
    return f"""# {name}: GitOps

`base/` is the service; each `overlays/<env>/` is one environment, written by the Jarvis platform (Deployments →
Environments). Jenkins (`{k}-ci`, `{k}-promote`) changes only the version lines. {runs}
"""
