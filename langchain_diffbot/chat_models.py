"""ChatDiffbot — LangChain chat model wrapping Diffbot's LLM RAG `ask` endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, closing
from typing import Any

from diffbot.errors import DiffbotError
from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

from langchain_diffbot._base import _BaseDiffbotComponent

_NO_ANSWER = "Diffbot `ask` returned no answer text."


def _message_text(content: str | list[Any]) -> str:
    """Return a message's text, refusing parts the endpoint can't receive."""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif block.get("type") == "text":
            parts.append(block.get("text", ""))
        else:
            msg = f"ChatDiffbot only accepts text; got a {block.get('type')!r} part."
            raise ValueError(msg)
    return "".join(parts)


class _StopFilter:
    """Cut a token stream at the first stop sequence, even one split across chunks."""

    def __init__(self, stop: list[str] | None) -> None:
        self._stop = [s for s in stop or [] if s]
        self._held = ""
        self.stopped = False

    def feed(self, chunk: str) -> str:
        """Return the text that is now safe to emit."""
        text = self._held + chunk
        hits = [i for s in self._stop if (i := text.find(s)) != -1]
        if hits:
            self._held = ""
            self.stopped = True
            return text[: min(hits)]
        # Hold back a tail that could be the start of a stop sequence.
        keep = 0
        for s in self._stop:
            for n in range(min(len(s) - 1, len(text)), keep, -1):
                if text.endswith(s[:n]):
                    keep = n
                    break
        self._held = text[len(text) - keep :]
        return text[: len(text) - keep]

    def flush(self) -> str:
        """Return any held-back text once the stream has ended."""
        held, self._held = self._held, ""
        return held


def _chunk(text: str) -> ChatGenerationChunk:
    return ChatGenerationChunk(message=AIMessageChunk(content=text))


def _to_diffbot_messages(messages: list[BaseMessage]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for m in messages:
        if isinstance(m, HumanMessage):
            role = "user"
        elif isinstance(m, AIMessage):
            role = "assistant"
        elif isinstance(m, SystemMessage):
            role = "system"
        else:
            # Fall back on the message's `type` attribute for anything exotic.
            role = m.type if isinstance(m.type, str) else "user"
        out.append({"role": role, "content": _message_text(m.content)})
    return out


class ChatDiffbot(_BaseDiffbotComponent, BaseChatModel):
    """Chat model backed by Diffbot's LLM RAG (`ask`) endpoint.

    The SDK streams tokens natively, so this class implements `_stream` and
    `_astream`. `_generate` / `_agenerate` aggregate the stream into a single
    `ChatGeneration`. `stop` sequences are applied client-side. A stream that
    carries no text raises `diffbot.errors.DiffbotError`.

    Example:
        ```python
        from diffbot import Diffbot
        from langchain_diffbot import ChatDiffbot

        llm = ChatDiffbot(client=Diffbot(token=...))
        llm.invoke("What's the capital of France?")
        ```
    """

    @property
    def _llm_type(self) -> str:
        return "diffbot"

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        payload = _to_diffbot_messages(messages)
        stops = _StopFilter(stop)
        received = emitted = False
        with self._sync_db() as db, closing(db.ask(payload)) as stream:
            for chunk in stream:
                received = True
                text = stops.feed(chunk)
                if text:
                    emitted = True
                    if run_manager is not None:
                        run_manager.on_llm_new_token(text)
                    yield _chunk(text)
                if stops.stopped:
                    break
        if not received:
            raise DiffbotError(_NO_ANSWER)
        tail = stops.flush()
        if tail:
            if run_manager is not None:
                run_manager.on_llm_new_token(tail)
            yield _chunk(tail)
        elif not emitted:
            yield _chunk("")  # The answer began with a stop sequence.

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        payload = _to_diffbot_messages(messages)
        stops = _StopFilter(stop)
        received = emitted = False
        async with self._async_db() as db, aclosing(db.ask(payload)) as stream:
            async for chunk in stream:
                received = True
                text = stops.feed(chunk)
                if text:
                    emitted = True
                    if run_manager is not None:
                        await run_manager.on_llm_new_token(text)
                    yield _chunk(text)
                if stops.stopped:
                    break
        if not received:
            raise DiffbotError(_NO_ANSWER)
        tail = stops.flush()
        if tail:
            if run_manager is not None:
                await run_manager.on_llm_new_token(tail)
            yield _chunk(tail)
        elif not emitted:
            yield _chunk("")  # The answer began with a stop sequence.

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        parts: list[str] = []
        for chunk in self._stream(
            messages, stop=stop, run_manager=run_manager, **kwargs
        ):
            content = chunk.message.content
            parts.append(content if isinstance(content, str) else str(content))
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content="".join(parts)))]
        )

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        parts: list[str] = []
        async for chunk in self._astream(
            messages, stop=stop, run_manager=run_manager, **kwargs
        ):
            content = chunk.message.content
            parts.append(content if isinstance(content, str) else str(content))
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content="".join(parts)))]
        )
