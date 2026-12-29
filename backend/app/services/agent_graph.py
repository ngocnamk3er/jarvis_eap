"""The LLM agent loop, on LangGraph: LangChain's `create_agent` plus deepagents middleware.

What each piece does:
- `create_agent` runs the model ↔ tools loop as a LangGraph graph.
- The tools are the platform's own (bash, Jira, code host, MCP, handoff, release…): each is wrapped as a LangChain
  tool that calls `_execute_tool`, so every rule those tools enforce stays where it is. Calls run one at a time, in
  the order the model made them, like before.
- A checkpoint per role per thread (Postgres, tables `checkpoint*` in the platform's database) keeps the role's own conversation: its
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
import functools
import weakref
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, NotRequired

import psycopg
from deepagents.backends import StateBackend
from deepagents.middleware import SummarizationMiddleware
from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState, ModelRequest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row

from app.config import settings
from app.services.thinking import split_thinking

ExecuteFn = Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str, str]]]
ImagesFn = Callable[[], Awaitable[list[BaseMessage]]]

SEED_MESSAGES = 10  # a role new to a thread starts from this many of its latest messages, as before
MAX_NEW_MESSAGES = 30  # at most this many unseen thread messages are added in one turn
SUMMARIZE_AT_TOKENS = 60_000  # compact the role's conversation past this size…
KEEP_MESSAGES = 20  # …keeping this many of its latest messages as they are
TOOL_OUTPUT_TO_MODEL = 4000  # characters of a tool's output the model gets, unless the tool has its own limit

WARNING_NOTE = (
    "[platform note]: only {left} tool rounds are left in this turn. Stop exploring and finish your part now: record "
    "the result where it belongs (Jira comment, MR, transition) and hand off, or say what is left."
)
LIMIT_NOTE = (
    "[platform note]: You have used all tool calls for this turn. Without calling tools, report what you did, what is "
    "left, and whether your part is done."
)


# ---------------------------------------------------------------------------------------------------- checkpoints

_savers: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, AsyncPostgresSaver]" = weakref.WeakKeyDictionary()


async def checkpointer() -> AsyncPostgresSaver:
    """One Postgres checkpointer per event loop (an async connection belongs to the loop that opened it), in the
    platform's database (tables checkpoints, checkpoint_blobs, checkpoint_writes)."""
    loop = asyncio.get_running_loop()
    saver = _savers.get(loop)
    if saver is None:
        conn = await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True, prepare_threshold=0,
                                                     row_factory=dict_row)
        saver = AsyncPostgresSaver(conn)
        await saver.setup()
        _savers[loop] = saver
    return saver


async def close_checkpointer() -> None:
    saver = _savers.pop(asyncio.get_running_loop(), None)
    if saver is not None:
        await saver.conn.close()


async def _keep_latest(saver: AsyncPostgresSaver, thread_id: str) -> None:
    """A role only ever resumes from its latest checkpoint, so older ones (and their blobs) are dropped."""
    await saver.aprune([thread_id], strategy="keep_latest")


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


class SplitThinking(AgentMiddleware):
    """Takes the model's <think>…</think> out of its reply, into additional_kwargs["reasoning"], before the reply
    joins the conversation: the message's text, the ticket and the next model call get only what it said. The
    turn's thinking (also what came in a field of its own) is collected, to be saved with the agent's message."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []  # the turn's thinking, one part per model call

    async def awrap_model_call(self, request: ModelRequest, handler):
        response = await handler(request)
        for message in getattr(response, "result", None) or []:
            if not isinstance(message, AIMessage):
                continue
            if isinstance(message.content, str):
                thinking, answer = split_thinking(message.content)
                if thinking:
                    before = message.additional_kwargs.get("reasoning") or ""
                    message.additional_kwargs["reasoning"] = f"{before}\n{thinking}".strip()
                    message.content = answer
            reasoning = (message.additional_kwargs.get("reasoning") or "").strip()
            if reasoning:
                self.parts.append(reasoning)
        return response


# ---------------------------------------------------------------------------------------------------- the turn


@dataclass
class GraphTurn:
    text: str
    limit_hit: bool
    model_calls: int
    new_messages: int = 0
    resumed: bool = False  # the role already had a conversation in this thread
    thinking: str = ""  # the model's thinking in this turn, model calls apart by a blank line


def cut_output(output: str, limit: int) -> str:
    """The output as the model gets it; when cut, it says so, so the model does not take a part for the whole."""
    if len(output) <= limit:
        return output
    return f"{output[:limit]}\n[output cut at {limit} of {len(output)} characters]"


def _as_tools(specs: list[dict[str, Any]], execute: ExecuteFn,
              output_limits: dict[str, int] | None = None) -> list[StructuredTool]:
    lock = asyncio.Lock()  # one tool at a time: they share the server, the browser page and the turn's context

    def make(spec: dict[str, Any]) -> StructuredTool:
        fn = spec["function"]
        name = fn["name"]
        limit = (output_limits or {}).get(name, TOOL_OUTPUT_TO_MODEL)

        async def run(**kwargs: Any) -> str:
            async with lock:
                ok, _, output = await execute(name, kwargs)
                text = cut_output(output, limit)
                return text if ok else f"[FAILED] {text}"  # the model sees only this text, not the ok flag

        return StructuredTool.from_function(
            coroutine=run, name=name, description=fn.get("description") or name,
            args_schema=fn.get("parameters") or {"type": "object", "properties": {}},
        )

    return [make(s) for s in specs]


def _with_reasoning(message: Any, fields: dict[str, Any]) -> None:
    """The thinking an endpoint sent in a field of its own, which langchain-openai drops: `reasoning` (OpenRouter)
    or `reasoning_content` (vLLM, DeepSeek). Kept in additional_kwargs["reasoning"] (see services/thinking.py)."""
    reasoning = fields.get("reasoning") or fields.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning and isinstance(message, AIMessage):
        message.additional_kwargs["reasoning"] = reasoning


@functools.cache
def _reasoning_chat_openai() -> type:
    from langchain_openai import ChatOpenAI  # an OpenAI-compatible endpoint (OpenRouter by default)

    class ReasoningChatOpenAI(ChatOpenAI):
        def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
            gen = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
            choices = chunk.get("choices") or []
            if gen is not None and choices:
                _with_reasoning(gen.message, choices[0].get("delta") or {})
            return gen

        def _create_chat_result(self, response, generation_info=None):
            result = super()._create_chat_result(response, generation_info)
            data = response if isinstance(response, dict) else response.model_dump()
            for gen, choice in zip(result.generations, data.get("choices") or []):
                _with_reasoning(gen.message, choice.get("message") or {})
            return result

    return ReasoningChatOpenAI


def chat_model(model: str) -> BaseChatModel:
    # streaming: the reply arrives token by token, which the thread shows live (services/live.py); the turn still
    # gets the whole message at the end, as before.
    return _reasoning_chat_openai()(model=model, base_url=settings.llm_base_url, api_key=settings.llm_api_key,
                                    timeout=60, max_retries=1, streaming=True)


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
    callbacks: list[Any] | None = None,  # e.g. live.TokenStream: the model's tokens as they come
    output_limits: dict[str, int] | None = None,  # tool name -> characters of its output the model gets
) -> GraphTurn:
    llm = llm or chat_model(model)
    turn = GraphTurn(text="", limit_hit=False, model_calls=0)
    limits = TurnLimits(max_rounds, warn_before, pending_images)
    split = SplitThinking()
    saver = await checkpointer()
    graph = create_agent(
        llm,
        _as_tools(tool_specs, execute, output_limits),
        system_prompt=system_prompt,
        middleware=[
            ThreadMemory(),
            PatchToolCallsMiddleware(),
            SummarizationMiddleware(llm, backend=StateBackend(), trigger=("tokens", SUMMARIZE_AT_TOKENS),
                                    keep=("messages", KEEP_MESSAGES)),
            limits,
            split,  # innermost: the reply as the model gave it
        ],
        checkpointer=saver,
        name=f"{role.lower()}-agent",
    )
    config: dict[str, Any] = {"configurable": {"thread_id": thread_id}, "recursion_limit": 4 * max_rounds + 20}
    if callbacks:
        config["callbacks"] = callbacks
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
    turn.thinking = "\n\n".join(split.parts)
    return turn
