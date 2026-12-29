"""The model's thinking, kept apart from what it says.

Models hand back their thinking in one of two ways (the same strategy as jarvis-backend's ThinkingChatOpenAI and
ThinkingParser in chat_service.py):
- a field of its own: `reasoning` (OpenRouter) or `reasoning_content` (vLLM, DeepSeek's API). langchain-openai drops
  both; agent_graph.chat_model keeps them in the message's additional_kwargs["reasoning"];
- tags in the text: <think>…</think> (Qwen, DeepSeek-R1 and others served without a reasoning parser). Qwen's chat
  template often opens <think> in the prompt itself, so the answer has only the closing </think>: everything before
  it was thinking. A <think> never closed (the model was cut off) is thinking to the end.

What is thinking is shown live (services/live.py) and saved with the agent's message (thread_messages.thinking), but
kept out of the message's text, the ticket and the conversation the model is given again.
"""

from __future__ import annotations

OPEN = "<think>"
CLOSE = "</think>"


def split_thinking(text: str) -> tuple[str, str]:
    """(thinking, answer) of a whole reply."""
    if OPEN not in text and CLOSE not in text:
        return "", text
    parser = ThinkingParser()
    pieces = parser.feed(text) + parser.flush()
    thinking: list[str] = []
    answer: list[str] = []
    for kind, piece in pieces:
        if kind == "rethink":  # everything said so far was thinking
            thinking += answer
            answer = []
        elif kind == "thinking":
            thinking.append(piece)
        else:
            answer.append(piece)
    return "".join(thinking).strip(), "".join(answer).strip()


class ThinkingParser:
    """Splits a reply streamed in pieces into ("text", …) and ("thinking", …) pieces, as they come.

    A piece of a tag split over two tokens ("</thi", "nk>") is held back until the next token shows what it is. A
    closing </think> met outside thinking, before any <think>, yields ("rethink", ""): the text so far was thinking.
    One parser per model call."""

    def __init__(self) -> None:
        self.in_thinking = False
        self.opened = False  # a <think> was met in this reply
        self._buf = ""
        self._after_close = False  # the blank lines after </think> are not part of the answer

    def _piece(self, kind: str, text: str) -> list[tuple[str, str]]:
        if kind == "text" and self._after_close:
            text = text.lstrip()
            self._after_close = not text
        return [(kind, text)] if text else []

    def feed(self, text: str) -> list[tuple[str, str]]:
        self._buf += text
        out: list[tuple[str, str]] = []
        while True:
            kind = "thinking" if self.in_thinking else "text"
            tags = [CLOSE] if self.in_thinking else [OPEN, CLOSE]
            found = [(self._buf.find(t), t) for t in tags if t in self._buf]
            if found:
                idx, tag = min(found)
                out += self._piece(kind, self._buf[:idx])
                self._buf = self._buf[idx + len(tag):]
                if tag == OPEN:
                    self.in_thinking = self.opened = True
                elif self.in_thinking:
                    self.in_thinking = False
                    self._after_close = True
                elif not self.opened:  # Qwen: <think> was in the prompt
                    out.append(("rethink", ""))
                    self.opened = self._after_close = True
                continue
            held = max((i for t in tags for i in range(1, len(t)) if self._buf.endswith(t[:i])), default=0)
            safe = self._buf[:len(self._buf) - held]
            out += self._piece(kind, safe)
            self._buf = self._buf[len(safe):]
            return out

    def flush(self) -> list[tuple[str, str]]:
        """The text held back at the end of the reply (it was not a tag after all)."""
        rest, self._buf = self._buf, ""
        return self._piece("thinking" if self.in_thinking else "text", rest)
