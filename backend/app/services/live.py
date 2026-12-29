"""What agents are doing right now, pushed to the browsers that have the thread open (GET …/threads/{key}/live).

An agent turn used to show nothing until it ended (minutes, up to 24 tool rounds). Now each turn is a live "run":
- run_start: an agent started a turn in the thread;
- model_start: a new model call (its text starts a new block); text: the next characters of that text;
- step_start: a tool call started (tool name and a hint of its arguments); step: it ended (summary, output, images);
- run_end: the turn ended (the saved message follows as a "message" event; with "error" no message follows);
- message: a message was saved in the thread (any sender), so the thread needs no reload.

The state of the runs still going is kept, so a browser that opens the thread (or reconnects) mid-turn gets a
"snapshot" first. Everything lives in this process: with more than one backend process, a browser only sees the
turns of the process it is connected to (the MVP runs one).
"""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler

OUTPUT_LIMIT = 1500  # characters of a tool's output shown live (the saved message keeps 2500)
QUEUE_SIZE = 2000  # events waiting for one browser; past that the browser misses events (a reconnect resyncs it)

_ids = itertools.count(1)
_lock = threading.Lock()


@dataclass
class _Sub:
    queue: asyncio.Queue
    loop: asyncio.AbstractEventLoop


@dataclass
class Run:
    """One agent turn in one thread, as the browser shows it while it goes on."""

    project_id: str
    thread_key: str
    role: str
    name: str
    id: str = field(default_factory=lambda: f"run{next(_ids)}")
    started: float = field(default_factory=time.time)
    items: list[dict[str, Any]] = field(default_factory=list)  # {"kind": "text", "text"} or {"kind": "tool", ...}

    def public(self) -> dict[str, Any]:
        return {"run": self.id, "role": self.role, "name": self.name, "started": self.started, "items": self.items}

    def _emit(self, event: dict[str, Any]) -> None:
        publish(self.project_id, self.thread_key, {"run": self.id, **event})

    def model_start(self) -> None:
        self.items.append({"kind": "text", "text": ""})
        self._emit({"type": "model_start"})

    def text(self, delta: str) -> None:
        if not delta:
            return
        if not self.items or self.items[-1]["kind"] != "text":
            self.items.append({"kind": "text", "text": ""})
        self.items[-1]["text"] += delta
        self._emit({"type": "text", "delta": delta})

    def step_start(self, tool: str, hint: str) -> None:
        self.items.append({"kind": "tool", "tool": tool, "hint": hint, "running": True})
        self._emit({"type": "step_start", "tool": tool, "hint": hint})

    def step(self, tool: str, summary: str, ok: bool, output: str, images: list[str]) -> None:
        item = next((i for i in reversed(self.items) if i["kind"] == "tool" and i.get("running")), None)
        if item is None:
            item = {"kind": "tool", "tool": tool, "hint": ""}
            self.items.append(item)
        item.update(running=False, summary=summary, ok=ok, output=output[:OUTPUT_LIMIT], images=list(images))
        self._emit({"type": "step", "tool": tool, "summary": summary, "ok": ok, "output": item["output"],
                    "images": item["images"]})


# ------------------------------------------------------------------------------------------------ the hub

_runs: dict[tuple[str, str], dict[str, Run]] = {}
_subs: dict[tuple[str, str], list[_Sub]] = {}


def publish(project_id: str, thread_key: str, event: dict[str, Any]) -> None:
    """Send an event to every browser watching the thread. Safe from any thread (sync endpoints run in a pool)."""
    with _lock:
        subs = list(_subs.get((project_id, thread_key), ()))
    for sub in subs:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is sub.loop:
            _put(sub.queue, event)
        else:
            sub.loop.call_soon_threadsafe(_put, sub.queue, event)


def _put(queue: asyncio.Queue, event: dict[str, Any]) -> None:
    try:
        queue.put_nowait(event)
    except asyncio.QueueFull:  # a browser that does not read: it misses events until it reconnects
        pass


def start(project_id: str, thread_key: str, role: str, name: str) -> Run:
    run = Run(project_id, thread_key, role, name)
    with _lock:
        _runs.setdefault((project_id, thread_key), {})[run.id] = run
    publish(project_id, thread_key, {"type": "run_start", **run.public()})
    return run


def end(run: Run, error: str = "") -> None:
    with _lock:
        runs = _runs.get((run.project_id, run.thread_key), {})
        runs.pop(run.id, None)
        if not runs:
            _runs.pop((run.project_id, run.thread_key), None)
    publish(run.project_id, run.thread_key, {"type": "run_end", "run": run.id, "role": run.role, "error": error})


def snapshot(project_id: str, thread_key: str) -> list[dict[str, Any]]:
    with _lock:
        runs = list(_runs.get((project_id, thread_key), {}).values())
    return [r.public() for r in sorted(runs, key=lambda r: r.started)]


def subscribe(project_id: str, thread_key: str) -> asyncio.Queue:
    sub = _Sub(asyncio.Queue(QUEUE_SIZE), asyncio.get_running_loop())
    with _lock:
        _subs.setdefault((project_id, thread_key), []).append(sub)
    return sub.queue


def unsubscribe(project_id: str, thread_key: str, queue: asyncio.Queue) -> None:
    with _lock:
        subs = [s for s in _subs.get((project_id, thread_key), []) if s.queue is not queue]
        if subs:
            _subs[(project_id, thread_key)] = subs
        else:
            _subs.pop((project_id, thread_key), None)


# ------------------------------------------------------------------------------------------------ model tokens


class TokenStream(AsyncCallbackHandler):
    """Passes the agent's own model calls, token by token, to its run. Other model calls in the turn (the
    summarization middleware compacting the conversation) are not the agent talking, so they are left out."""

    def __init__(self, run: Run):
        self.run = run
        self.calls: set[UUID] = set()

    async def on_chat_model_start(self, serialized: dict[str, Any], messages: list, *, run_id: UUID,
                                  metadata: dict[str, Any] | None = None, **kwargs: Any) -> None:
        if (metadata or {}).get("langgraph_node") == "model":
            self.calls.add(run_id)
            self.run.model_start()

    async def on_llm_new_token(self, token: str, *, run_id: UUID, **kwargs: Any) -> None:
        if run_id in self.calls and isinstance(token, str):
            self.run.text(token)

    async def on_llm_end(self, response: Any, *, run_id: UUID, **kwargs: Any) -> None:
        if run_id in self.calls and not any(i["kind"] == "text" and i["text"] for i in self.run.items[-1:]):
            # A model that does not stream (or answered with tool calls only): show its text, if any, at the end.
            try:
                text = response.generations[0][0].text
            except (AttributeError, IndexError):
                text = ""
            self.run.text(text or "")
        self.calls.discard(run_id)
