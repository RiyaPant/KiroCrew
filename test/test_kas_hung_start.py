"""A KAS start whose engine gets no answer from Kiro is ended early and run again at once.

What these tests pin: the engine's late view of its settings ends its process, on every try;
the next engine does not wait for that process to exit, and the process is ended for certain;
a view that comes in time, another failure and a cancelled start behave as they did; and a
hung resume is resumed again, never beside the engine that was to load it.
"""

from __future__ import annotations

import asyncio
import importlib
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp import kas_shared_model_picker as picker
from kiro_crew.acp import runtime_spawn_launch
from kiro_crew.acp.session_handle_runtime_contract import (
    AcpRequestTimeout,
    AcpRuntimeDead,
    AcpRuntimeError,
)
from kiro_crew.agent_sdk import kas_model_catalog
from kiro_crew.config import KiroCrewConfig
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.session import SessionManager
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import await_until

_SERVING = {
    "_meta": {"kiro": {"sharedModelPicker": True, "extensionMethods": [picker.GET_STATE_METHOD]}}
}


#: Read at import, before a fixture shortens it.
_HUNG_START = importlib.import_module("kiro_crew.acp.kas_hung_start")
_HUNG_AFTER_SECS = _HUNG_START.HUNG_AFTER_SECS
_LAST_HUNG_AFTER_SECS = getattr(_HUNG_START, "LAST_HUNG_AFTER_SECS", 0.0)


#: The engine ends each of its calls to Kiro after this time and goes on with its start.
_ENGINES_OWN_LIMIT = 10.0


def test_the_last_try_has_room_for_a_start_that_is_slow_and_alive():
    """6.1 s is the answer measured where a round trip takes 0.56 s. Where it takes over a
    second there is none in the engine's ten, and the start still goes on to its first words."""
    assert 6.1 < _HUNG_AFTER_SECS < _ENGINES_OWN_LIMIT < 30 <= _LAST_HUNG_AFTER_SECS <= 45


def _hung_start() -> ModuleType:
    """Imported here, so that on a tree without it each test fails on its own."""
    return importlib.import_module("kiro_crew.acp.kas_hung_start")


class _Engine:
    """One process: its session start and its settings view answer, or hang until it ends."""

    def __init__(self, *, answers: bool, handle: object = None):
        self.answers, self.handle, self.kills = answers, handle, []
        self.pid = UNALLOCATABLE_PID
        #: The process exits on its kill at once; cleared, it ignores the kill until set.
        self.exits = asyncio.Event()
        self.exits.set()
        self.gone = self.pid_left = False
        self.ended = asyncio.Event()
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.gate.set()
        self.marked: list[str] = []
        self._agent_capabilities, self._answer_tasks = _SERVING, set()
        self._harness = SimpleNamespace()
        self._account_read_hung: asyncio.Event | None = None  # an ``AccountRead``

    async def spawn(self, **_kw: object) -> None:
        self.limit = _hung_start().hung_after_secs()
        runtime_spawn_launch._start_shared_model_picker_read(self)  # type: ignore[arg-type]

    async def _hang(self) -> None:
        await self.ended.wait()
        raise AcpRuntimeDead("killed")

    async def _send_and_await(self, *_a: object, **_kw: object) -> dict:
        if not self.answers:
            await self._hang()
        return {"settings": []}

    async def create_session(self, *, on_gate_acquired=None, **_kw: object) -> object:
        self.started.set()
        if on_gate_acquired is not None:
            await self.gate.wait()
            on_gate_acquired(0, "session_new")
        if not self.answers:
            await self._hang()
        return self.handle

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.kills.append(reason)
        self.ended.set()
        await self.exits.wait()
        if self.pid_left:
            raise RuntimeError("still draining")
        self.process_tree_confirmed_dead = self.gone = True

    def _mark_dead(self, reason: str, *, expected: bool = False) -> None:
        self.marked.append(reason)
        self.ended.set()

    async def settle_stderr(self) -> None: ...

    def is_alive(self) -> bool:
        return not self.ended.is_set()

    def __getattr__(self, name: str) -> object:
        value = MagicMock(return_value=False)
        self.__dict__[name] = value
        return value


@pytest.fixture(autouse=True)
def _soon(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(kas_model_catalog, "spawn_identity", lambda _harness: "")
    try:
        soon = 0.01
        _floor_monkeypatch.setattr(
            _hung_start(), "HUNG_AFTER_SECS", soon
        )  # flake-ok: the tests wait for the event it sets, never for the time
        _floor_monkeypatch.setattr(
            _hung_start(), "LAST_HUNG_AFTER_SECS", 2 * soon, raising=False
        )  # flake-ok: the tests wait for the event it sets, never for the time
    except ModuleNotFoundError:
        pass  # a tree without it: each test fails on its own


async def _start(engines: list[_Engine], tmp_path: Path, *, resume: str = "") -> AcpProvider:
    provider = AcpProvider(acp_backend="kas")
    provider._client._work_dir = str(tmp_path)
    provider._client._resume_session_id = resume
    with (
        patch("kiro_crew.providers.acp.AcpRuntime", side_effect=engines),
        patch(
            "kiro_crew.providers.acp.AcpSessionProvider",
            side_effect=lambda h, r, **kw: MagicMock(_handle=h, _runtime=r, resumed=False),
        ),
    ):
        start = asyncio.ensure_future(provider._start_kiro_runtime())
        try:
            await await_until(start, what="a start with an engine that answers nothing")
        finally:
            start.cancel()
    return provider


def _handle() -> MagicMock:
    handle = MagicMock(session_id="sess-1", memory_mode="persistent", available_models=[])
    handle.set_model = AsyncMock()
    handle.refresh_available_models = AsyncMock(return_value=[])
    return handle


@pytest.mark.asyncio
async def test_a_hung_start_is_ended_and_run_once_more(tmp_path: Path, caplog):
    hung, good = _Engine(answers=False), _Engine(answers=True, handle=_handle())
    with caplog.at_level("INFO", logger="kiro_crew.providers.acp"):
        provider = await _start([hung, good], tmp_path)
    assert len(hung.marked) == len(hung.kills) == 1 and not good.kills
    assert provider._client._runtime is good
    ours = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.providers.acp"]
    said = [line for line in ours if "starting once more" in line]
    assert len(said) == 1 and "no answer from Kiro" in said[0]


@pytest.mark.asyncio
async def test_every_try_has_the_limit_and_the_last_ones_failure_is_the_starts(tmp_path: Path):
    """No engine is waited for longer than the first, and the person gets a plain reason."""
    engines = [_Engine(answers=False), _Engine(answers=False)]
    with pytest.raises(_hung_start().KasStartHung) as raised:
        await _start(engines, tmp_path)
    await _hung_start().given_up_ended()
    assert [len(engine.marked) for engine in engines] == [1, 1]
    assert all(engine.gone for engine in engines)
    assert "Kiro gave no answer" in str(raised.value) and raised.value.new_start_reads_again
    assert raised.value.session_start_failed  # so Resume is not run a third time in a row


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("claim", "resume", "last"),
    [(None, "", [False, True]), (False, "", [False, False]), (True, "", [True])]
    + [(False, "sess-1", [False, True])],
    ids=["nobody-after", "the-claim-after", "the-claims-own", "a-replay"],
)
async def test_only_the_last_try_has_the_long_limit(
    tmp_path: Path, claim: bool | None, resume: str, last: list[bool]
):
    """A line slower than the others allow starts on the last try, whoever makes it."""
    engines = [_Engine(answers=False) for _ in last]
    module = _hung_start()
    load = AsyncMock(return_value=None)
    tries = _tries().one_try(claim) if claim is not None else nullcontext()
    with tries, patch.object(AcpProvider, "_load_session_with_retry", load):
        with pytest.raises(module.KasStartHung):
            await _start(engines, tmp_path, resume=resume)
    limits = {False: module.HUNG_AFTER_SECS, True: module.LAST_HUNG_AFTER_SECS}
    assert [engine.limit for engine in engines] == [limits[is_last] for is_last in last]


class _SlowEngine(_Engine):
    """Answers *needs* seconds after its first call, if Crew waits that long: no real time."""

    needs = _ENGINES_OWN_LIMIT + 2

    async def spawn(self, **kw: object) -> None:
        await super().spawn(**kw)
        self.answers = self.limit >= self.needs

    async def _send_and_await(self, *a: object, timeout: float = 0.0, **kw: object) -> dict:
        if timeout < self.needs:
            raise AcpRequestTimeout("view", timeout)
        return await super()._send_and_await(*a, **kw)


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", [None, True], ids=["cron-or-sub-agent", "the-claims-own"])
async def test_an_engine_that_answers_after_ten_seconds_gets_its_chat_on_the_last_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claim: bool | None
):
    """Both waits must allow it: the start's limit, and that of the request that asks."""
    monkeypatch.setattr(
        _hung_start(), "LAST_HUNG_AFTER_SECS", _LAST_HUNG_AFTER_SECS
    )  # flake-ok: the engine answers at once or never, so nothing waits this long
    engines = [_SlowEngine(answers=True, handle=_handle()) for _ in range(1 if claim else 2)]
    with _tries().one_try(claim):
        provider = await _start(list(engines), tmp_path)
    *short, last = engines
    assert provider._client._runtime is last and not last.marked
    assert [len(engine.marked) for engine in short] == [1] * len(short)


@pytest.mark.asyncio
@pytest.mark.parametrize("queued", [False, True])
async def test_a_view_that_comes_late_does_not_stop_the_clock_of_the_last_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, queued: bool
):
    """With no line to Kiro the engine answers the view after its own ten seconds, with an
    error, and its session start can still hang. A start in the queue has not begun yet."""
    module = _hung_start()
    monkeypatch.setattr(module, "LAST_HUNG_AFTER_SECS", 0.2)  # flake-ok: later is as good
    engine = _Engine(answers=False, handle=_handle())
    told = asyncio.Event()

    async def view(*_a: object, **_kw: object) -> dict:
        await asyncio.sleep(3 * module.HUNG_AFTER_SECS)  # flake-ok: a lower bound is all it needs
        told.set()
        raise AcpRuntimeError("the configuration cannot be read now")

    engine._send_and_await = view  # type: ignore[method-assign]
    if queued:
        engine.gate.clear()
    with _tries().one_try():
        start = asyncio.ensure_future(_start([engine], tmp_path))
        await await_until(told, what="the late view")
        await asyncio.gather(*engine._answer_tasks)
        assert not engine.marked
        if queued:
            engine.answers = True
            engine.gate.set()
            assert (await await_until(start))._client._runtime is engine
        else:
            with pytest.raises(module.KasStartHung):
                await await_until(start, what="the end of the last try")
    assert len(engine.marked) == (0 if queued else 1)


@pytest.mark.asyncio
async def test_a_refill_of_the_warm_pool_in_a_claim_makes_its_own_last_try():
    """No claim starts the pool again, so its second engine has the longer limit."""
    manager, seen = SessionManager(KiroCrewConfig()), []
    manager._pool._pool_size = 1

    async def fill() -> None:
        seen.append(_tries().ONE_TRY.get())

    with patch.object(manager, "_fill_warm_pool", fill), _tries().one_try(False):
        manager._schedule_replenish()
        await await_until(asyncio.gather(*manager._background_tasks), what="the refill")
        assert seen == [None] and _tries().ONE_TRY.get() is False


@pytest.mark.parametrize("last", [False, True])
def test_the_error_names_the_time_it_waited(monkeypatch: pytest.MonkeyPatch, last: bool):
    module = _hung_start()
    monkeypatch.setattr(module, "HUNG_AFTER_SECS", _HUNG_AFTER_SECS)  # flake-ok: text only, no wait
    longest = _LAST_HUNG_AFTER_SECS
    monkeypatch.setattr(module, "LAST_HUNG_AFTER_SECS", longest)  # flake-ok: text only, no wait
    with module.last_try(last):
        seconds = _LAST_HUNG_AFTER_SECS if last else _HUNG_AFTER_SECS
        assert f"no answer in {seconds:.0f} s" in str(module.KasStartHung())


@pytest.mark.asyncio
async def test_a_request_that_times_out_before_the_limit_is_no_answer():
    """On the last try both end at the same time, in either order."""
    engine = _Engine(answers=True)
    engine._send_and_await = AsyncMock(  # type: ignore[method-assign]
        side_effect=AcpRequestTimeout("view", 10)
    )
    await engine.spawn()
    await asyncio.gather(*engine._answer_tasks)
    assert engine._account_read_hung is not None and engine._account_read_hung.is_set()


@pytest.mark.asyncio
async def test_the_next_engine_does_not_wait_for_the_one_given_up(tmp_path: Path):
    """The kill of an engine that ignores its SIGTERM takes seconds; it is still finished."""
    hung, good = _Engine(answers=False), _Engine(answers=True, handle=_handle())
    hung.exits.clear()
    provider = await _start([hung, good], tmp_path)
    assert provider._client._runtime is good
    assert len(hung.kills) == 1 and not hung.gone
    ended = asyncio.ensure_future(_tries().given_up_engines_ended())  # as the gateway's close
    await asyncio.sleep(0)
    assert not ended.done()
    hung.exits.set()
    await await_until(ended)
    assert hung.gone and not provider._kas_shutdown_unconfirmed


@pytest.mark.asyncio
async def test_a_loop_that_closes_still_finishes_the_end():
    """``asyncio.run`` cancels what is left and waits for it, before a signal may have gone out."""
    entered, calls = asyncio.Event(), []

    async def end() -> None:
        calls.append("began")
        if len(calls) == 1:
            entered.set()
            await asyncio.Event().wait()
        calls.append("ended")

    task = _hung_start().end_given_up(SimpleNamespace(), end)
    await await_until(entered, what="the kill")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == ["began", "began", "ended"]


@pytest.mark.asyncio
async def test_the_gateways_close_saves_the_chats_before_it_waits_for_an_end():
    """A restart gives the close few seconds: a slow kill must not cost the session map."""
    manager, order = SessionManager(KiroCrewConfig()), []
    saved, gone = asyncio.Event(), asyncio.Event()
    save = manager._session_map.aclose

    async def aclose() -> None:
        order.append("saved")
        await save()
        saved.set()

    async def end() -> None:
        await gone.wait()
        order.append("ended")

    _hung_start().end_given_up(SimpleNamespace(), end)
    with patch.object(manager._session_map, "aclose", aclose):
        closing = asyncio.ensure_future(manager.close_all())
        await await_until(saved, what="the session map saved")
        assert not closing.done()
        gone.set()
        await await_until(closing, what="the close")
    assert order == ["saved", "ended"]


@pytest.mark.asyncio
async def test_an_engine_whose_end_is_not_confirmed_stays_on_record(tmp_path: Path, caplog):
    hung, good = _Engine(answers=False), _Engine(answers=True, handle=_handle())

    async def kill(**_kw: object) -> None:
        raise RuntimeError("still draining")

    hung.kill = kill  # type: ignore[method-assign]
    provider = await _start([hung, good], tmp_path)
    await _hung_start().given_up_ended()
    assert provider._client._runtime is good and provider._kas_shutdown_unconfirmed
    assert provider._kas_unconfirmed_runtime.runtime is hung
    assert "Ending the engine of a given-up start failed" in caplog.text


@pytest.mark.asyncio
async def test_a_bot_chat_with_app_tools_waits_for_the_end(tmp_path: Path):
    """Its record of app servers names one start at a time, so its kill never runs beside one."""
    hung, good = _Engine(answers=False), _Engine(answers=True, handle=_handle())
    start = "kiro_crew.providers.acp_runtime_start"
    with (
        patch(f"{start}._bot_chat_with_apps", return_value=True),
        patch(f"{start}.end_given_up") as beside,
    ):
        provider = await _start([hung, good], tmp_path)
    beside.assert_not_called()
    assert hung.gone and provider._client._runtime is good


@pytest.mark.asyncio
async def test_the_claims_second_start_makes_one_try(tmp_path: Path):
    """Three engines for one message, not four."""
    first, never = _Engine(answers=False), _Engine(answers=True, handle=_handle())
    with _tries().one_try(), pytest.raises(_hung_start().KasStartHung):
        await _start([first, never], tmp_path)
    assert len(first.marked) == 1 and not never.started.is_set()


def _tries() -> ModuleType:
    return importlib.import_module("kiro_crew.agent_sdk.start_tries")


async def _late(engine: _Engine) -> None:
    assert engine._account_read_hung is not None
    await await_until(engine._account_read_hung)


@pytest.mark.asyncio
async def test_a_hung_resume_is_resumed_again(tmp_path: Path):
    """The load answers ``None`` when its engine died, which would start a new session."""
    hung, good = _Engine(answers=False), _Engine(answers=True)
    asked: list[tuple[object, str]] = []

    async def load(_self: object, runtime: _Engine, _file: str, sid: str, *_a, **_kw):
        asked.append((runtime, sid))
        if runtime.answers:
            return _handle()
        await runtime.ended.wait()
        return None

    with patch.object(AcpProvider, "_load_session_with_retry", load):
        provider = await _start([hung, good], tmp_path, resume="sess-1")
    assert asked == [(hung, "sess-1"), (good, "sess-1")]
    assert not hung.started.is_set() and not good.started.is_set()
    assert not provider._history_replay_needed


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [AcpRuntimeError("refused"), AcpRuntimeDead("died")])
async def test_another_failure_is_passed_on_as_it_is(error: Exception):
    engine = _Engine(answers=True)
    engine._account_read_hung = _hung_start().AccountRead()

    async def fails() -> None:
        raise error

    with pytest.raises(type(error)) as raised:
        await _hung_start().unless_hung(engine, fails())
    assert raised.value is error and not engine.marked


@pytest.mark.asyncio
async def test_an_answer_in_time_ends_the_watch(tmp_path: Path):
    """Set and cleared by the read itself, so a view that came late ends nothing later."""
    engine = _Engine(answers=True)
    await engine.spawn()
    await asyncio.gather(*engine._answer_tasks)
    assert engine._account_read_hung is not None and not engine._account_read_hung.is_set()


@pytest.mark.asyncio
async def test_a_cancelled_start_is_cancelled_and_leaves_no_watch():
    engine = _Engine(answers=False)
    engine._account_read_hung = _hung_start().AccountRead()
    start = asyncio.ensure_future(_hung_start().unless_hung(engine, engine.create_session()))
    await await_until(engine.started)
    before = len(asyncio.all_tasks())
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    engine._account_read_hung.set()
    await asyncio.sleep(0)
    assert not engine.marked and len(asyncio.all_tasks()) < before


@pytest.mark.asyncio
async def test_a_start_in_the_queue_is_left_to_wait(tmp_path: Path):
    """Ended there, it would still take its place, and then a second one."""
    hung, good = _Engine(answers=False), _Engine(answers=True, handle=_handle())
    hung.gate.clear()
    start = asyncio.ensure_future(_start([hung, good], tmp_path))
    await await_until(hung.started)
    await _late(hung)
    await asyncio.sleep(0)
    assert not hung.marked
    hung.gate.set()
    provider = await await_until(start)
    assert len(hung.marked) == 1 and provider._client._runtime is good


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [True, False])
async def test_a_resume_loads_only_once_the_engine_given_up_is_gone(
    tmp_path: Path, confirmed: bool
):
    """Two engines on one saved conversation could both write its record."""
    hung, good = _Engine(answers=False), _Engine(answers=True)
    hung.exits.clear()
    waits, ended = asyncio.Event(), _hung_start().given_up_ended
    seen: list[bool] = []

    async def load(_self: object, runtime: _Engine, *_a: object, **_kw: object):
        if runtime.answers:
            seen.append(hung.gone)
            return _handle()
        await runtime.ended.wait()
        return None

    async def waited(resumes: str) -> None:
        if hung.kills:
            waits.set()
        await ended(resumes)

    with (
        patch.object(AcpProvider, "_load_session_with_retry", load),
        patch("kiro_crew.providers.acp_runtime_start.given_up_ended", waited),
    ):
        start = asyncio.ensure_future(_start([hung, good], tmp_path, resume="sess-1"))
        await await_until(waits, what="the second try waiting for the first engine")
        assert not seen
        if not confirmed:
            hung.pid_left = True
        hung.exits.set()
        if confirmed:
            await await_until(start)
        else:  # the claim's start takes over, as before
            with pytest.raises(_hung_start().KasStartHung):
                await await_until(start)
    assert seen == ([True] if confirmed else [])


@pytest.mark.asyncio
async def test_a_hung_new_session_after_a_failed_load_does_not_load_again(tmp_path: Path):
    """The first try gave the record up and replays it: loaded too, it would be read twice."""
    hung, good = _Engine(answers=False), _Engine(answers=True, handle=_handle())
    load = AsyncMock(return_value=None)
    with patch.object(AcpProvider, "_load_session_with_retry", load):
        provider = await _start([hung, good], tmp_path, resume="sess-1")
    assert load.await_count == 1 and provider._history_replay_needed
    assert len(hung.marked) == 1 and good.started.is_set()


@pytest.mark.asyncio
async def test_a_replay_that_hangs_twice_is_not_started_by_the_claim(tmp_path: Path):
    """The claim's new provider would load the record that was given up, for up to minutes."""
    load = AsyncMock(return_value=None)
    with patch.object(AcpProvider, "_load_session_with_retry", load):
        with pytest.raises(_hung_start().KasStartHung) as raised:
            await _start([_Engine(answers=False), _Engine(answers=False)], tmp_path, resume="s")
    assert load.await_count == 1 and raised.value.new_start_reads_again is False


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [False, True])
async def test_a_view_that_timed_out_stays_late_and_an_error_is_an_answer(answered: bool):
    """A start can wait in the queue for longer than the view is waited for."""
    engine = _Engine(answers=True)

    async def fails(*_a: object, **_kw: object) -> dict:
        assert engine._account_read_hung is not None
        await await_until(engine._account_read_hung)
        raise AcpRuntimeError("cannot be read") if answered else AcpRequestTimeout("view", 10)

    engine._send_and_await = fails  # type: ignore[method-assign]
    await engine.spawn()
    hung = engine._account_read_hung
    await asyncio.gather(*engine._answer_tasks)
    assert hung is not None and hung.is_set() is not answered
