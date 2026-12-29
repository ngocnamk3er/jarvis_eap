"""The LangGraph agent loop, driven by a scripted chat model (no network)."""

from __future__ import annotations

import asyncio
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
def ckpt():
    """The checkpoints live in the test database (conftest.fresh_database empties it before each test)."""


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
    from app.db import get_conn

    with get_conn() as conn:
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


class Streaming(Scripted):
    """Like Scripted, but streams its replies a few characters at a time, as ChatOpenAI(streaming=True) does.
    LangChain streams only when `streaming` was given to the constructor, not from a default."""

    streaming: bool = False

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.messages import AIMessageChunk
        from langchain_core.outputs import ChatGenerationChunk

        result = self._generate(messages, stop=stop, **kwargs)
        reply = result.generations[0].message
        text = reply.text
        for i in range(0, len(text), 4):
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=text[i:i + 4]))
            if run_manager:
                run_manager.on_llm_new_token(chunk.text, chunk=chunk)
            yield chunk
        if reply.tool_calls:
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[
                {"name": c["name"], "args": __import__("json").dumps(c["args"]), "id": c["id"], "index": 0}
                for c in reply.tool_calls]))


def _live_run(llm, executed, monkeypatch):
    from app.services import live

    events: list[dict] = []
    monkeypatch.setattr(live, "publish", lambda pid, key, ev: events.append(ev))
    run = live.start("proj", "PAY-1", "DEV", "Dev Agent")

    async def execute(name, args):
        executed.append((name, args))
        return True, f"{name} ok", "3 passed"

    async def go():
        try:
            return await agent_graph.run_graph_turn(
                thread_id="proj:PAY-1:DEV", role="DEV", model="scripted", system_prompt="You are DEV.",
                tool_specs=SPECS, execute=execute, history=[], user_message="fix it", asked_msg_id=None,
                to_chat=history_messages, max_rounds=24, warn_before=1, llm=llm,
                callbacks=[live.TokenStream(run)])
        finally:
            await agent_graph.close_checkpointer()

    turn = asyncio.run(go())
    live.end(run)
    return turn, run, events


def test_the_agents_text_streams_token_by_token_into_its_live_run(ckpt, monkeypatch):
    executed: list = []
    first = AIMessage("Running the tests.", tool_calls=[{"name": "bash", "args": {"command": "pytest"}, "id": "c1"}])
    llm = Streaming(replies=[first, AIMessage("All tests pass now.")], streaming=True)  # set, as chat_model does
    turn, run, events = _live_run(llm, executed, monkeypatch)
    assert turn.text == "All tests pass now." and executed == [("bash", {"command": "pytest"})]
    kinds = [e["type"] for e in events]
    assert kinds.count("model_start") == 2  # one per model call: each one's text is its own block
    deltas = [e["delta"] for e in events if e["type"] == "text"]
    assert len(deltas) > 2 and "".join(deltas) == "Running the tests.All tests pass now."
    assert [i["text"] for i in run.items if i["kind"] == "text"] == ["Running the tests.", "All tests pass now."]
    assert kinds[-1] == "run_end"


def test_a_model_that_does_not_stream_still_shows_its_text(ckpt, monkeypatch):
    executed: list = []
    turn, run, events = _live_run(Scripted(replies=[AIMessage("Done without streaming.")]), executed, monkeypatch)
    assert [i["text"] for i in run.items if i["kind"] == "text"] == ["Done without streaming."]
    assert [e["delta"] for e in events if e["type"] == "text"] == ["Done without streaming."]


def test_a_cut_tool_output_says_so_and_a_tool_can_have_a_longer_limit(ckpt):
    long_output = "x" * 9000
    specs = SPECS + [{"type": "function", "function": {
        "name": "penpot__high_level_overview", "description": "Penpot's guide",
        "parameters": {"type": "object", "properties": {}}}}]
    llm = Scripted(replies=[bash_call("cat big.log", 1),
                            AIMessage("", tool_calls=[{"name": "penpot__high_level_overview", "args": {}, "id": "c2"}]),
                            AIMessage("read both")])

    async def execute(name, args):
        return True, name, long_output

    async def go():
        try:
            return await agent_graph.run_graph_turn(
                thread_id="proj:PAY-1:BA", role="BA", model="scripted", system_prompt="You are BA.",
                tool_specs=specs, execute=execute, history=[], user_message="draw it", asked_msg_id=None,
                to_chat=history_messages, max_rounds=24, warn_before=1, llm=llm,
                output_limits={"penpot__high_level_overview": 32_000})
        finally:
            await agent_graph.close_checkpointer()

    asyncio.run(go())
    results = [m.text for m in llm.requests[-1][0] if isinstance(m, ToolMessage)]
    assert results[0] == "x" * 4000 + "\n[output cut at 4000 of 9000 characters]"  # the default limit, and it says so
    assert results[1] == long_output  # Penpot's guide reaches the model whole


def test_the_model_is_told_when_a_tool_failed(ckpt):
    """The ok flag goes to the UI only: a failed command whose output reads like progress ("Switched to branch")
    must still say it failed, or the model reports it as done."""
    llm = Scripted(replies=[bash_call("git checkout x && git pull", 1), bash_call("ls", 2), AIMessage("done")])

    async def execute(name, args):
        if args["command"] == "ls":
            return True, name, "app.py"
        return False, name, "Switched to branch 'x'\nfatal: couldn't find remote ref x\n(exit 1)"

    async def go():
        try:
            return await agent_graph.run_graph_turn(
                thread_id="proj:PAY-1:DEV", role="DEV", model="scripted", system_prompt="You are DEV.",
                tool_specs=SPECS, execute=execute, history=[], user_message="merge it", asked_msg_id=None,
                to_chat=history_messages, max_rounds=24, warn_before=1, llm=llm)
        finally:
            await agent_graph.close_checkpointer()

    asyncio.run(go())
    results = [m.text for m in llm.requests[-1][0] if isinstance(m, ToolMessage)]
    assert results[0].startswith("[FAILED] Switched to branch") and results[0].endswith("(exit 1)")
    assert results[1] == "app.py"


# ---------------------------------------------------------------------------------------------------- thinking


class Reasoning(Streaming):
    """Streams the thinking in a field of its own first (as OpenRouter's `reasoning` / vLLM's `reasoning_content`
    arrive once agent_graph.chat_model kept them), then the text."""

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.messages import AIMessageChunk
        from langchain_core.outputs import ChatGenerationChunk

        reasoning = self.replies[0].additional_kwargs.get("reasoning", "") if self.replies else ""
        for i in range(0, len(reasoning), 5):
            chunk = ChatGenerationChunk(message=AIMessageChunk(content="",
                                                               additional_kwargs={"reasoning": reasoning[i:i + 5]}))
            if run_manager:
                run_manager.on_llm_new_token("", chunk=chunk)
            yield chunk
        yield from super()._stream(messages, stop=stop, run_manager=run_manager, **kwargs)


def _thinking_and_text(run) -> list[tuple[str, str]]:
    return [(i["kind"], i["text"]) for i in run.items if i["kind"] != "tool" and i["text"]]


def test_think_tags_are_shown_as_thinking_and_kept_out_of_the_reply(ckpt, monkeypatch):
    executed: list = []
    first = AIMessage("<think>The tests failed, run them again.</think>Running the tests.",
                      tool_calls=[{"name": "bash", "args": {"command": "pytest"}, "id": "c1"}])
    llm = Streaming(replies=[first, AIMessage("<think>\nAll green.\n</think>\n\nAll tests pass now.")], streaming=True)
    turn, run, events = _live_run(llm, executed, monkeypatch)
    assert turn.text == "All tests pass now."  # the saved message
    assert turn.thinking == "The tests failed, run them again.\n\nAll green."  # saved with it, one part per call
    assert _thinking_and_text(run) == [("thinking", "The tests failed, run them again."), ("text", "Running the tests."),
                                       ("thinking", "\nAll green.\n"), ("text", "All tests pass now.")]
    assert "<" not in "".join(e.get("delta", "") for e in events)  # no piece of a tag reached the browser
    # The next model call is given the reply without the thinking, which is kept aside.
    replied = [m for m in llm.requests[-1][0] if isinstance(m, AIMessage)]
    assert replied[0].content == "Running the tests."
    assert replied[0].additional_kwargs["reasoning"] == "The tests failed, run them again."


def test_a_reply_with_only_the_closing_tag_was_thinking_up_to_it(ckpt, monkeypatch):
    # Qwen's chat template opens <think> in the prompt, so the reply has only </think>.
    llm = Streaming(replies=[AIMessage("Check the spec first.</think>Spec checked, nothing to change.")],
                    streaming=True)
    turn, run, events = _live_run(llm, [], monkeypatch)
    assert turn.text == "Spec checked, nothing to change."
    assert "rethink" in [e["type"] for e in events]
    assert _thinking_and_text(run) == [("thinking", "Check the spec first."), ("text", "Spec checked, nothing to change.")]


def test_thinking_in_a_field_of_its_own_is_shown_as_thinking(ckpt, monkeypatch):
    reply = AIMessage("Done.", additional_kwargs={"reasoning": "Nothing left to do."})
    turn, run, events = _live_run(Reasoning(replies=[reply], streaming=True), [], monkeypatch)
    assert turn.text == "Done." and turn.thinking == "Nothing left to do."
    assert _thinking_and_text(run) == [("thinking", "Nothing left to do."), ("text", "Done.")]


def test_a_model_that_does_not_stream_still_has_its_thinking_split_off(ckpt, monkeypatch):
    turn, run, events = _live_run(Scripted(replies=[AIMessage("<think>hmm</think>Done.")]), [], monkeypatch)
    assert turn.text == "Done."
    assert _thinking_and_text(run) == [("thinking", "hmm"), ("text", "Done.")]


@pytest.mark.parametrize("text, expected", [
    ("plain answer", ("", "plain answer")),
    ("<think>a</think>b", ("a", "b")),
    ("a</think>b", ("a", "b")),  # <think> was in the prompt
    ("<think>cut off mid-thought", ("cut off mid-thought", "")),
    ("x <think>a</think> y", ("a", "x y")),
    ("use a <b> tag", ("", "use a <b> tag")),
])
def test_split_thinking(text, expected):
    from app.services.thinking import split_thinking

    assert split_thinking(text) == expected


def test_a_tag_split_over_tokens_is_held_back_until_it_is_whole():
    from app.services.thinking import ThinkingParser

    parser = ThinkingParser()
    pieces = [p for tok in ["Hi <th", "ink>pl", "an</th", "ink>ok <", "b>"] for p in parser.feed(tok)] + parser.flush()
    assert [p for p in pieces if p[1]] == [("text", "Hi "), ("thinking", "pl"), ("thinking", "an"), ("text", "ok "),
                                           ("text", "<b>")]


def test_chat_model_keeps_the_thinking_field_langchain_drops():
    from langchain_core.messages import AIMessageChunk

    llm = agent_graph.chat_model("some/model")
    for field in ("reasoning", "reasoning_content"):
        chunk = {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "", field: "step 1"}}]}
        gen = llm._convert_chunk_to_generation_chunk(chunk, AIMessageChunk, {})
        assert gen.message.additional_kwargs["reasoning"] == "step 1"
        whole = {"choices": [{"index": 0, "finish_reason": "stop",
                              "message": {"role": "assistant", "content": "Done.", field: "step 1"}}]}
        assert llm._create_chat_result(whole).generations[0].message.additional_kwargs["reasoning"] == "step 1"
