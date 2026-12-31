"""Nobody reads or hears kiro-cli's raw ``[STEERING steer-…]`` note.

The model writes it into its reply when a message or a refusal reached it in the middle of a turn.
The chat draws it as a chip and keeps it in the stored row, so every other place that shows or
speaks a stored or streamed reply has to leave it out.
"""

from __future__ import annotations

import contextlib
import io
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest

from kiro_crew import cli_chat
from kiro_crew.dashboard import chat_history_search
from kiro_crew.dashboard.handlers.sessions import message_hits, message_query
from kiro_crew.messaging.steer_ack import strip_steering_acks
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    LLMEvent,
)
from kiro_crew.voice_reply import split_sentences, strip_markdown

#: The end of a reply from a routine's run whose call waited for an approval.
ANSWER = "The add step is waiting for your approval. Nothing else is left to do."
NOTE = (
    "[STEERING steer-398b321a-aabf-49a2-83af-efb6f33eac0f: I did not repeat the call or look for "
    "another route. See [the card](https://example.com/c), so I ended the turn.]"
)
REPLY = f"{ANSWER}\n\n{NOTE}"
#: How the backend cut such a note in a recorded turn (``acp_frames/kiro/steering-live.jsonl``).
CHUNKS = [ANSWER, "\n\n[ST", "EERING steer-398b", "321a: I did not", " repeat the call.]"]


def test_a_spoken_reply_does_not_read_the_note() -> None:
    assert strip_markdown(REPLY) == ANSWER
    assert " ".join(split_sentences(REPLY)) == ANSWER
    assert strip_markdown(NOTE) == ""


def test_the_history_search_neither_shows_nor_finds_the_note() -> None:
    row = chat_history_search._read_row({"role": "assistant", "content": REPLY})
    assert row is not None and row.shown.strip() == ANSWER
    assert "STEERING" not in row.match and row.links == []
    note = "[STEERING steer-1: Looked at ![the chart](/tmp/chart.png).]"
    row = chat_history_search._read_row({"role": "assistant", "content": f"{ANSWER} {note}"})
    assert row is not None and row.images == [] and "chart" not in row.match
    messages = [{"role": "assistant", "content": REPLY}, {"role": "user", "content": NOTE}]
    roles = frozenset({"assistant", "user"})
    hits, _ = message_hits(messages, message_query("approval"), roles, None)
    assert [hit["snippet"].strip() for hit in hits] == [ANSWER]
    # What a person wrote is theirs.
    hits, _ = message_hits(messages, message_query("STEERING"), roles, None)
    assert [hit["index"] for hit in hits] == [1]


class _Turn:
    def __init__(self, events: list[LLMEvent]) -> None:
        self._events = events

    async def stream(self, _message: str, **_kw: object) -> AsyncIterator[LLMEvent]:
        for event in self._events:
            yield event


NAMED = {
    "tool": LLMEvent(kind=EVENT_TOOL_CALL, text=""),
    "end": LLMEvent(kind=EVENT_COMPLETE, text=""),
    "refused": LLMEvent(
        kind=EVENT_MODEL_FALLBACK,
        model_fallback=SimpleNamespace(promoted=False, cause="refused", notice=""),  # type: ignore[arg-type]
    ),
}


def _events(parts: list[str]) -> list[LLMEvent]:
    """*parts* as text chunks, or the event a name in :data:`NAMED` stands for."""
    return [NAMED.get(part) or LLMEvent(kind=EVENT_TEXT_CHUNK, text=part) for part in parts]


@pytest.mark.asyncio
async def test_the_command_line_does_not_print_the_note() -> None:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        await cli_chat._send_and_print(_Turn(_events([*CHUNKS, "end"])), "q")  # type: ignore[arg-type]
    assert out.getvalue().strip() == ANSWER


@pytest.mark.parametrize(
    ("parts", "shown"),
    [
        ([*CHUNKS, " Bye.", "end"], [ANSWER, "\n\n", " Bye.", "end"]),
        (["see [ST", "ART] here", "end"], ["see ", "[START] here", "end"]),
        (["a [STEERING wheel", "tool", "b", "end"], ["a [STEERING wheel", "tool", "b", "end"]),
        (["a [STEERING steer-1: [x](y)", "tool", "b"], ["a ", "(y)", "tool", "b"]),
        (["a [STEERING steer-1: cut"], ["a "]),
        (["The key is [", "end"], ["The key is ", "[", "end"]),
        (["Type [STEER"], ["Type ", "[STEER"]),
        (["a [STEERING steer-1: I", "refused", "The answer."], ["a ", "refused", "The answer."]),
    ],
    ids=[
        "a note",
        "a bracket",
        "prose",
        "never balanced",
        "the turn ends in it",
        "a last bracket",
        "a last word",
        "another model takes over",
    ],
)
@pytest.mark.asyncio
async def test_a_streamed_turn_loses_only_the_notes(parts: list[str], shown: list[str]) -> None:
    from kiro_crew.messaging.driver import drop_steering_acks

    names = {event.kind: name for name, event in NAMED.items()}
    out = [e async for e in drop_steering_acks(_Turn(_events(parts)).stream(""))]
    assert [names.get(e.kind, e.text) for e in out] == shown


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Done.\n\n[STEERING steer-398b", "Done.\n\n"),
        ("Done.\n\n[STEERING steer-", "Done.\n\n"),
        ("Done.\n\n[steering steer-398b: I did", "Done.\n\n"),
        ("a [STEERING steer-1: opened [PR\nThe rest.", "a \nThe rest."),
        ("a [STEERING steer-1: ok] b [STEERING steer-2: cu", "a  b "),
    ],
)
def test_a_note_the_turn_was_stopped_in_goes_to_the_end_of_its_line(text: str, kept: str) -> None:
    """Stop, or a lost connection, can end the reply inside it, and it stays that way."""
    assert strip_steering_acks(text) == kept


@pytest.mark.parametrize(
    "prose",
    ["[", "[STEER", "see [STEERING", "the [STEERING steer-1 form", "a [STEERING steer- and an id"],
)
def test_text_that_only_looks_like_the_start_of_a_note_stays(prose: str) -> None:
    assert strip_steering_acks(prose) == prose
