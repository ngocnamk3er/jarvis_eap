from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    # backend/.env, wherever the backend is started from
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    llm_api_key: str = ""
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_default_model: str = "deepseek/deepseek-v4-flash"
    # Postgres (infra/postgres): the platform's tables and the agents' LangGraph checkpoints
    database_url: str = ""
    # Files the platform keeps: screenshots the agents took, the preview signing key. Relative to backend/.
    data_dir: str = "./data"
    # The mock Jira MCP server (app/jira_mcp_server.py, its own process so a backend restart does not cut agents off
    # from Jira): each agent's Jira MCP is {jira_mcp_url}/mcp/jira/{project_id}.
    jira_mcp_url: str = "http://127.0.0.1:8011"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Workspace sandboxes (exec_mode "sandbox"): kubernetes-sigs/agent-sandbox pods (default runtime). See
    # infra/sandbox/README.md.
    sandbox_kube_context: str = "kata-poc"
    sandbox_namespace: str = "jarvis-ws"
    sandbox_router_url: str = "http://192.168.67.2:30880"
    sandbox_router_token: str = ""  # SANDBOX_ROUTER_TOKEN in backend/.env
    sandbox_image: str = "jarvis-ws:0.3"
    sandbox_cpu: str = "2"
    sandbox_memory: str = "1536Mi"
    sandbox_disk: str = "5Gi"
    # This machine as the sandboxes reach it: a code host at localhost/127.0.0.1 (the local GitLab) is cloned from
    # here instead. A code host with a real name (gitlab.company.com) is used as it is.
    sandbox_host_address: str = "192.168.67.1"
    # A project made from a template gets its workspaces at once (local clones, sandboxes), in the background.
    start_workspaces_on_create: bool = True
    # Projects with a generated pipeline: how often the platform looks for new merge request heads and merges
    # (it starts the Jenkins jobs itself; services/mr_ci.py). 0 turns the watcher off.
    mr_watch_seconds: int = 30
    # Projects with Docker as CD (services/docker_cd.py): how often their containers are matched to Git; 0: never
    docker_cd_seconds: int = 15
    orchestrator_seconds: int = 15  # how often sleeping ticket orchestrators are checked for their event; 0: never
    # The platform's own CI (services/builder.py): builds that run at once (merge request tests and merges together)
    build_parallel: int = 2
    # ArgoCD's API (services/argocd.py): its certificate is usually self-signed, so it is not checked unless this is on
    argocd_verify_tls: bool = False
    # Previews of web servers in sandboxes (app.preview): http://<port>--<sandbox>.<preview_domain>:<preview_port>
    preview_domain: str = "localhost"
    preview_port: int = 8102

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        if not p.is_absolute():  # relative to backend/, not to the folder the backend was started from
            p = BACKEND_DIR / p
        p.mkdir(parents=True, exist_ok=True)
        return p


settings = Settings()
