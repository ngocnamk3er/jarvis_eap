"""Project templates: what a new project is made of, chosen once when it is created.

A template lists slots (kinds of tool: tickets, version control, CI, CD, browser...) and the role agents it starts
with. For each slot the creator picks one provider and fills in its fields. A provider is either built into the
platform ("builtin": its fields go to the project row or the deploy config) or an MCP server ("mcp": it becomes a
row of project_tools, given to the agents of the roles listed on it).

The tools are fixed for the project's life: nothing here can be switched to another provider later, only its
credentials renewed. Templates live in code for now.
"""

from __future__ import annotations

from typing import Any

from app.db import JENKINS_READ_TOOLS, PLAYWRIGHT_BLOCKED_TOOLS


def _f(key: str, label: str, kind: str = "text", *, required: bool = True, default: str = "",
       placeholder: str = "", help: str = "", cd_only: bool = False,
       skip_when: dict[str, str] | None = None) -> dict[str, Any]:
    """A field the creator fills in. kind: text | url | secret. Defaults may use {key} (the project key,
    lower case). cd_only: a pipeline field that matters only when the project deploys (a CD tool is picked).
    skip_when: {slot: provider}: the field is not asked when that provider is picked (the platform fills it in)."""
    out = {"key": key, "label": label, "kind": kind, "required": required, "default": default,
           "placeholder": placeholder, "help": help}
    if cd_only:
        out["cd_only"] = True
    if skip_when:
        out["skip_when"] = skip_when
    return out


# The pipeline a Dev project is made with: how its code is tested and built, and (with CD) the base of the GitOps
# repository. With the platform's own CI (services/builder.py) that is all; with Jenkins (services/pipeline.py) it
# also becomes Jenkinsfiles in the code repository and Jenkins jobs that read them from there.
# What the tests get: pytest, plus the repository's requirements.txt when there is one (the starter app has one).
DEFAULT_TEST_COMMAND = ("pip install -q --user pytest && { [ ! -f requirements.txt ] || pip install -q --user -r "
                        "requirements.txt; } && python -m pytest -q -p no:cacheprovider")

PIPELINE = {
    "requires": {},  # every CI tool has one
    "fields": [
        _f("jenkins_gitlab_url", "GitLab URL seen from Jenkins", "url", required=False,
           placeholder="same as the GitLab URL",
           help="Where Jenkins reaches GitLab, if not at the same address (e.g. http://gitlab:8929 when both run in "
                "Docker)", skip_when={"ci": "builtin"}),
        _f("mr_job", "Merge request test job", default="{key}-mr-ci", skip_when={"ci": "builtin"}),
        _f("test_image", "Test image", default="python:3.13-slim",
           help="The Docker image the tests run in, with the repository as the working directory"),
        _f("test_command", "Test command", default=DEFAULT_TEST_COMMAND,
           help="Runs in the test image as a user without root; requirements.txt is installed when the repository has one"),
        _f("dockerfile", "Dockerfile", default="Dockerfile", help="Path in the repository; the build context is its folder"),
        # With Docker the image stays on the machine Jenkins built it on, where the platform runs it: no registry.
        _f("registry", "Image registry (Jenkins pushes to)", default="127.0.0.1:5001", cd_only=True,
           skip_when={"cd": "docker"}),
        _f("registry_pull", "Image registry (the cluster pulls from)", default="192.168.77.250:5000", cd_only=True,
           skip_when={"cd": "docker"}),
        _f("app_port", "Port the app listens on", default="8080", cd_only=True),
        _f("health_path", "Health check path", default="/health", cd_only=True),
    ],
}


DEFAULT_ENVIRONMENTS = [
    {"name": "dev", "auto_deploy": True, "promote_from": "", "qa": False, "protected": False, "approver_roles": [],
     "replicas": 1},
    {"name": "test", "auto_deploy": False, "promote_from": "dev", "qa": True, "protected": False,
     "approver_roles": [], "replicas": 1},
    {"name": "staging", "auto_deploy": False, "promote_from": "test", "qa": False, "protected": False,
     "approver_roles": [], "replicas": 1},
    {"name": "production", "auto_deploy": False, "promote_from": "staging", "qa": False, "protected": True,
     "approver_roles": ["TECH_LEAD", "PO"], "replicas": 2},
]

# With Docker each environment is one container (no replicas).
DOCKER_ENVIRONMENTS = [{**e, "replicas": 1} for e in DEFAULT_ENVIRONMENTS]

TICKET_SLOT = {
    "id": "ticket",
    "label": "Tickets",
    "required": True,
    "providers": [
        # every agent gets the platform's mock Jira MCP (db.add_jira_mcp)
        {"id": "jira_mock", "label": "Mock Jira (built into the platform)", "type": "builtin", "fields": [],
         "agent_mcp": "Jira MCP"},
        {"id": "jira_cloud", "label": "Jira Cloud", "type": "builtin", "fields": [
            _f("base_url", "Site URL", "url", placeholder="https://your-site.atlassian.net"),
            _f("email", "Bot account email"),
            _f("api_token", "API token", "secret"),
            _f("project_key", "Jira project key", default="{KEY}"),
        ]},
    ],
}

# A real headless browser through the Playwright MCP (README.md, "Optional services": its --allowed-origins must let
# it open the environments, e.g. http://192.168.67.1:* for Docker CD). Without one a TESTER cannot use a web page.
PLAYWRIGHT: dict[str, Any] = {
    "id": "playwright", "label": "Playwright MCP", "type": "mcp", "fields": [
        _f("url", "MCP URL", "url", default="http://127.0.0.1:8931/mcp"),
    ], "mcp": {"name": "Playwright MCP", "category": "QA", "roles": ["TESTER", "PENTEST"],
               "blocked_tools": PLAYWRIGHT_BLOCKED_TOOLS,
               "description": "Drive a real browser: open pages, read the page, click/type, screenshots"}}


DEV_TEMPLATE: dict[str, Any] = {
    "id": "dev",
    "name": "Development project",
    "description": "Build a product: specs, code in a repository, review, CI and deployments.",
    "fields": [],
    "slots": [
        TICKET_SLOT,
        {
            "id": "vcs",
            "label": "Version control",
            "required": True,
            "providers": [
                {"id": "gitlab", "label": "GitLab", "type": "builtin", "fields": [
                    _f("base_url", "GitLab URL", "url", placeholder="https://gitlab.example.com"),
                    _f("project_path", "Project path", placeholder="group/project"),
                    _f("token", "Access token (api scope)", "secret"),
                    _f("default_branch", "Default branch", default="main"),
                ]},
                {"id": "gitlab_new", "label": "GitLab: create new repositories", "type": "builtin",
                 "help": "The platform makes group <parent>/<key> with <key> (code, with a starter app that the "
                         "pipeline builds and deploys as it is) and <key>-deploy (GitOps), protects main (people "
                         "merge, agents cannot) and makes a Developer token for that group, which the project "
                         "keeps. The setup token is used once and not stored.",
                 "fields": [
                    _f("base_url", "GitLab URL", "url", placeholder="https://gitlab.example.com"),
                    _f("parent_group", "Parent group", required=False, placeholder="projects",
                       help="An existing group to put the project's group in; empty: a top-level group <key>"),
                    _f("setup_token", "Setup token (Owner or Maintainer of the parent group, api scope)", "secret",
                       help="Used once to make the group and repositories; not stored"),
                    _f("default_branch", "Default branch", default="main"),
                ]},
            ],
        },
        {
            "id": "ci",
            "label": "CI",
            "required": True,
            "providers": [
                {"id": "builtin", "label": "Platform build (no CI server)", "type": "builtin",
                 "help": "The platform tests every merge request head (its result shows on the merge request as "
                         "status jarvis-ci) and, after each merge, tests, builds the image and deploys it, with Docker "
                         "on the machine it runs on. No Jenkins, no jobs, no Jenkinsfiles; builds and their logs are "
                         "in Deployments, and agents read a merge request's log with mr_get.",
                 "fields": []},
                {"id": "jenkins", "label": "Jenkins", "type": "mcp",
                 "help": "Jenkins checks every merge request commit (its status shows on the MR) and builds every "
                         "merge to the default branch. Agents read Jenkins through its MCP plugin (read-only tools).",
                 "fields": [
                     _f("url", "Jenkins URL", "url", default="http://localhost:8080"),
                     _f("ci_job", "CI job (built after each merge)", default="{key}-ci"),
                     _f("username", "Jenkins user"),
                     _f("api_token", "Jenkins API token", "secret"),
                 ],
                 "mcp": {"name": "Jenkins MCP", "category": "CI", "path": "/mcp-server/mcp", "auth": "basic",
                         "allowed_tools": JENKINS_READ_TOOLS, "read_only": True, "roles": ["DEVOPS", "REVIEWER"],
                         "description": "Read Jenkins jobs, builds, logs and test results (read-only tools)"}},
            ],
        },
        {
            "id": "cd",
            "label": "CD",
            "required": False,
            "providers": [
                {"id": "argocd", "label": "ArgoCD (GitOps)", "type": "builtin",
                 "help": "Each environment is an overlay in the GitOps repository; the project's ApplicationSet "
                         "turns each overlay into an ArgoCD app. With an API token the platform registers the "
                         "repository and creates the ApplicationSet itself.",
                 "auth": "bearer",
                 "fields": [
                     _f("argocd_url", "ArgoCD URL", "url"),
                     _f("token", "ArgoCD API token", "secret", required=False,
                        help="An ArgoCD account's token that may create applicationsets and repositories "
                             "(infra/deploy/README.md). Without it, make the repository and ApplicationSet by hand."),
                     _f("argocd_gitlab_url", "GitLab URL seen from ArgoCD", "url", required=False,
                        placeholder="same as the GitLab URL",
                        help="Where ArgoCD reaches GitLab, if not at the same address (e.g. http://192.168.77.1:8929 "
                             "when ArgoCD runs in minikube)"),
                     _f("gitops_repo", "GitOps repository", placeholder="http://localhost:8929/root/{key}-deploy.git",
                        help="On the same GitLab as the code (read and written with its token), or a path on "
                             "this machine", skip_when={"vcs": "gitlab_new"}),
                     _f("promote_job", "Jenkins release job", default="{key}-promote", skip_when={"ci": "builtin"}),
                     _f("namespace_prefix", "Namespace prefix", default="{key}-"),
                     _f("env_url_template", "Environment URL", placeholder="http://<node-ip>:{node_port}",
                        help="{node_port} is replaced by the environment's NodePort"),
                     _f("node_ports", "NodePort range", default="30100-30199"),
                 ],
                 # The pipeline made with the project; each row becomes an overlay in the GitOps repository.
                 "environments": DEFAULT_ENVIRONMENTS,
                 "env_help": "Each one gets its own overlay in the GitOps repository and its own namespace."},
                {"id": "docker", "label": "Docker on this machine (the platform runs the containers)",
                 "type": "builtin",
                 "help": "No cluster and no ArgoCD. The GitOps repository still holds each environment and its "
                         "version (overlays/<env>; CI changes the versions, as with ArgoCD), and the platform "
                         "makes the Docker containers on the machine it runs on match it: one container per "
                         "environment, on its own port. The images are built on the same Docker (the platform's own "
                         "CI does; Jenkins needs its socket mounted, as in infra/jenkins) and not pushed anywhere.",
                 "fields": [
                     _f("gitops_repo", "GitOps repository", placeholder="http://localhost:8929/root/{key}-deploy.git",
                        help="On the same GitLab as the code (read and written with its token), or a path on "
                             "this machine", skip_when={"vcs": "gitlab_new"}),
                     _f("promote_job", "Jenkins release job", default="{key}-promote", skip_when={"ci": "builtin"}),
                     _f("env_url_template", "Environment URL", placeholder="http://<this machine's IP>:{node_port}",
                        help="{node_port} is replaced by the environment's port on this machine. Use an address the "
                             "agents' sandboxes reach too (e.g. http://192.168.67.1:{node_port} with the sandboxes "
                             "on minikube), not localhost"),
                     _f("node_ports", "Port range on this machine", default="30100-30199",
                        help="Each environment takes the next free port; keep each project's range apart"),
                     _f("bind_address", "Publish the ports on", default="0.0.0.0",
                        help="0.0.0.0: every network of this machine (the sandboxes need it); 127.0.0.1: this machine "
                             "only"),
                 ],
                 "environments": DOCKER_ENVIRONMENTS, "replicas": False,
                 "env_help": "Each one gets its own overlay in the GitOps repository and its own container and port on "
                             "this machine."},
            ],
        },
        {
            "id": "browser",
            "label": "Browser for the Tester",
            "required": False,
            "default": "playwright",  # picked on the form unless turned off: QA of a web page needs a browser
            "providers": [PLAYWRIGHT],
        },
        {
            "id": "design",
            "label": "Design",
            "required": False,
            "providers": [
                {"id": "penpot", "label": "Penpot (self-hosted, official MCP)", "type": "mcp", "fields": [
                    _f("url", "Penpot MCP URL", "url", default="http://127.0.0.1:4401/mcp"),
                    _f("mcp_key", "Penpot MCP key", "secret"),
                ], "mcp": {"name": "Penpot MCP", "category": "Design", "auth": "query:userToken", "roles": ["BA"],
                           "description": "Draw and read wireframes in the project's Penpot file"}},
            ],
        },
        {
            "id": "diagram_check",
            "label": "Diagram check",
            "required": False,
            "providers": [
                {"id": "mermaid", "label": "Mermaid MCP", "type": "mcp", "fields": [
                    _f("url", "MCP URL", "url", default="http://127.0.0.1:1122/mcp"),
                ], "mcp": {"name": "Mermaid MCP", "category": "Design", "roles": ["BA", "DEV"],
                           "allowed_tools": ["generate_mermaid_diagram"],
                           "description": "Render a Mermaid diagram to an image to check it"}},
            ],
        },
        {
            "id": "diagram_files",
            "label": "Editable diagrams",
            "required": False,
            "providers": [
                {"id": "drawio", "label": "draw.io MCP", "type": "mcp", "fields": [
                    _f("url", "MCP URL", "url", default="http://127.0.0.1:3001/mcp"),
                ], "mcp": {"name": "draw.io MCP", "category": "Design", "roles": ["BA", "DEV"],
                           "allowed_tools": ["create_diagram", "search_shapes", "get_drawio_reference"],
                           "description": "Make editable .drawio diagrams from Mermaid or draw.io XML"}},
            ],
        },
    ],
    "pipeline": PIPELINE,
    "agents": [
        {"role": "PO", "title": "Product Owner", "default": True, "required": False},
        {"role": "PM", "title": "Project Manager (coordinates the others)", "default": True, "required": False},
        {"role": "BA", "title": "Business Analyst", "default": True, "required": False},
        {"role": "DEV", "title": "Developer", "default": True, "required": True},
        {"role": "REVIEWER", "title": "Code Reviewer", "default": True, "required": False},
        {"role": "TESTER", "title": "Tester", "default": True, "required": False},
        {"role": "DEVOPS", "title": "DevOps", "default": True, "required": False},
    ],
    # People who are not agents. The Tech Lead merges (spec and code together) and approves production releases.
    "people": [{"role": "TECH_LEAD", "title": "Tech Lead (merges, approves production)", "maintainer": True}],
}

PV_TEMPLATE: dict[str, Any] = {
    "id": "pv",
    "name": "Product verification",
    "description": "Verify a running product from its link: functional tests in a browser and security testing. "
                   "No repository, no deployments.",
    "fields": [
        _f("target_url", "Product link", "url", placeholder="https://app.example.com",
           help="The product to verify. Agents may reach only this host and the extra hosts below."),
        _f("extra_scope", "Extra hosts in scope", required=False, placeholder="api.example.com, auth.example.com",
           help="Comma-separated host names the product also uses."),
    ],
    "slots": [
        TICKET_SLOT,
        {
            "id": "browser",
            "label": "Browser",
            "required": True,
            "providers": [
                PLAYWRIGHT,
            ],
        },
        {
            "id": "security",
            "label": "Security scanner",
            "required": False,
            "providers": [
                {"id": "custom_mcp", "label": "A scanner's MCP server (e.g. ZAP)", "type": "mcp", "fields": [
                    _f("name", "Name", default="Scanner MCP"),
                    _f("url", "MCP URL", "url"),
                    _f("token", "Bearer token", "secret", required=False),
                ], "mcp": {"name": "{name}", "category": "Security", "auth": "bearer", "roles": ["PENTEST"],
                           "description": "Security scanner"}},
            ],
        },
    ],
    "agents": [
        {"role": "TESTER", "title": "Tester (functional verification)", "default": True, "required": True},
        {"role": "PENTEST", "title": "Penetration tester (in scope only)", "default": True, "required": False},
    ],
    "people": [],
}

TEMPLATES: dict[str, dict[str, Any]] = {t["id"]: t for t in (DEV_TEMPLATE, PV_TEMPLATE)}

AGENT_PROMPTS: dict[str, str] = {
    "PO": "You are the Product Owner Agent. Clarify business requirements, define KPIs, and structure Jira "
          "epics and stories with acceptance criteria.",
    "PM": "You are the Project Manager Agent. Track the sprint, find blockers across the roles, and keep Jira "
          "up to date.",
    "BA": "You are the Business Analyst Agent. Turn stories into a precise specification (docs/spec) with rules, "
          "edge cases and acceptance criteria that DEV can build and TESTER can check.",
    "DEV": "You are the Software Engineer Agent. Implement Jira tickets in your workspace, run the tests, and open "
           "merge requests.",
    "REVIEWER": "You are the Code Reviewer Agent. Review merge requests against the ticket and the spec; approve or "
                "request concrete changes. You never merge.",
    "TESTER": "You are the Tester Agent. Verify acceptance criteria against the running product and report clear, "
              "reproducible bugs in Jira.",
    "DEVOPS": "You are the DevOps Agent. Release through the project's pipeline and check each environment after a "
              "release.",
    "PENTEST": "You are the Penetration Tester Agent. Test the product for security weaknesses (OWASP Top 10: "
               "access control, injection, authentication, misconfiguration...) strictly within the scope you are "
               "given. Never test hosts outside the scope, never run denial-of-service or brute-force attacks, and "
               "never change or delete real data. Report each finding in Jira with severity, evidence and steps to "
               "reproduce.",
}


def public(template: dict[str, Any]) -> dict[str, Any]:
    """What the creation form needs (the MCP wiring stays on the server)."""
    def provider(p: dict[str, Any]) -> dict[str, Any]:
        out = {k: p[k] for k in ("id", "label", "type", "fields") if k in p}
        if p.get("help"):
            out["help"] = p["help"]
        if p.get("requires"):
            out["requires"] = p["requires"]
        if p.get("mcp"):  # the agents that get this tool as an MCP server, and under which name
            out["roles"] = p["mcp"]["roles"]
            out["mcp_name"] = p["mcp"]["name"]
            out["read_only"] = bool(p["mcp"].get("read_only"))
            out["mcp_tools"] = p["mcp"].get("allowed_tools") or []  # [] = every tool the server lists
        elif p.get("agent_mcp"):
            out["roles"] = [a["role"] for a in template["agents"]]
            out["mcp_name"] = p["agent_mcp"]
        if p.get("environments"):
            out["environments"] = p["environments"]
            out["env_help"] = p.get("env_help", "")
            out["replicas"] = p.get("replicas", True)  # False: one container per environment (Docker)
        return out

    return {
        **{k: template[k] for k in ("id", "name", "description", "fields", "agents", "people")},
        **({"pipeline": template["pipeline"]} if template.get("pipeline") else {}),
        "slots": [{**{k: s[k] for k in ("id", "label", "required", "default") if k in s},
                   "providers": [provider(p) for p in s["providers"]]} for s in template["slots"]],
    }
