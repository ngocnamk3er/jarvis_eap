from __future__ import annotations

import asyncio
import os
import shlex
import time
from pathlib import Path
from typing import Any

from app.models import ExecCommandResult

# Basic read-only guard when a server has read_only=True (e.g., PRODUCTION).
MUTATING_TOKENS = (
    "rm ", "rm\t", "mv ", "cp ", "chmod ", "chown ", "mkfs", "dd ",
    "kubectl apply", "kubectl delete", "kubectl patch", "kubectl edit", "kubectl scale",
    "docker rm", "docker stop", "docker kill", "docker compose up", "docker compose down",
    "git push", "git reset", "sudo ", ">", ">>", "tee ", "sed -i", "kill ",
)


def _local_env(cwd: Path) -> dict[str, str]:
    """Environment for a command on a `local` server.

    It must not inherit whichever virtualenv the platform backend happens to run in. If the workspace has its
    own `.venv`, that is the server's Python (and where `pip install` goes), as on a real dev server.
    """
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")}
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p and "/.venv/" not in p + "/" and "/venv/bin" not in p]
    ws_venv = cwd / ".venv"
    if (ws_venv / "bin").is_dir():
        parts.insert(0, str(ws_venv / "bin"))
        env["VIRTUAL_ENV"] = str(ws_venv)
    env["PATH"] = os.pathsep.join(parts)
    return env


def _is_mutating(command: str) -> bool:
    lowered = f" {command.strip().lower()} "
    return any(tok in lowered for tok in MUTATING_TOKENS)


async def run_command_on_server(
    server: dict[str, Any],
    command: str,
    timeout_seconds: int = 30,
    extra_env: dict[str, str] | None = None,
) -> ExecCommandResult:
    """Execute a real command on a local workspace, remote SSH host, or Docker container."""
    server_id = server["id"]
    server_name = server["name"]
    exec_mode = server["exec_mode"]
    work_dir = server.get("work_dir") or "."

    if server.get("read_only") and _is_mutating(command):
        return ExecCommandResult(
            server_id=server_id,
            server_name=server_name,
            exec_mode=exec_mode,
            command=command,
            exit_code=126,
            stdout="",
            stderr=(
                f"Blocked by read-only guard on '{server_name}'. "
                "Only read/inspect commands (e.g. kubectl get, logs, ls, cat, docker ps) are permitted on guarded servers."
            ),
            duration_ms=0,
            blocked=True,
        )

    started = time.perf_counter()

    if exec_mode == "sandbox":
        from app.services import sandbox

        try:
            exit_code, stdout, stderr = await sandbox.run(server, command, timeout_seconds, extra_env)
        except sandbox.SandboxError as exc:
            exit_code, stdout, stderr = 1, "", f"Sandbox unavailable: {exc}"
        return ExecCommandResult(
            server_id=server_id, server_name=server_name, exec_mode=exec_mode, command=command,
            exit_code=exit_code, stdout=stdout[:20000], stderr=stderr[:10000],
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    if exec_mode == "local":
        cwd = Path(work_dir).expanduser().resolve()
        cwd.mkdir(parents=True, exist_ok=True)
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(cwd),
            env={**_local_env(cwd), **(extra_env or {})},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    elif exec_mode == "ssh":
        host = server["host"]
        port = int(server.get("port") or 22)
        username = server.get("username") or "ubuntu"
        key_path = os.path.expanduser(server.get("ssh_key_path") or "")

        remote_cmd = f"cd {shlex.quote(work_dir)} && {command}" if work_dir and work_dir != "." else command
        ssh_args = [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=accept-new",
            "-p", str(port),
        ]
        if key_path:
            ssh_args.extend(["-i", key_path])
        ssh_args.extend([f"{username}@{host}", remote_cmd])

        proc = await asyncio.create_subprocess_exec(
            *ssh_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    elif exec_mode == "docker":
        container = server.get("docker_container") or ""
        if not container:
            return ExecCommandResult(
                server_id=server_id,
                server_name=server_name,
                exec_mode=exec_mode,
                command=command,
                exit_code=1,
                stdout="",
                stderr="No docker_container configured for this server.",
                duration_ms=0,
            )
        docker_args = ["docker", "exec"]
        if work_dir and work_dir != ".":
            docker_args.extend(["-w", work_dir])
        docker_args.extend([container, "sh", "-lc", command])
        proc = await asyncio.create_subprocess_exec(
            *docker_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    else:
        return ExecCommandResult(
            server_id=server_id,
            server_name=server_name,
            exec_mode=exec_mode,
            command=command,
            exit_code=1,
            stdout="",
            stderr=f"Unsupported exec_mode: {exec_mode}",
            duration_ms=0,
        )

    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
        exit_code = proc.returncode if proc.returncode is not None else 0
        stdout = stdout_b.decode("utf-8", errors="replace")[:20000]
        stderr = stderr_b.decode("utf-8", errors="replace")[:10000]
    except asyncio.TimeoutError:
        proc.kill()
        exit_code = 124
        stdout = ""
        stderr = f"Command timed out after {timeout_seconds}s."

    duration_ms = int((time.perf_counter() - started) * 1000)
    return ExecCommandResult(
        server_id=server_id,
        server_name=server_name,
        exec_mode=exec_mode,
        command=command,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=duration_ms,
    )


async def list_server_files(server: dict[str, Any], subpath: str = ".") -> list[dict[str, Any]]:
    """Return a clean list of files/directories in the server's workspace."""
    if server["exec_mode"] == "local":
        base = Path(server.get("work_dir") or ".").expanduser().resolve()
        target = (base / subpath).resolve()
        if not target.exists() or not target.is_dir():
            return []
        entries: list[dict[str, Any]] = []
        for p in sorted(target.rglob("*")):
            if any(part.startswith(".") or part in ("node_modules", "__pycache__", ".venv") for part in p.parts):
                continue
            rel = str(p.relative_to(base))
            entries.append({
                "path": rel,
                "is_dir": p.is_dir(),
                "size": p.stat().st_size if p.is_file() else 0,
            })
            if len(entries) >= 80:
                break
        return entries

    # For SSH / Docker, use `find`
    res = await run_command_on_server(
        server,
        f"find {shlex.quote(subpath)} -maxdepth 3 -not -path '*/.*' -not -path '*/node_modules*' | head -n 60",
        timeout_seconds=15,
    )
    if res.exit_code != 0:
        return []
    return [
        {"path": line.lstrip("./"), "is_dir": False, "size": 0}
        for line in res.stdout.splitlines()
        if line.strip() and line.strip() != "."
    ]


async def read_server_file(server: dict[str, Any], rel_path: str) -> tuple[bool, str]:
    if server["exec_mode"] == "local":
        base = Path(server.get("work_dir") or ".").expanduser().resolve()
        target = (base / rel_path).resolve()
        if not str(target).startswith(str(base)):
            return False, "Path escapes server working directory."
        if not target.exists() or not target.is_file():
            return False, f"File not found: {rel_path}"
        return True, target.read_text(encoding="utf-8", errors="replace")[:30000]

    res = await run_command_on_server(server, f"cat {shlex.quote(rel_path)}", timeout_seconds=15)
    if res.exit_code != 0:
        return False, res.stderr or f"Failed to read {rel_path}"
    return True, res.stdout


async def write_server_file(server: dict[str, Any], rel_path: str, content: str) -> tuple[bool, str]:
    if server.get("read_only"):
        return False, f"Server '{server['name']}' is read-only."
    if server["exec_mode"] == "local":
        base = Path(server.get("work_dir") or ".").expanduser().resolve()
        target = (base / rel_path).resolve()
        if not str(target).startswith(str(base)):
            return False, "Path escapes server working directory."
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return True, f"Wrote {len(content)} bytes to {rel_path}"

    if server["exec_mode"] == "sandbox":
        from app.services import sandbox

        try:
            await sandbox.write_file(server, rel_path, content.encode("utf-8"))
        except sandbox.SandboxError as exc:
            return False, str(exc)
        return True, f"Wrote {len(content)} bytes to {rel_path}"

    # Write remotely via python3 or base64 to avoid escaping issues
    import base64

    b64 = base64.b64encode(content.encode("utf-8")).decode("ascii")
    cmd = f"mkdir -p $(dirname {shlex.quote(rel_path)}) && echo {shlex.quote(b64)} | base64 -d > {shlex.quote(rel_path)}"
    res = await run_command_on_server(server, cmd, timeout_seconds=20)
    if res.exit_code != 0:
        return False, res.stderr or "Remote write failed."
    return True, f"Wrote {len(content)} bytes to {rel_path}"
