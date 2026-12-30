"""How often an agent start may begin again when its engine hangs (``acp.kas_hung_start``).

The chat's claim says so for its own second start. It lives here because the claim, and the
session layer's close, reach the backend through the SDK only.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator

#: True: the starts made in this context do not run again after a hung one. False: they do,
#: and the caller then makes one more. ``None``, for every caller without a say: they do, and
#: nobody starts after them. A function answers as the start begins, after its wait in a queue.
ONE_TRY: ContextVar[bool | Callable[[], bool] | None] = ContextVar(
    "agent_start_one_try", default=None
)


def tries_once() -> bool | None:
    """What :data:`ONE_TRY` says of a start that begins now."""
    said = ONE_TRY.get()
    return said() if callable(said) else said


@contextmanager
def one_try(only: bool | Callable[[], bool] | None = True) -> Iterator[None]:
    """Let the starts made inside end with their first hung engine, when *only*; with False the
    caller makes one more after them, and with ``None`` nobody does (:data:`ONE_TRY`)."""
    token = ONE_TRY.set(only)
    try:
        yield
    finally:
        ONE_TRY.reset(token)


async def given_up_engines_ended() -> None:
    """Wait until every engine a start gave up has ended, for the gateway's close."""
    from kiro_crew.acp.kas_hung_start import given_up_ended

    await given_up_ended()
