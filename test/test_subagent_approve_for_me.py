"""A sub-agent run follows its chat's approve-for-me.

Kiro Agent sends its verdict on a sub-agent's call as it does on the chat's own. Crew
approves on it only for a run that a turn the mode answers asked for, while the chat is on
the mode, and only after every check of its own. The run's real permission ladder judges
here (``run_under``, ``test_trust_yolo_rule_table_children.py``).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_handlers_messaging_coverage as routes
import test_trust_yolo_rule_table_children as harness
from subagent_helpers import _mock_ctx_builder, _mock_sessions
from test_spawn_followup import _fast, _manager
from test_tool_permission import _low_fidelity_event
from test_trust_yolo_rule_table import CHMOD, shell
from test_trust_yolo_rule_table_children import _an_owner_alone, run_under  # noqa: F401 - fixtures

from kiro_crew.acp import kas_approve_for_me as engine
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.dashboard import approve_for_me, deny_override
from kiro_crew.dashboard.deny_override import SPAWN_APPROVE_FOR_ME, SPAWN_FOLLOWS_CHAT_MODE
from kiro_crew.dashboard.handlers._shared_member_scope import MemberScope
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, execution_for_store
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import turn_session
from kiro_crew.subagent_manager.admission.start_rungs import admitting_rung
from kiro_crew.testing.wait import await_until

pytestmark = harness.pytestmark

CHAT, CRON = harness.CHAT, harness.CRON
RUN = "subagent:a1"
#: A call Kiro Agent would run without asking, its content carried whole.
_VERDICT = {**harness._ROUTED, "kas_auto_approval": "classifier"}
_AGENT = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")


@pytest.fixture(autouse=True)
def _the_engine_sends_its_verdict(_floor_monkeypatch):
    _floor_monkeypatch.setattr(engine, "_ENGINE_SUPPORT", [True])


@pytest.fixture
def on_the_mode(run_under):  # noqa: F811
    """Build a run a turn on approve-for-me asked for, under a chat that is on it."""

    def _build(root: str = CHAT, **kwargs: Any) -> harness.Run:
        run = run_under(root, "normal", **kwargs)
        run.state.sessions._fold_key = lambda key: key
        hooks = SimpleNamespace(
            _config=SimpleNamespace(confirm_tools=[], confirm_tools_unknown=False)
        )
        run.state.context_builder = SimpleNamespace(hooks=hooks)
        approve_for_me.approve_for_me_keys(run.state).add(root)
        run.info._approve_for_me = True
        return run

    return _build


async def _asks(run: harness.Run, **fields: Any) -> bool:
    """Whether an ordinary call with Kiro Agent's verdict on it shows a card."""
    before = len(run.cards)
    settled = await run.call(shell(before + 1, "ls", **{**_VERDICT, **fields}))
    asked = len(run.cards) > before
    assert settled.approved is not asked
    return asked


# ── What the verdict answers ──


@pytest.mark.asyncio
async def test_a_call_kiro_agent_would_run_shows_no_card_and_is_audited(on_the_mode):
    run = on_the_mode()
    assert not await _asks(run)
    rows = [entry[1] for entry in run.log if isinstance(entry, tuple) and entry[0] == "row"]
    assert [
        {key: row["metadata"].get(key) for key in ("reason", "by", "decided_by", "crew_gate")}
        for row in rows
    ] == [{"reason": "approve_for_me", "by": "classifier", "decided_by": "kas", "crew_gate": "ran"}]


@pytest.mark.asyncio
async def test_a_call_kiro_agent_would_ask_about_shows_the_card(on_the_mode):
    assert await _asks(on_the_mode(), kas_auto_approval="")


@pytest.mark.asyncio
async def test_a_denied_command_stays_denied(on_the_mode):
    run = on_the_mode()
    assert not (await run.call(shell(1, CHMOD, **_VERDICT))).approved


@pytest.mark.asyncio
async def test_a_request_whose_content_cannot_be_read_asks(on_the_mode):
    run = on_the_mode()
    event = _low_fidelity_event(identity_verified=False)
    event.kas_auto_approval = "classifier"
    assert not (await run.call(event)).approved and len(run.cards) == 1


@pytest.mark.asyncio
async def test_a_tool_the_operator_confirms_asks(on_the_mode, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._operator_confirms_call", lambda *_a: True)
    assert await _asks(on_the_mode())


# ── Which runs follow ──


def _off(run: harness.Run) -> None:
    approve_for_me.approve_for_me_keys(run.state).clear()


_ENDS = {
    "the turn that asked was not on it": lambda run: setattr(run.info, "_approve_for_me", False),
    "the run follows the chat in nothing": lambda run: setattr(
        run.info, "_deny_follows_chat_mode", False
    ),
    "the chat left it": _off,
    "the chat is an app's": lambda run: setattr(run.slot, "_app", "notes"),
    "the chat is mirrored to Slack": lambda run: setattr(run.slot, "_slack_linked", True),
    "the run is an app's": lambda run: setattr(run.info, "app", "notes"),
    "the chat is gone": lambda run: run.state._slots.clear(),
    "the run is over": lambda run: setattr(run.info, "done", True),
}


@pytest.mark.parametrize("ends", _ENDS.values(), ids=_ENDS.keys())
@pytest.mark.asyncio
async def test_a_run_stops_following_at_its_next_call(on_the_mode, ends):
    run = on_the_mode()
    assert not await _asks(run)
    ends(run)
    assert approve_for_me.owner_allows(run.state, RUN) is False
    assert await _asks(run)


def test_a_teammate_who_may_steer_the_chat_ends_it(on_the_mode, monkeypatch):
    run = on_the_mode()
    monkeypatch.setattr(deny_override, "others_may_steer", lambda _slot: True)
    assert approve_for_me.owner_allows(run.state, RUN) is False


@pytest.mark.parametrize("bound", [CHAT, RUN])
def test_a_governance_profile_on_the_chat_or_the_run_ends_it(on_the_mode, monkeypatch, bound):
    run = on_the_mode()
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda key, _agent="": key == bound)
    assert approve_for_me.owner_allows(run.state, RUN) is False


@pytest.mark.parametrize("root, in_step", [(CRON, False), (CHAT, True)])
def test_a_run_of_a_scheduled_job_or_a_workflows_step_does_not_follow(on_the_mode, root, in_step):
    run = on_the_mode(root, in_step=in_step)
    assert approve_for_me.owner_allows(run.state, RUN) is False


def test_the_turn_that_runs_in_the_chat_now_says_nothing_of_an_earlier_run(on_the_mode):
    run = on_the_mode()
    run.slot._turn_admission_reserved = True
    run.slot._turn_owner_sent = False  # a wake-up's turn
    assert approve_for_me.owner_allows(run.state, CHAT) is False
    assert approve_for_me.owner_allows(run.state, RUN) is True


def test_a_continuation_follows_on_its_first_runs_key(on_the_mode):
    run = on_the_mode()
    run.info.done = True
    later = SubagentInfo(id="b2", task="t", parent_session_key=CHAT, conversation_key=RUN)
    later._deny_follows_chat_mode = True
    run.state.subagents._agents["b2"] = later
    assert approve_for_me.owner_allows(run.state, RUN) is False
    later._approve_for_me = True
    assert approve_for_me.owner_allows(run.state, RUN) is True


def test_kiro_agent_holds_the_runs_session_on_and_starts_its_process_for_it(on_the_mode):
    run = on_the_mode()
    approve_for_me.install(run.state)
    assert engine.may_stay_on(RUN) is True
    switch = engine.session_env(RUN, None)
    _off(run)
    assert engine.may_stay_on(RUN) is False
    assert switch != engine.session_env(RUN, None)


@pytest.mark.parametrize("owners_turn", [True, False])
def test_its_start_shows_no_card_while_it_follows(on_the_mode, owners_turn):
    """As a start under Trust. A non-owner's channel turn takes no grant of the owner's."""
    run = on_the_mode()
    approve_for_me.install(run.state)

    def _rung() -> str:
        return admitting_rung(
            run.state.subagents, CHAT, owner_grants=owners_turn, follows=True, run_key=RUN
        )

    assert _rung() == ("approve_for_me" if owners_turn else "")
    _off(run)
    assert _rung() == ""


@pytest.mark.parametrize("backend", [None, ACP_BACKEND_KAS, ACP_BACKEND_CODEX, ACP_BACKEND_CLAUDE])
@pytest.mark.parametrize("held", [False, True])
@pytest.mark.asyncio
async def test_a_spawn_starts_with_no_card_on_every_harness_unless_a_limit_holds_it(
    on_the_mode, monkeypatch, backend, held
):
    run = on_the_mode()
    approve_for_me.install(run.state)
    asked = AsyncMock(return_value=False)
    mgr = SubagentManager(
        sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder(), on_spawn_approval=asked
    )
    run.state.subagents = mgr
    monkeypatch.setattr(mgr, "_run", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.subagent_backend_guards.admission_holds",
        lambda *_a: ("its rule to ask before a sub-agent",) if held else (),
    )
    with deny_override.spawn_mode(run.state, True, approve_for_me=True):
        info = mgr.spawn("count the files", parent_session_key=CHAT, backend=backend)
    await await_until(mgr._tasks[info.id], what="the start")
    assert asked.await_count == int(held)
    assert mgr._run.await_count == int(not held)


@pytest.mark.parametrize(
    "founder, founder_policy, asked_under, follows",
    [
        (CHAT, "", CHAT, True),
        ("dashboard:other", "", "", False),
        ("dashboard:other", "auto", CHAT, False),
    ],
)
@pytest.mark.asyncio
async def test_a_run_on_another_sessions_conversation_asks(
    on_the_mode, founder, founder_policy, asked_under, follows
):
    """Its calls ask whatever the mode of the session that started the conversation."""
    run = on_the_mode()
    run.info.conversation_key = "subagent:first"
    manager = MagicMock(_global_approval_mode="", _is_yolo=None)
    manager._sessions.get_approval_policy.side_effect = {founder: founder_policy, CHAT: ""}.get
    with (
        patch.object(turn_session, "_founding_session", return_value=founder),
        patch.object(turn_session, "_approval_lineage", return_value=((founder, 1),)),
    ):
        policy = await turn_session.resolve_parent_policy(MagicMock(_manager=manager), run.info)
    assert policy == ("", asked_under)
    assert run.info._approve_for_me is follows


# ── Who may ask for a run that follows ──


@pytest.mark.parametrize(
    "caller, internal, holds",
    [(CHAT, True, True), (RUN, True, True), (CHAT, False, False), ("dashboard:other", True, False)],
)
def test_only_a_turn_the_mode_answers_asks_for_one(on_the_mode, caller, internal, holds):
    """A sub-agent that follows passes it on; a header alone proves nothing."""
    run = on_the_mode()
    request = MagicMock(headers={"X-Session-Key": caller})
    request.get = {"internal_auth": internal}.get
    assert approve_for_me.asking_turn_holds(request, run.state) is holds


def test_a_queued_start_keeps_it_until_it_runs():
    mgr = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder())
    state = object()
    with deny_override.spawn_mode(state, True, approve_for_me=True):
        for member in ("m1", "m2"):
            mgr.carry_spawn_follows(member, state)
        assert mgr._take_spawn_approve_for_me("m3", False) is True
    assert mgr._take_spawn_approve_for_me("m1", True) is True
    assert mgr._take_spawn_approve_for_me("m1", True) is False, "taken once"
    mgr._forget_pending_start("m2")
    assert mgr._take_spawn_approve_for_me("m2", True) is False
    live = mgr._agents["m4"] = SubagentInfo(id="m4", task="t")
    with deny_override.spawn_mode(state, True, approve_for_me=True):
        mgr.carry_spawn_follows("m4", state)
    assert live._approve_for_me is True


def test_a_run_that_follows_the_chat_in_nothing_never_takes_it():
    with deny_override.spawn_mode(None, False, approve_for_me=True):
        assert SPAWN_APPROVE_FOR_ME.get() is False


@pytest.fixture
def asking(monkeypatch):
    """Every asker follows its chat's mode; the ones in *on* are on approve-for-me."""

    def _set(*on: str) -> None:
        monkeypatch.setattr(deny_override, "spawned_child_follows_chat_mode", lambda *_a: True)
        monkeypatch.setattr(approve_for_me, "owner_allows", lambda _state, key: key in on)

    return _set


@pytest.fixture
def started() -> dict[str, Any]:
    """A manager double whose every start records what the run follows."""
    seen: dict[str, Any] = {}

    def _start(*_args: Any, **_kwargs: Any) -> Any:
        seen["follows"] = (SPAWN_FOLLOWS_CHAT_MODE.get(), SPAWN_APPROVE_FOR_ME.get())
        return routes._info(id="new-run")

    mgr = routes._mgr()
    mgr.continue_conversation.side_effect = mgr.spawn.side_effect = _start
    mgr.recorded_cwd.return_value = ""
    mgr.claim_retry.return_value = ""
    seen["mgr"] = mgr
    return seen


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("route", ["api_spawn", "api_spawn_continue"])
def test_a_started_or_continued_run_follows_as_the_asking_turn_does(started, asking, route, on):
    asking(*([CHAT] if on else []))
    state = routes._state(subagents=started["mgr"])
    state.sessions.get_agent_selection.return_value = ("template", "kirocrew")
    request = routes._Req(
        state,
        {"task": "go on", "parent_session": CHAT},
        match_info={"agent_id": "conv-1"},
        extra={"internal_auth": True},
    )
    request.headers["X-Session-Key"] = CHAT
    shared = "kiro_crew.dashboard.handlers._shared"
    asker = MemberScope(CHAT, True, _AGENT)
    with (
        patch(f"{shared}.member_request_scope", AsyncMock(return_value=asker)),
        patch(f"{shared}.resolve_session_memory_mode", AsyncMock(return_value="persistent")),
        patch(f"{shared}.require_owner_for_dashboard_caller", AsyncMock(return_value=None)),
        patch.object(routes.mod, "_spawn_scope_refusal", AsyncMock(return_value=None)),
    ):
        response = routes._run(getattr(routes.mod, route), request)
    assert response.status == 200, response.body
    assert started["follows"] == (True, on)


@pytest.mark.parametrize(
    "failed_run_on, asker, asker_on, follows",
    [
        (True, CHAT, True, True),
        (False, CHAT, True, False),
        (True, CHAT, False, False),
        # The owner's click in the dashboard.
        (True, "", False, True),
    ],
)
def test_a_retried_run_follows_as_the_failed_one_did(
    started, asking, monkeypatch, failed_run_on, asker, asker_on, follows
):
    asking(*([asker] if asker_on else []))
    monkeypatch.setattr(deny_override, "steer_keeps_following", lambda *_a: True)
    started["mgr"].get.return_value = routes._info(
        done=True,
        outcome="failed",
        _raw_task="do it",
        _deny_follows_chat_mode=True,
        _approve_for_me=failed_run_on,
        execution_context=execution_for_store(""),
    )
    request = routes._Req(
        routes._state(subagents=started["mgr"]),
        {},
        match_info={"agent_id": "a1"},
        extra={"internal_auth": bool(asker)},
    )
    request.headers["X-Session-Key"] = asker
    with patch.object(routes.mod, "internal_memory_scope", AsyncMock(return_value=(None, None))):
        response = routes._run(routes.mod.api_spawn_retry, request)
    assert response.status == 200, response.body
    assert started["follows"] == (True, follows)


def _steer(state: Any, asker: str, mode: str) -> Any:
    request = MagicMock()
    request.app = {"state": state}
    request.match_info = {"agent_id": "r1"}
    request.headers = {"X-Session-Key": asker}
    request.get = {"internal_auth": bool(asker)}.get
    request.json = AsyncMock(return_value={"message": "and then", "mode": mode})
    return request


@pytest.fixture
def steered(monkeypatch):
    """A live run on approve-for-me, and what a continuation of it follows."""
    mgr = _manager()
    _fast(mgr, monkeypatch)
    info = mgr._agents["r1"] = SubagentInfo(id="r1", task="t", parent_session_key=CHAT)
    info._deny_follows_chat_mode = info._approve_for_me = True
    seen: list[tuple[bool, bool]] = []

    async def _continue(_conversation: str, task: str, **_kw: Any) -> SubagentInfo:
        seen.append((SPAWN_FOLLOWS_CHAT_MODE.get(), SPAWN_APPROVE_FOR_ME.get()))
        return SubagentInfo(id="child", task=task)

    monkeypatch.setattr(mgr, "continue_conversation_async", _continue)
    monkeypatch.setattr(mgr, "steer_run", AsyncMock(return_value=(True, "")))
    monkeypatch.setattr(deny_override, "steer_keeps_following", lambda *_a: True)
    return SimpleNamespace(state=SimpleNamespace(subagents=mgr), info=info, seen=seen)


@pytest.mark.parametrize(
    "askers, follows",
    [([CHAT], True), ([""], True), (["dashboard:wake"], False), ([CHAT, "dashboard:wake"], False)],
)
@pytest.mark.asyncio
async def test_a_follow_up_follows_when_every_asker_does(steered, asking, askers, follows):
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT)
    for asker in askers:
        assert (await api_spawn_steer(_steer(steered.state, asker, "follow_up"))).status == 200
    watcher = steered.state.subagents._followup_watchers["r1"]
    steered.info.done = True
    await await_until(watcher, what="the follow-up being dispatched")
    assert steered.seen == [(True, follows)]


@pytest.mark.parametrize("asker, follows", [(CHAT, True), ("", True), ("dashboard:wake", False)])
@pytest.mark.asyncio
async def test_a_steer_from_a_turn_the_mode_does_not_answer_ends_it(
    steered, asking, asker, follows
):
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT)
    assert (await api_spawn_steer(_steer(steered.state, asker, "interrupt"))).status == 200
    assert steered.info._approve_for_me is follows
    assert steered.info._deny_follows_chat_mode is True
