"""Commands and files in a member's workspace. Agents only ever run in their own Kata sandbox (services/sandbox.py)."""
from __future__ import annotations

import shlex
import time
from typing import Any

from app.models import ExecCommandResult

# Basic read-only guard for a server marked read_only.
MUTATING_TOKENS = (
    "rm ", "rm\t", "mv ", "cp ", "chmod ", "chown ", "mkfs", "dd ",
    "kubectl apply", "kubectl delete", "kubectl patch", "kubectl edit", "kubectl scale",
    "docker rm", "docker stop", "docker kill", "docker compose up", "docker compose down",
    "git push", "git reset", "sudo ", ">", ">>", "tee ", "sed -i", "kill ",
)

NOT_A_SANDBOX = ("'{name}' is not a sandbox ({mode}): agents run only in their own Kata sandbox. "
                 "Give the member a sandbox on the Servers page.")


def _is_mutating(command: str) -> bool:
    lowered = f" {command.strip().lower()} "
    return any(tok in lowered for tok in MUTATING_TOKENS)


def _result(server: dict[str, Any], command: str, exit_code: int, stdout: str, stderr: str,
            started: float | None = None, blocked: bool = False) -> ExecCommandResult:
    return ExecCommandResult(
        server_id=server["id"], server_name=server["name"], exec_mode=server["exec_mode"], command=command,
        exit_code=exit_code, stdout=stdout[:20000], stderr=stderr[:10000], blocked=blocked,
        duration_ms=int((time.perf_counter() - started) * 1000) if started else 0,
    )


async def run_command_on_server(
    server: dict[str, Any],
    command: str,
    timeout_seconds: int = 30,
    extra_env: dict[str, str] | None = None,
) -> ExecCommandResult:
    """Run a command in the server's sandbox, in its work_dir."""
    if server["exec_mode"] != "sandbox":
        return _result(server, command, 1, "", NOT_A_SANDBOX.format(name=server["name"], mode=server["exec_mode"]))
    if server.get("read_only") and _is_mutating(command):
        return _result(server, command, 126, "", (
            f"Blocked by read-only guard on '{server['name']}'. "
            "Only read/inspect commands (e.g. kubectl get, logs, ls, cat, docker ps) are permitted on guarded servers."
        ), blocked=True)

    from app.services import sandbox

    started = time.perf_counter()
    try:
        exit_code, stdout, stderr = await sandbox.run(server, command, timeout_seconds, extra_env)
    except sandbox.SandboxError as exc:
        exit_code, stdout, stderr = 1, "", f"Sandbox unavailable: {exc}"
    return _result(server, command, exit_code, stdout, stderr, started)


async def list_server_files(server: dict[str, Any], subpath: str = ".") -> list[dict[str, Any]]:
    """Files and folders in the workspace (three levels, no hidden ones)."""
    res = await run_command_on_server(
        server,
        f"find {shlex.quote(subpath)} -maxdepth 3 -not -path '*/.*' -not -path '*/node_modules*' "
        "-printf '%y %s %p\\n' | head -n 80",
        timeout_seconds=15,
    )
    if res.exit_code != 0:
        return []
    entries = []
    for line in res.stdout.splitlines():
        kind, _, rest = line.partition(" ")
        size, _, path = rest.partition(" ")
        path = path.removeprefix("./")
        if path and path != ".":
            entries.append({"path": path, "is_dir": kind == "d", "size": int(size) if size.isdigit() else 0})
    return entries


async def read_server_file(server: dict[str, Any], rel_path: str) -> tuple[bool, str]:
    res = await run_command_on_server(server, f"head -c 30000 -- {shlex.quote(rel_path)}", timeout_seconds=15)
    if res.exit_code != 0:
        return False, res.stderr or f"Failed to read {rel_path}"
    return True, res.stdout


async def write_server_file(server: dict[str, Any], rel_path: str, content: str) -> tuple[bool, str]:
    if server.get("read_only"):
        return False, f"Server '{server['name']}' is read-only."
    if server["exec_mode"] != "sandbox":
        return False, NOT_A_SANDBOX.format(name=server["name"], mode=server["exec_mode"])
    from app.services import sandbox

    try:
        await sandbox.write_file(server, rel_path, content.encode("utf-8"))
    except sandbox.SandboxError as exc:
        return False, str(exc)
    return True, f"Wrote {len(content)} bytes to {rel_path}"
