"""End a KAS start whose engine gets no answer from Kiro, and start again at once.

At its start the engine asks Kiro who is signed in and what the account's organization
allows, and ``session/new`` waits for that. Now and then those calls get no answer. The
engine ends each call after ten seconds and goes on without what it asked for, so the chat
has no organization's settings and fails; or it waits on, for minutes.

The engine's view of its settings (``_kiro/configuration/getState``) waits for the call that
names the user. Crew asks for the view right after ``initialize``, so with no answer after
:data:`HUNG_AFTER_SECS` the start is ended there and run again in a new process. Every try
has a limit, the last one :data:`LAST_HUNG_AFTER_SECS` (:class:`AccountRead`). A provider makes two tries
(``agent_sdk.start_tries``), and a chat's claim one more.

The next try does not wait for the engine that was given up (:func:`end_given_up`).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Awaitable, Callable, Iterator, TypeVar

from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger(__name__)

#: Above the slowest answer on a line that works well enough for a chat. The answer takes nine
#: round trips and more: 6.1 s where one takes 0.56 s.
HUNG_AFTER_SECS = 7.0
#: The same on the last try, after which nobody starts again. A slower line does start: the
#: engine's ten seconds end one call, not the start. This is the room such a start needs.
LAST_HUNG_AFTER_SECS = 40.0
#: Whether the start made in this context is the last try.
LAST_TRY: ContextVar[bool] = ContextVar("kas_start_last_try", default=False)
#: How long an engine that was given up has to exit on its SIGTERM, before its SIGKILL. A live
#: engine gets five seconds to end its commands and servers. This one ran none, and one that
#: hangs does not exit in five either.
GIVEN_UP_EXIT_SECS = 1.0
#: The ends under way, each with the session id its start was to resume ("" for a new one).
_ENDING: dict[asyncio.Task[None], str] = {}
_T = TypeVar("_T")


def hung_after_secs() -> float:
    """How long the start made in this context waits for the first answer."""
    return LAST_HUNG_AFTER_SECS if LAST_TRY.get() else HUNG_AFTER_SECS


@contextmanager
def last_try(last: bool) -> Iterator[None]:
    """Give the start made inside the longer limit, when it is the *last*."""
    token = LAST_TRY.set(last)
    try:
        yield
    finally:
        LAST_TRY.reset(token)


class AccountRead(asyncio.Event):
    """The clock of a start: set when the engine has learned nothing of the account in time."""

    #: A start waits on this engine, past the start queue.
    start_waits = False
    _end: asyncio.TimerHandle | None = None
    _late_from = 0.0

    def asked(self) -> None:
        """The engine's first call to Kiro is under way, and Crew's request for its view."""
        loop = asyncio.get_running_loop()
        self._end = loop.call_later(hung_after_secs(), self.set)
        self._late_from = loop.time() + HUNG_AFTER_SECS

    def answered(self) -> None:
        """The view came, or an error for it. That stops the clock, except when it comes late
        while a start waits: once its call has ended the engine answers too, with nothing
        learned, and what it starts then can hang as well."""
        if self.start_waits and asyncio.get_running_loop().time() >= self._late_from:
            return
        if self._end is not None:
            self._end.cancel()
        self.clear()


class KasStartHung(AcpRuntimeError):
    """The start was given up because the engine's first calls to Kiro got no answer."""

    transient = True
    #: Counted as a start that failed, so a second Resume in a row is not run again.
    session_start_failed = True
    #: A chat whose provider cannot start again itself is started once more by its claim.
    new_start_reads_again = True

    def __init__(self) -> None:
        super().__init__(
            f"This chat could not start: Kiro gave no answer in {hung_after_secs():.0f} s. "
            "Check that this machine is online and that your Kiro sign-in or API key still "
            "works, then send again."
        )


async def unless_hung(
    runtime: AcpRuntime,
    start: Awaitable[_T],
    *,
    when: bool = True,
    admitted: asyncio.Event | None = None,
) -> _T:
    """Await *start*, the first session on *runtime*; :class:`KasStartHung` when it hangs.

    The engine is marked dead, so *start* fails and cleans up as it does when an engine died,
    and the caller's own cleanup ends the process. A start that waits its turn in the start
    queue is left to wait: *admitted* is set when it leaves it. A load answers ``None`` for a
    dead engine, which would lose the chat's own record, so its answer is not used. With
    *when* false the start is only awaited.
    """
    read = getattr(runtime, "_account_read_hung", None)
    if not when or not isinstance(read, AccountRead):
        return await start
    hung: AccountRead = read
    ended = False

    async def end_when_hung() -> None:
        nonlocal ended
        if admitted is not None:
            await admitted.wait()
        hung.start_waits = True
        await hung.wait()
        ended = True
        runtime._mark_dead("no answer from Kiro at its start", expected=True)

    watch = asyncio.ensure_future(end_when_hung())
    try:
        answer = await start
    except AcpRuntimeError:
        if not ended:
            raise
    finally:
        watch.cancel()
        hung.start_waits = False
    if not ended:
        return answer
    raise KasStartHung()


def end_given_up(
    runtime: AcpRuntime, end: Callable[[], Awaitable[None]], *, resumes: str = ""
) -> asyncio.Task[None]:
    """Run *end*, the kill of *runtime* and what follows it, beside the next start.

    The kill keeps its whole ladder, with a shorter wait before the SIGKILL. Its process
    stays on the PID record until it is gone, so the orphan sweep ends what outlives a kill
    that failed or a gateway that died.
    """
    runtime._KILL_TERM_TIMEOUT = GIVEN_UP_EXIT_SECS

    async def run() -> None:
        try:
            try:
                await end()
            except asyncio.CancelledError:
                # A loop that closes (a chat in a terminal) cancels once and then waits for
                # its tasks. The kill may not have reached its SIGKILL: finish it.
                await end()
                raise
        except Exception:
            logger.warning("Ending the engine of a given-up start failed", exc_info=True)

    task = asyncio.ensure_future(run())
    _ENDING[task] = resumes
    task.add_done_callback(lambda done: _ENDING.pop(done, None))
    return task


async def given_up_ended(resumes: str | None = None) -> None:
    """Wait for the engines given up: those that were to resume *resumes*, or all of them.

    Two engines must not hold one saved conversation, so a resume waits here before it loads.
    By then its own engine has started, which takes longer than the end of the last one.
    """
    while ending := [task for task, sid in _ENDING.items() if resumes in (None, sid)]:
        await asyncio.wait(ending)
        await asyncio.sleep(0)  # each takes itself off the list in its done callback
