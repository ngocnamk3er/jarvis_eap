"""The LLM agent loop, on LangGraph: LangChain's `create_agent` plus deepagents middleware.

What each piece does:
- `create_agent` runs the model ↔ tools loop as a LangGraph graph.
- The tools are the platform's own (bash, Jira, code host, MCP, handoff, release…): each is wrapped as a LangChain
  tool that calls `_execute_tool`, so every rule those tools enforce stays where it is. Calls run one at a time, in
  the order the model made them, like before.
- A checkpoint per role per thread (SQLite, `data/checkpoints.sqlite`) keeps the role's own conversation: its
  earlier tool calls and their results, not only its final replies. Each turn adds only what is new in the thread
  since the role last looked (humans, colleagues, platform notes).
- deepagents' SummarizationMiddleware compacts that conversation when it grows too long, and its
  PatchToolCallsMiddleware repairs a tool call left without a result by a crash.
- TurnLimits keeps the old per-turn budget (24 model calls, a warning 4 before the end, then one last call without
  tools for a report) and shows screenshots to the model once, without storing them in the checkpoint.

The platform rules (human-only merge, release approvals, who may change what) are not here: they are in the tools
and the API, outside the agent loop.
"""

from __future__ import annotations

import asyncio
import weakref
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, NotRequired

import aiosqlite
from deepagents.backends import StateBackend
from deepagents.middleware import SummarizationMiddleware
from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState, ModelRequest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.config import settings

ExecuteFn = Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str, str]]]
ImagesFn = Callable[[], Awaitable[list[BaseMessage]]]

SEED_MESSAGES = 10  # a role new to a thread starts from this many of its latest messages, as before
MAX_NEW_MESSAGES = 30  # at most this many unseen thread messages are added in one turn
SUMMARIZE_AT_TOKENS = 60_000  # compact the role's conversation past this size…
KEEP_MESSAGES = 20  # …keeping this many of its latest messages as they are
TOOL_OUTPUT_TO_MODEL = 4000

WARNING_NOTE = (
    "[platform note]: only {left} tool rounds are left in this turn. Stop exploring and finish your part now: record "
    "the result where it belongs (Jira comment, MR, transition) and hand off, or say what is left."
)
LIMIT_NOTE = (
    "[platform note]: You have used all tool calls for this turn. Without calling tools, report what you did, what is "
    "left, and whether your part is done."
)


# ---------------------------------------------------------------------------------------------------- checkpoints

_savers: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, AsyncSqliteSaver]" = weakref.WeakKeyDictionary()


def checkpoint_file():
    return settings.db_file.parent / "checkpoints.sqlite"


async def checkpointer() -> AsyncSqliteSaver:
    """One SQLite checkpointer per event loop (aiosqlite connections belong to the loop that opened them)."""
    loop = asyncio.get_running_loop()
    saver = _savers.get(loop)
    if saver is None:
        checkpoint_file().parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(str(checkpoint_file()))
        await conn.execute("PRAGMA journal_mode=WAL")
        saver = AsyncSqliteSaver(conn)
        await saver.setup()
        _savers[loop] = saver
    return saver


async def close_checkpointer() -> None:
    saver = _savers.pop(asyncio.get_running_loop(), None)
    if saver is not None:
        await saver.conn.close()


async def _keep_latest(saver: AsyncSqliteSaver, thread_id: str) -> None:
    """A role only ever resumes from its latest checkpoint, so older ones are dropped to keep the file small."""
    latest = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
    if not latest:
        return
    keep = latest.config["configurable"]["checkpoint_id"]
    async with saver.lock:
        await saver.conn.execute("DELETE FROM checkpoints WHERE thread_id = ? AND checkpoint_id <> ?", (thread_id, keep))
        await saver.conn.execute("DELETE FROM writes WHERE thread_id = ? AND checkpoint_id <> ?", (thread_id, keep))
        await saver.conn.commit()


async def forget_thread(thread_id: str) -> None:
    """Drop a role's memory of a thread (it then starts again from the thread's latest messages)."""
    await (await checkpointer()).adelete_thread(thread_id)


def thread_id_for(project_id: str, thread_key: str, role: str) -> str:
    return f"{project_id}:{thread_key}:{role}"


# ---------------------------------------------------------------------------------------------------- middleware


class ThreadState(AgentState):
    seen_ids: NotRequired[list[str]]  # thread messages this role has already been given


class ThreadMemory(AgentMiddleware):
    """Adds `seen_ids` to the graph state, so a role is given each thread message once."""

    state_schema = ThreadState


class TurnLimits(AgentMiddleware):
    """The per-turn budget, and screenshots shown to the model once without being stored."""

    def __init__(self, max_rounds: int, warn_before: int, pending_images: ImagesFn | None = None):
        super().__init__()
        self.max_rounds = max_rounds
        self.warn_before = warn_before
        self.pending_images = pending_images
        self.calls = 0
        self.limit_hit = False

    async def awrap_model_call(self, request: ModelRequest, handler):
        n = self.calls
        self.calls += 1
        extra: list[BaseMessage] = list(await self.pending_images()) if self.pending_images else []
        if n == self.max_rounds - self.warn_before:
            extra.append(HumanMessage(WARNING_NOTE.format(left=self.warn_before)))
        if n >= self.max_rounds:
            # No tools offered at all: with tool_choice "none" some models still write tool calls out as text.
            self.limit_hit = True
            extra.append(HumanMessage(LIMIT_NOTE))
            request = request.override(tools=[], messages=[*request.messages, *extra])
        elif extra:
            request = request.override(messages=[*request.messages, *extra])
        return await handler(request)


# ---------------------------------------------------------------------------------------------------- the turn


@dataclass
class GraphTurn:
    text: str
    limit_hit: bool
    model_calls: int
    new_messages: int = 0
    resumed: bool = False  # the role already had a conversation in this thread


def _as_tools(specs: list[dict[str, Any]], execute: ExecuteFn) -> list[StructuredTool]:
    lock = asyncio.Lock()  # one tool at a time: they share the server, the browser page and the turn's context

    def make(spec: dict[str, Any]) -> StructuredTool:
        fn = spec["function"]
        name = fn["name"]

        async def run(**kwargs: Any) -> str:
            async with lock:
                _, _, output = await execute(name, kwargs)
                return output[:TOOL_OUTPUT_TO_MODEL]

        return StructuredTool.from_function(
            coroutine=run, name=name, description=fn.get("description") or name,
            args_schema=fn.get("parameters") or {"type": "object", "properties": {}},
        )

    return [make(s) for s in specs]


def chat_model(model: str) -> BaseChatModel:
    from langchain_openai import ChatOpenAI  # an OpenAI-compatible endpoint (OpenRouter by default)

    return ChatOpenAI(model=model, base_url=settings.llm_base_url, api_key=settings.llm_api_key,
                      timeout=60, max_retries=1)


def _new_input(history: list[dict[str, Any]], role: str, state: dict[str, Any], asked_msg_id: str | None,
               to_chat: Callable[[list[dict[str, Any]], str], list[dict[str, Any]]]) -> tuple[list[dict], list[str]]:
    """What the role has not seen yet, as chat dicts, and the ids it will then have seen."""
    seen = set(state.get("seen_ids") or [])
    if not state.get("messages"):
        fresh = history[-SEED_MESSAGES:]
    else:
        # Its own replies are already in its conversation, with the tool calls behind them.
        fresh = [h for h in history if h["id"] not in seen
                 and not (h["sender_type"] == "agent" and h["role"] == role)][-MAX_NEW_MESSAGES:]
    seen |= {h["id"] for h in history}
    if asked_msg_id:
        seen.add(asked_msg_id)
    return to_chat(fresh, role), sorted(seen)


def _to_lc(m: dict[str, Any]) -> BaseMessage:
    return AIMessage(m["content"]) if m["role"] == "assistant" else HumanMessage(m["content"])


async def run_graph_turn(
    *,
    thread_id: str,
    role: str,
    model: str,
    system_prompt: str,
    tool_specs: list[dict[str, Any]],
    execute: ExecuteFn,
    history: list[dict[str, Any]],
    user_message: str,
    asked_msg_id: str | None,
    to_chat: Callable[[list[dict[str, Any]], str], list[dict[str, Any]]],
    max_rounds: int,
    warn_before: int,
    pending_images: ImagesFn | None = None,
    llm: BaseChatModel | None = None,
) -> GraphTurn:
    llm = llm or chat_model(model)
    turn = GraphTurn(text="", limit_hit=False, model_calls=0)
    limits = TurnLimits(max_rounds, warn_before, pending_images)
    saver = await checkpointer()
    graph = create_agent(
        llm,
        _as_tools(tool_specs, execute),
        system_prompt=system_prompt,
        middleware=[
            ThreadMemory(),
            PatchToolCallsMiddleware(),
            SummarizationMiddleware(llm, backend=StateBackend(), trigger=("tokens", SUMMARIZE_AT_TOKENS),
                                    keep=("messages", KEEP_MESSAGES)),
            limits,
        ],
        checkpointer=saver,
        name=f"{role.lower()}-agent",
    )
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 4 * max_rounds + 20}
    state = (await graph.aget_state(config)).values or {}
    fresh, seen_ids = _new_input(history, role, state, asked_msg_id, to_chat)
    turn.resumed = bool(state.get("messages"))
    turn.new_messages = len(fresh)
    out = await graph.ainvoke(
        {"messages": [*map(_to_lc, fresh), HumanMessage(user_message)], "seen_ids": seen_ids},
        config, durability="exit",  # written once at the end of the turn
    )
    await _keep_latest(saver, thread_id)
    last = next((m for m in reversed(out["messages"]) if isinstance(m, AIMessage)), None)
    turn.text = (last.text if last else "") or ""
    turn.limit_hit = limits.limit_hit
    turn.model_calls = limits.calls
    return turn
