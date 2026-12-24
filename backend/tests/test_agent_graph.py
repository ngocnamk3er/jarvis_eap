"""The LangGraph agent loop, driven by a scripted chat model (no network)."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.services import agent_graph
from app.services.agent_runner import history_messages


class Scripted(BaseChatModel):
    """Answers from a list; records what each call was sent."""

    replies: list[AIMessage]
    requests: list[tuple[list[BaseMessage], list[str]]] = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.requests.append((list(messages), [t["function"]["name"] for t in kwargs.get("tools") or []]))
        reply = self.replies.pop(0) if self.replies else AIMessage("done")
        return ChatResult(generations=[ChatGeneration(message=reply)])


def bash_call(cmd: str, i: int) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": "bash", "args": {"command": cmd}, "id": f"call_{i}"}])


SPECS = [{"type": "function", "function": {
    "name": "bash", "description": "Run a shell command",
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}]


def msg(i: str, sender_type: str, role: str, content: str, name: str = "x") -> dict[str, Any]:
    return {"id": i, "sender_type": sender_type, "sender_name": name, "role": role, "content": content,
            "tool_calls": []}


@pytest.fixture()
def ckpt(tmp_path: Path, monkeypatch):
    path = tmp_path / "checkpoints.sqlite"
    monkeypatch.setattr(agent_graph, "checkpoint_file", lambda: path)
    return path


def run(llm: Scripted, history: list[dict], ask: str, executed: list, *, asked_id: str | None = None,
        max_rounds: int = 24, images=None) -> agent_graph.GraphTurn:
    async def execute(name: str, args: dict[str, Any]):
        executed.append((name, args))
        return True, f"{name} ok", f"output of {args.get('command')}"

    async def go():
        try:
            return await agent_graph.run_graph_turn(
                thread_id="proj:PAY-1:DEV", role="DEV", model="scripted", system_prompt="You are DEV.",
                tool_specs=SPECS, execute=execute, history=history, user_message=ask, asked_msg_id=asked_id,
                to_chat=history_messages, max_rounds=max_rounds, warn_before=1, pending_images=images, llm=llm)
        finally:
            await agent_graph.close_checkpointer()

    return asyncio.run(go())


def test_the_role_keeps_its_own_conversation_across_turns(ckpt):
    executed: list = []
    llm = Scripted(replies=[bash_call("pytest -q", 1), AIMessage("Tests pass.")])
    h1 = [msg("m1", "human", "PM", "please fix the refund bug", "Trang")]
    first = run(llm, h1, "@dev fix it", executed, asked_id="m2")
    assert first.text == "Tests pass." and not first.resumed and executed == [("bash", {"command": "pytest -q"})]
    assert llm.requests[0][1] == ["bash"]  # the tool is offered

    # The thread moves on: DEV's own reply, then a reviewer and a human.
    h2 = h1 + [msg("m2", "human", "PM", "@dev fix it", "Trang"), msg("m3", "agent", "DEV", "Tests pass."),
               msg("m4", "agent", "REVIEWER", "Please add a test for zero amounts", "Rev"),
               msg("m5", "human", "TECH_LEAD", "agree", "Lead")]
    llm.replies, llm.requests = [AIMessage("Added it.")], []
    second = run(llm, h2, "@dev go ahead", executed, asked_id="m6")
    assert second.resumed and second.new_messages == 2  # only the reviewer and the lead are new
    sent = llm.requests[0][0]
    texts = [m.text for m in sent]
    # Its own earlier tool call and result are still there, given once; its reply is not repeated.
    assert any(isinstance(m, ToolMessage) and "output of pytest -q" in m.text for m in sent)
    assert texts.count("Tests pass.") == 1
    assert sum("please fix the refund bug" in t for t in texts) == 1
    assert any("[colleague Rev (REVIEWER agent)]" in t for t in texts)
    assert texts[-1] == "@dev go ahead"

    # Only the latest checkpoint of the thread is kept.
    with sqlite3.connect(ckpt) as conn:
        assert conn.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id = 'proj:PAY-1:DEV'").fetchone()[0] == 1


def test_turn_budget_warns_then_asks_for_a_report_without_tools(ckpt):
    executed: list = []
    llm = Scripted(replies=[bash_call("ls", 1), bash_call("ls", 2), bash_call("ls", 3), AIMessage("Report: ...")])
    turn = run(llm, [], "explore", executed, max_rounds=3)
    assert turn.limit_hit and turn.text == "Report: ..." and len(executed) == 3
    assert [tools for _, tools in llm.requests] == [["bash"], ["bash"], ["bash"], []]
    assert "1 tool rounds are left" in llm.requests[2][0][-1].text
    assert "used all tool calls" in llm.requests[3][0][-1].text


def test_screenshots_reach_the_model_once_and_are_not_stored(ckpt):
    executed: list = []
    pending = [HumanMessage("[platform note]: the screenshot(s) the tools above returned.")]

    async def images():
        out = list(pending)
        pending.clear()
        return out

    llm = Scripted(replies=[bash_call("shot", 1), AIMessage("Looks right.")])
    run(llm, [], "check the page", executed, images=images)
    assert any("screenshot" in m.text for m in llm.requests[0][0])
    assert not any("screenshot" in m.text for m in llm.requests[1][0])

    llm.replies, llm.requests = [AIMessage("ok")], []
    run(llm, [], "again", executed)
    assert not any("screenshot" in m.text for m in llm.requests[0][0])  # not in the checkpoint either
