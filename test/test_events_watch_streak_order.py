"""A gated pull request watch on the Event service starts and ends its failure streaks
as the monitor loop does.

The loop counts a failed cycle only where a turn raised (``turn_failures``) and clears
both streaks only in the landed branch of ``stop_recovery`` (``notify_cycle_landed``). A
row counts by the cause the exception arm left and clears on the mark the landed branch
leaves (``mcp_watch_turns.landed``), in the order of the facts (``next_seq``), over a
restart too. A real ``events.db`` holds the rows, as in ``test_events_watch_turn_limits``.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from typing import Any

import pytest
from test_events_mcp_source import _sent
from test_events_watch_delivery_limits import _red_again, _Refusing
from test_events_watch_turn_limits import (  # noqa: F401 - the fixtures and the world
    ADDRESS,
    _events_started_on,
    _gated_defaults,
    _restart,
    _settled,
    _slot,
    _took,
    _World,
)

from kiro_crew.dashboard import mcp_watch_turns
from kiro_crew.events import pr_watch_gated
from kiro_crew.events.api import HEALTH_GONE
from kiro_crew.events.mcp_watch_rows import next_seq
from kiro_crew.testing.wait import async_wait_until

STANDDOWN = pr_watch_gated.FAILED_TURNS_STANDDOWN


async def _wake_turn(
    world: _World, row_id: str, *, stop: str = "end_turn", cause: str = "", landed: bool = False
) -> None:
    """One wake of *row_id* runs as a turn that ends with *stop*: *cause* is what its
    exception arm left, and *landed* says it reached the runner's landed branch, which
    runs after the turn marker is retired."""
    _red_again(world)
    occurrence = await world.wake_gated(row_id, after=120)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((row_id, occurrence)))
    slot._last_stop_reason, slot._last_turn_cause = stop, cause
    mcp_watch_turns.retired(slot)
    if landed:
        mcp_watch_turns.landed(slot)
    await _settled()
    await mcp_watch_turns.flush()


async def _person_lands(generation: int = 99) -> None:
    slot = _slot(generation=generation)
    await mcp_watch_turns.admitted(slot, {"meta": {}})
    mcp_watch_turns.retired(slot)
    mcp_watch_turns.landed(slot)
    await mcp_watch_turns.flush()


def _streaks(world: _World, row_id: str) -> tuple[int, int]:
    loop = world.loop(row_id)
    return loop.consecutive_failed_cycles, loop.consecutive_start_failures


# -- every way a turn ends --------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stop", "cause", "landed", "after"),
    [
        pytest.param("end_turn", "", True, (0, 0), id="landed"),
        pytest.param("cancelled", "", True, (0, 0), id="stopped-by-the-person-landed"),
        pytest.param("max_tokens", "", True, (0, 0), id="other-stop-landed-never-counts"),
        pytest.param("end_turn", "", False, (2, 0), id="empty-retry-or-recovery-queued"),
        pytest.param("stale_recover", "", False, (2, 0), id="stall-recovery"),
        pytest.param("cancelled", "", False, (2, 0), id="cancelled-mid-call"),
        pytest.param("", "", False, (2, 0), id="pre-dispatch-fault-or-process-died"),
        pytest.param("", "failed", False, (3, 0), id="died-after-it-started"),
        pytest.param("", "start_failure", False, (2, 1), id="start-failed"),
    ],
)
async def test_each_way_a_wake_turn_ends_counts_as_the_loop_counts_it(
    tmp_path: Path, stop: str, cause: str, landed: bool, after: tuple[int, int]
) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    for _ in range(2):
        await _wake_turn(world, gated, stop="", cause="failed")
    assert _streaks(world, gated) == (2, 0)
    await _wake_turn(world, gated, stop=stop, cause=cause, landed=landed)
    assert _streaks(world, gated) == after


@pytest.mark.asyncio
async def test_a_wake_that_keeps_dying_stands_down_at_five(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    for n in range(1, STANDDOWN):
        await _wake_turn(world, gated, stop="", cause="failed")
        assert _streaks(world, gated) == (n, 0), "a dying turn clears nothing"
    await _wake_turn(world, gated, stop="", cause="failed")
    assert world.row(gated)["health"] == HEALTH_GONE
    assert world.stopped[-1].stopped_reason == pr_watch_gated.CONSECUTIVE_FAILURE_REASON


@pytest.mark.asyncio
async def test_a_landed_turn_after_four_deaths_keeps_the_watch(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    for _ in range(STANDDOWN - 1):
        await _wake_turn(world, gated, stop="", cause="failed")
    await _wake_turn(world, gated, stop="max_tokens", landed=True)
    assert world.row(gated)["health"] != HEALTH_GONE, "a landed turn is not the fifth"
    assert _streaks(world, gated) == (0, 0)


def test_the_runner_tells_a_landed_turn_only_in_its_landed_branch() -> None:
    """The call sits in the branch that resets the retry budgets and tells the loop: the
    branch a turn left for a retry or a recovery does not reach."""
    from kiro_crew.dashboard.chat_turn import stop_recovery

    tree = ast.parse(Path(stop_recovery.__file__).read_text(encoding="utf-8"))

    def calls(node: ast.AST) -> set[str]:
        return {
            n.func.attr
            for n in ast.walk(node)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        }

    branches = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.If) and "clear_shared_deaths" in calls(ast.Module(node.body, []))
    ]
    assert len(branches) == 1
    [branch] = branches
    assert "landed" in calls(ast.Module(branch.body, [])), "the watch is told where the loop is"
    assert "_retrying_empty" in ast.unparse(branch.test)
    assert sum("landed" in calls(n) for n in ast.walk(tree) if isinstance(n, ast.Expr)) == 1


# -- one predicate for the loop and the row ----------------------------------------------


def _faults() -> list[Any]:
    from types import SimpleNamespace

    from kiro_crew.agent_capabilities import CapabilityError

    return [
        pytest.param(SimpleNamespace(session_start_failed=True), None, "start_failure", id="start"),
        pytest.param(
            SimpleNamespace(structural_terminal=True), None, "structural_terminal", id="structural"
        ),
        pytest.param(
            RuntimeError("pool"), {"code": "memory_unavailable"}, "", id="memory-unavailable"
        ),
        pytest.param(
            CapabilityError("materialization_changed"),
            {"code": "materialization_changed"},
            "",
            id="materialization-changed",
        ),
        pytest.param(SimpleNamespace(usage_limit=True), None, "usage_limit", id="usage-limit"),
        pytest.param(RuntimeError("timeout"), None, "failed", id="died"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("exc", "meta", "kind"), _faults())
async def test_the_loop_and_the_row_read_one_predicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Any, meta: Any, kind: str
) -> None:
    """Each case ``_note_cycle_failure`` skips, charges or leaves to its own stop, on both
    paths: the loop's report and a gated row's count."""
    import kiro_crew.autonudge as autonudge
    from kiro_crew.dashboard.chat_turn import recovery

    assert recovery.cycle_failure_kind(exc, meta) == recovery.turn_cause(exc, meta) == kind
    charged: list[dict[str, Any]] = []

    class _Loops:
        async def notify_cycle_failed(self, slot_key: str, **kw: Any) -> None:
            charged.append(kw)

    monkeypatch.setattr(autonudge, "get_instance", lambda: _Loops())
    await recovery._note_cycle_failure(
        "chat-1", exc, self_wake=True, loop_id="l1", expected_generation=1, err_meta=meta
    )
    loop_charge = {"failed": [False], "usage_limit": [True]}.get(kind, [])
    assert [kw["spent_limit"] for kw in charged] == loop_charge

    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause=kind)
    row = world.row(gated)
    stopped = world.stopped[-1].stopped_reason if world.stopped else ""
    if kind == "structural_terminal":
        from kiro_crew.autonudge_service.model import STRUCTURAL_TERMINAL_REASON
        from kiro_crew.events.mcp_watch_rows import CAUSE_STRUCTURAL

        assert CAUSE_STRUCTURAL == STRUCTURAL_TERMINAL_REASON, "the loop's own stop reason"
        assert row["health"] == HEALTH_GONE and stopped == CAUSE_STRUCTURAL, "stops at once"
    elif kind == "usage_limit":
        assert row["health"] == HEALTH_GONE
        assert stopped == pr_watch_gated.CONSECUTIVE_FAILURE_REASON
    else:
        assert row["health"] != HEALTH_GONE
        assert _streaks(world, gated) == {"failed": (1, 0), "start_failure": (0, 1)}.get(
            kind, (0, 0)
        )


# -- the order of the facts ---------------------------------------------------------------


class _LandsWhileSending(_Refusing):
    """The inbox refuses the wake, and a turn lands in the chat while the sender awaits
    its reply under the row's lock."""

    def __init__(self, inner: Any, source: Any) -> None:
        super().__init__(inner)
        self.source, self.land = source, False

    def send(self, *, address: str, event: dict) -> dict:
        if self.land and "watch" in ((event.get("data") or {}).get("payload") or {}):
            self.source.note_landed(ADDRESS, next_seq())
        return super().send(address=address, event=event)


@pytest.mark.asyncio
async def test_a_refusal_after_a_landed_turn_counts_one_not_five(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    refusing = _LandsWhileSending(world.source._events._sender, world.source)
    world.source._events._sender = refusing
    gated = await world.arm_gated()
    for n in range(1, STANDDOWN):
        world.wall[0] += 60
        await world.source.on_page(gated, [], f"c{n}", False)
        await _sent(world.source)
    assert _streaks(world, gated) == (0, STANDDOWN - 1)
    refusing.land = True
    world.wall[0] += 60
    await world.source.on_page(gated, [], "c-last", False)
    await _sent(world.source)
    assert world.row(gated)["health"] != HEALTH_GONE, "the landing came before this refusal"
    assert _streaks(world, gated) == (0, 1)


def _writes_fail(world: _World, *, marks: bool = False) -> list[int]:
    """Make each turn end's write (and with *marks*, each mark's) through the source raise
    until the returned list is emptied."""
    left = [1]
    watch_turn, clear = world.source.watch_turn, world.source.clear_streaks

    async def flaky_end(*args: Any, **kw: Any) -> bool:
        if kw.get("ended") is not None and left[0]:
            raise OSError("the store is busy")
        return await watch_turn(*args, **kw)

    async def flaky_mark(chat: str, mark: int) -> bool:
        if left[0]:
            raise OSError("the store is busy")
        return await clear(chat, mark)

    world.source.watch_turn = flaky_end  # type: ignore[method-assign]
    if marks:
        world.source.clear_streaks = flaky_mark  # type: ignore[method-assign]
    return left


async def _wake_turn_kept(world: _World, row_id: str, cause: str) -> None:
    """A wake turn that ends with *cause*, its end kept (not stored yet)."""
    _red_again(world)
    occurrence = await world.wake_gated(row_id, after=120)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((row_id, occurrence)))
    slot._last_stop_reason, slot._last_turn_cause = "", cause
    mcp_watch_turns.retired(slot)
    await mcp_watch_turns.flush()


@pytest.mark.asyncio
async def test_a_landing_waits_behind_an_end_whose_write_failed(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    left = _writes_fail(world)
    await _wake_turn_kept(world, gated, "usage_limit")
    assert world.row(gated)["health"] != HEALTH_GONE, "its end is not stored yet"
    await _person_lands()
    assert [list(f) for f in mcp_watch_turns._FACTS[ADDRESS]] == [["end"], ["landed"]]
    left[0] = 0
    await mcp_watch_turns.flush()
    assert world.row(gated)["health"] == HEALTH_GONE, "the usage limit still stands it down"
    assert world.stopped[-1].stopped_reason == pr_watch_gated.CONSECUTIVE_FAILURE_REASON
    assert mcp_watch_turns._FACTS == {}


async def _land_fail_land(world: _World, gated: str) -> list[int]:
    """Four deaths stored; then a landing, a death and a landing, none stored yet."""
    for _ in range(STANDDOWN - 1):
        await _wake_turn(world, gated, stop="", cause="failed")
    assert _streaks(world, gated) == (STANDDOWN - 1, 0)
    left = _writes_fail(world, marks=True)
    await _person_lands()
    await _wake_turn_kept(world, gated, "failed")
    await _person_lands(generation=98)
    assert [list(f) for f in mcp_watch_turns._FACTS[ADDRESS]] == [["landed"], ["end"], ["landed"]]
    assert _streaks(world, gated) == (STANDDOWN - 1, 0), "nothing stored yet"
    return left


@pytest.mark.asyncio
async def test_two_landings_around_a_failed_wake_apply_in_order(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    left = await _land_fail_land(world, gated)
    left[0] = 0
    await mcp_watch_turns.flush()
    assert world.row(gated)["health"] != HEALTH_GONE, "the death was the first after a landing"
    assert _streaks(world, gated) == (0, 0), "and the second landing cleared it"


@pytest.mark.asyncio
async def test_two_landings_around_a_failed_wake_apply_in_order_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _land_fail_land(world, gated)
    await async_wait_until(lambda: len(world.kept()) == 3)
    kept = world.kept()
    assert ["landed" in record for record in kept] == [True, False, True], "kept in order"
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    _restart(monkeypatch, "second")
    world.source = world.start()
    await world.bind()
    await world.source.start()
    await mcp_watch_turns.flush()
    assert world.row(gated)["health"] != HEALTH_GONE
    assert _streaks(world, gated) == (0, 0)
    assert mcp_watch_turns._FACTS == {}


@pytest.mark.asyncio
async def test_two_landings_with_no_end_between_are_one(tmp_path: Path) -> None:
    mcp_watch_turns.landed(_slot(generation=5))
    mcp_watch_turns.landed(_slot(generation=6))
    assert len(mcp_watch_turns._FACTS[ADDRESS]) == 1


# -- a restart ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_landed_mark_outlives_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    for _ in range(STANDDOWN - 1):
        await _wake_turn(world, gated, stop="", cause="failed")
    # The source closes (a restart is under way); a person's turn lands meanwhile.
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    await _person_lands()
    assert {"landed": ADDRESS} in world.kept(), "kept on disk beside the ends"
    _restart(monkeypatch, "second")
    world.source = world.start()
    await world.bind()
    await world.source.start()
    await mcp_watch_turns.flush()
    assert _streaks(world, gated) == (0, 0), "the mark is applied at the next bind"
    assert mcp_watch_turns._FACTS == {}
    await _wake_turn(world, gated, stop="", cause="failed")
    assert _streaks(world, gated) == (1, 0), "the next death is the first"


@pytest.mark.asyncio
async def test_a_fact_of_this_process_before_the_first_bind_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    with monkeypatch.context() as quiet:
        # No flush of its own runs while the bind reads the file: only the bind writes it.
        quiet.setattr(mcp_watch_turns, "_flush_soon", lambda attempt=0: None)
        mcp_watch_turns.landed(_slot(generation=5))  # No source bound: kept in memory only.
    await world.bind()
    await async_wait_until(lambda: world.ends.exists() and {"landed": ADDRESS} in world.kept())


# -- bounded, and for its own conversation -------------------------------------------------


@pytest.mark.asyncio
async def test_no_mark_is_kept_while_mcp_events_are_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _events_started_on(monkeypatch, on=False)
    await _person_lands()
    assert mcp_watch_turns._FACTS == {}


@pytest.mark.asyncio
async def test_a_mark_goes_once_applied_or_when_no_row_wakes_the_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import kiro_crew.scheduling.chat_wakes as chat_wakes

    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    await _person_lands()
    assert mcp_watch_turns._FACTS == {} and world.source._marks == {}
    assert _streaks(world, gated) == (0, 0)
    monkeypatch.setattr(
        chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox="inbox:other")
    )
    mcp_watch_turns.landed(_slot(generation=77))
    assert mcp_watch_turns._FACTS == {}, "no live row wakes that conversation: not kept"
    assert world.source._marks == {}


@pytest.mark.asyncio
async def test_a_mark_clears_only_the_conversation_the_turn_ran_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import kiro_crew.scheduling.chat_wakes as chat_wakes

    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    # The tab switched to another saved conversation before the landed branch ran.
    monkeypatch.setattr(
        chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox="inbox:other")
    )
    await _person_lands()
    assert _streaks(world, gated) == (1, 0)
    assert ADDRESS not in mcp_watch_turns._FACTS


# -- the runner's call never waits or fails ------------------------------------------------


@pytest.mark.asyncio
async def test_landed_returns_at_once_and_a_failed_apply_is_tried_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    clear = world.source.clear_streaks
    failures = [1]

    async def flaky(chat: str, mark: int) -> bool:
        if failures[0]:
            failures[0] -= 1
            raise OSError("the store is busy")
        return await clear(chat, mark)

    world.source.clear_streaks = flaky  # type: ignore[method-assign]
    async with world.source._lock(gated):  # A sender holds the row: landed does not wait.
        with caplog.at_level(logging.WARNING, logger=mcp_watch_turns.__name__):
            mcp_watch_turns.landed(_slot(generation=99))
    await async_wait_until(lambda: _streaks(world, gated) == (0, 0))
    assert any("not recorded yet" in r.getMessage() for r in caplog.records)
    assert mcp_watch_turns._FACTS == {}


def test_landed_with_no_running_loop_raises_nothing() -> None:
    mcp_watch_turns.landed(_slot(generation=5))
    assert ADDRESS in mcp_watch_turns._FACTS, "kept for the next flush"


def test_each_terminal_arm_gives_the_watch_the_meta_it_gives_the_loop() -> None:
    """Both terminal arms ask ``turn_cause`` with the error meta they hand
    ``_note_cycle_failure``, so the row reads the same predicate on the same input."""
    from kiro_crew.dashboard.chat_turn import turn_failures

    tree = ast.parse(Path(turn_failures.__file__).read_text(encoding="utf-8"))
    arms = 0
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        calls = [
            n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        ]
        causes = [c for c in calls if c.func.id == "turn_cause"]
        loops = [c for c in calls if c.func.id == "_note_cycle_failure"]
        if not causes:
            continue
        arms += 1
        meta = next((k.value for c in loops for k in c.keywords if k.arg == "err_meta"), None)
        given = [ast.unparse(c.args[1]) if len(c.args) > 1 else None for c in causes]
        assert given == [ast.unparse(meta) if meta is not None else None], fn.name
    assert arms == 2
