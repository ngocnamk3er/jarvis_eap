from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    llm_api_key: str = ""
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_default_model: str = "deepseek/deepseek-v4-flash"
    database_path: str = "./data/platform.db"
    # How the platform reaches its own endpoints (the mock Jira MCP server lives at {base}/mcp/jira/{project_id}).
    platform_base_url: str = "http://127.0.0.1:8000"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Workspace sandboxes (exec_mode "sandbox"): kubernetes-sigs/agent-sandbox on Kata. See infra/sandbox/README.md.
    sandbox_kube_context: str = "kata-poc"
    sandbox_namespace: str = "jarvis-ws"
    sandbox_router_url: str = "http://192.168.67.2:30880"
    sandbox_router_token: str = ""  # read from infra/sandbox/.env when empty
    sandbox_image: str = "jarvis-ws:0.3"
    sandbox_runtime_class: str = "kata-qemu-runtime-rs"
    sandbox_cpu: str = "2"
    sandbox_memory: str = "1536Mi"
    sandbox_disk: str = "5Gi"
    # The git server (app.git_http) as the sandboxes reach it
    git_http_url: str = "http://192.168.67.1:8100"
    # This machine as the sandboxes reach it: a code host at localhost/127.0.0.1 (the local GitLab) is cloned from
    # here instead. A code host with a real name (gitlab.company.com) is used as it is.
    sandbox_host_address: str = "192.168.67.1"
    # A project made from a template gets its workspaces at once (local clones, sandboxes), in the background.
    start_workspaces_on_create: bool = True
    # Previews of web servers in sandboxes (app.preview): http://<port>--<sandbox>.<preview_domain>:<preview_port>
    preview_domain: str = "localhost"
    preview_port: int = 8102

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def db_file(self) -> Path:
        p = Path(self.database_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p


settings = Settings()
