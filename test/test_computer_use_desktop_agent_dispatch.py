"""The desktop agent at the chokepoint: the hold, the pointer rule and the screenshot switch.

The real dispatcher runs over the shipped fake backend. A desktop session is a session
key the installed slot-origin lookup names as ``desktop_agent``; the hold is one on
injected fakes, so nothing reads the real input clock. The screenshot spool is moved
into the test's own directory, so "no file written" is read off a directory nothing
else writes to.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from aiohttp.test_utils import TestClient, TestServer
from computer_use_api_helpers import (  # noqa: F401 -- fixtures are requested by name
    _client,
    _reset_ctx,
    home_fixture,
    mock_sel_fixture,
    no_agent_spec_rewrite,
    no_real_probe,
    profiles_dir_fixture,
)

from kiro_crew import mcp_computer
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import desktop_agent, enable_state, gate
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity
from kiro_crew.computer_use.desktop_agent.hold import (
    CG_EVENT_KEY_DOWN,
    CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_MOUSE_MOVED,
    CG_EVENT_SCROLL_WHEEL,
    HANDS_QUIET_SECS,
    REFUSAL_NOT_RUNNING,
    REFUSAL_PAUSED,
    REFUSAL_PERSON_ACTIVE,
    REFUSAL_PERSON_THERE,
    REFUSAL_POINT_OLD,
    REFUSAL_POINTER_BUSY,
    REFUSAL_STOPPED,
    RUN_RUNNING,
    Hold,
)
from kiro_crew.computer_use.types import (
    OBS_SCREENSHOT,
    OBS_SUPPRESSED_DESKTOP_NOTE,
    OBS_SUPPRESSED_NOTE,
    OBS_UNCHECKED_DESKTOP_NOTE,
    STATE_KEY_DESKTOP_AGENT_SCREENSHOTS,
    ComputerUseError,
    DriverResult,
)
from kiro_crew.dashboard.handlers import computer_use as cu_api
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel_api
from kiro_crew.dashboard.handlers.computer_use import KeystoneFieldRefused, keystone_patch
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

PAYLOAD_SCREENSHOT = gate.PAYLOAD_SCREENSHOT
DESK = "dashboard:chat-1-100"
OTHER = "dashboard:chat-2-100"
#: A background ``spawn_run`` child of the desktop chat.
CHILD = "subagent:child-1"
#: A second desktop chat (New request), and a child of it.
DESK_B = "dashboard:chat-3-100"
CHILD_B = "subagent:child-b"
#: A sub-agent whose parent the lookup cannot read.
LOST = "subagent:lost"
DESKTOP_SLOTS = (DESK, DESK_B)
PARENTS: dict[str, "str | None"] = {CHILD: DESK, CHILD_B: DESK_B, LOST: None}
FILES = {"app": "Fake Files"}
DRAW = {"app": "Fake Draw"}
#: The owner turned the desktop agent's screenshots off.
OFF = {STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: False}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Idle:
    def __init__(self) -> None:
        self.by_type: dict[int, float] = {}

    def __call__(self, event_type: int) -> float:
        return self.by_type.get(event_type, 3600.0)


@pytest.fixture
def keystone(home: Path):
    def write(**extra: Any) -> None:
        body = {"enabled": True, **extra}
        (home / "computer_use.json").write_text(json.dumps(body), encoding="utf-8")

    write()
    return write


@pytest.fixture
def fake(keystone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    shots = tmp_path / "shots"
    shots.mkdir()
    monkeypatch.setattr(cu_service, "_shot_dir", lambda: str(shots))

    def fresh() -> None:
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()

    fresh()
    backend = cu_backend.get_shared_backend()
    assert isinstance(backend, FakeComputerUseBackend)
    backend.shots = shots  # type: ignore[attr-defined]
    monkeypatch.setattr(backend, "frontmost", lambda _app: True)
    try:
        yield backend
    finally:
        fresh()


@pytest.fixture
def idle() -> Idle:
    return Idle()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def held(idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Iterator[Hold]:
    def passes(secs: float) -> None:
        # The wait for the person passes the time on the injected clock, not the real one.
        clock.now += secs
        for event_type in idle.by_type:
            idle.by_type[event_type] += secs

    fresh = Hold(idle_reader=idle, frontmost=lambda pid: True, clock=clock, wait=passes)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    identity.install_lookups(
        slot_origin=lambda key: "desktop_agent" if key in DESKTOP_SLOTS else "",
        parent_of=lambda key: PARENTS.get(key, ""),
    )
    try:
        yield fresh
    finally:
        fresh.reset()
        identity.clear_lookups()


def _calls(backend: Any, name: str) -> list[dict[str, Any]]:
    return [kwargs for method, kwargs in backend.calls if method == name]


def _get_state(key: str) -> str:
    return tools.dispatch_tool(
        "computer_get_state", {**FILES, "screenshot": True}, session_key=key, attested=True
    )


# ── the tool surface ──


def test_the_tool_list_is_still_the_eleven_tools() -> None:
    assert [tool["name"] for tool in mcp_computer._tool_definitions()] == [
        "computer_list_apps",
        "computer_launch_app",
        "computer_get_state",
        "computer_click",
        "computer_drag",
        "computer_type_text",
        "computer_press_key",
        "computer_set_value",
        "computer_scroll",
        "computer_perform_action",
        "computer_end_turn",
    ]


# ── the screenshot switch ──


def test_with_the_switch_off_a_desktop_session_gets_no_image_and_no_file(
    fake, held, keystone
) -> None:
    keystone(**OFF)
    text = _get_state(DESK)
    assert _calls(fake, "snapshot")[-1]["want_image"] is False
    assert OBS_SUPPRESSED_DESKTOP_NOTE in text
    assert list(fake.shots.iterdir()) == []
    assert ".jpeg" not in text


def test_another_session_still_gets_its_screenshot(fake, held) -> None:
    text = _get_state(OTHER)
    assert _calls(fake, "snapshot")[-1]["want_image"] is True
    files = list(fake.shots.iterdir())
    assert len(files) == 1
    assert str(files[0]) in text
    assert OBS_SUPPRESSED_DESKTOP_NOTE not in text


@pytest.mark.parametrize(
    ("leaf", "on_a_mac", "passed", "note"),
    [
        ({}, False, (), ""),
        # macOS can ask at the first capture: only the person's own Run check may cause that.
        ({}, True, (), OBS_UNCHECKED_DESKTOP_NOTE),
        ({}, True, (False,), OBS_UNCHECKED_DESKTOP_NOTE),
        ({}, True, (True,), ""),
        # Run again with no window open: what macOS had to ask is asked.
        ({}, True, (True, False), ""),
        ({STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True}, True, (), ""),
        (OFF, True, (True,), OBS_SUPPRESSED_DESKTOP_NOTE),
    ],
)
def test_a_switch_nobody_touched_waits_for_the_run_check_on_a_mac(
    fake, held, keystone, home: Path, monkeypatch, leaf, on_a_mac, passed, note
) -> None:
    from kiro_crew.computer_use import check_record, desktop_session

    identity_here = (("host", "desktop"), ("macos", "26"))
    monkeypatch.setattr("kiro_crew.platform_compat.IS_MACOS", on_a_mac)
    monkeypatch.setattr(desktop_session, "macos_check_identity", lambda: identity_here)
    for outcome in passed:
        # An update asks nothing again, so a check of an older version counts.
        check_record.record(
            check_record.leaf_dir(home), identity_here, "0.1", passed=outcome, detail="", at=1.0
        )
    keystone(**leaf)
    text = _get_state(DESK)
    assert _calls(fake, "snapshot")[-1]["want_image"] is not bool(note)
    assert len(list(fake.shots.iterdir())) == (0 if note else 1)
    notes = {OBS_SUPPRESSED_DESKTOP_NOTE, OBS_UNCHECKED_DESKTOP_NOTE}
    assert {said for said in notes if said in text} == ({note} if note else set())
    # The request itself says so too, for an agent that asks for no picture.
    said = {
        "": panel_api.SCREEN_SCREENSHOTS_ON,
        OBS_UNCHECKED_DESKTOP_NOTE: panel_api.SCREEN_NOT_CHECKED,
        OBS_SUPPRESSED_DESKTOP_NOTE: panel_api.SCREEN_TEXT_ONLY,
    }
    assert panel_api.read_facts().screen == said[note]


def test_a_switch_turned_off_during_the_question_permits_no_picture(
    held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Untouched waits for the check and off is off, so no mix of the two reads as on."""
    from kiro_crew.computer_use import setup

    reads = iter([({}, None), (OFF, None)])
    monkeypatch.setattr("kiro_crew.platform_compat.IS_MACOS", True)
    monkeypatch.setattr(setup, "macos_check_passed", lambda: False)
    monkeypatch.setattr(enable_state, "load_state_for_report", lambda: next(reads))
    assert desktop_agent.screenshots_withheld(DESK, attested=True) is True


@pytest.mark.parametrize("value", [False, "true", 1, "yes", None, [True]])
def test_any_other_value_than_true_keeps_the_switch_off(fake, held, keystone, value: Any) -> None:
    keystone(**{STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: value})
    assert enable_state.desktop_agent_screenshots() is False
    _get_state(DESK)
    assert _calls(fake, "snapshot")[-1]["want_image"] is False
    assert list(fake.shots.iterdir()) == []


def test_the_leaf_reads_off_from_an_unreadable_keystone(home: Path) -> None:
    (home / "computer_use.json").write_text("{not json", encoding="utf-8")
    assert enable_state.desktop_agent_screenshots() is False


def test_the_channels_drop_only_the_screenshot_for_a_desktop_session(fake, held, keystone) -> None:
    keystone(**OFF)
    desk = gate.permitted_observation_channels(session_key=DESK)
    other = gate.permitted_observation_channels(session_key=OTHER)
    assert OBS_SCREENSHOT not in desk
    assert other - desk == {OBS_SCREENSHOT}
    assert gate.withheld_screenshot_note(session_key=DESK) == OBS_SUPPRESSED_DESKTOP_NOTE
    assert gate.withheld_screenshot_note(session_key=OTHER) == OBS_SUPPRESSED_NOTE


def test_the_ceiling_reads_whether_the_running_call_was_attested(fake, held, keystone) -> None:
    """While a desktop turn is live an unattested call is a desktop caller's."""
    keystone(**OFF)
    held.start_run(DESK)
    assert OBS_SCREENSHOT in gate.permitted_observation_channels(session_key=OTHER)
    with desktop_agent.calling(OTHER, attested=False):
        assert OBS_SCREENSHOT not in gate.permitted_observation_channels(session_key=OTHER)
        assert gate.withheld_screenshot_note(session_key=OTHER) == OBS_SUPPRESSED_DESKTOP_NOTE
    with desktop_agent.calling(OTHER, attested=True):
        assert OBS_SCREENSHOT in gate.permitted_observation_channels(session_key=OTHER)
    held.turn_ended(DESK)
    with desktop_agent.calling(OTHER, attested=False):
        assert OBS_SCREENSHOT in gate.permitted_observation_channels(session_key=OTHER)


def test_a_dispatch_that_names_no_attestation_has_no_root(fake, held) -> None:
    """A caller that cannot attest its key (the CLI, an app backend) passes nothing."""
    _get_state(DESK)
    held.start_run(DESK)
    text = tools.dispatch_tool("computer_click", CLICK_4, session_key=DESK)
    assert REFUSAL_NOT_RUNNING in text
    assert _calls(fake, "click") == []


def test_a_check_that_cannot_be_made_withholds_the_screenshot(monkeypatch) -> None:
    def broken(_session_key: str, *, attested: bool) -> bool:
        raise RuntimeError("keystone unreadable")

    monkeypatch.setattr(desktop_agent, "screenshots_withheld", broken)
    assert OBS_SCREENSHOT not in gate.permitted_observation_channels(session_key=OTHER)
    assert gate.withheld_screenshot_note(session_key=OTHER) == OBS_SUPPRESSED_DESKTOP_NOTE


def test_the_ceiling_drops_an_image_that_reached_a_desktop_reply(fake, held, keystone) -> None:
    keystone(**OFF)
    payload = {PAYLOAD_SCREENSHOT: "/tmp/shot.jpeg", "tree": "kept", "screenshot_bytes": 9}
    dropped = gate.apply_observation_ceiling(payload, session_key=DESK)
    assert not dropped.get(PAYLOAD_SCREENSHOT)
    assert not dropped.get("screenshot_bytes")
    assert dropped["tree"] == "kept"
    assert payload[PAYLOAD_SCREENSHOT] == "/tmp/shot.jpeg"
    kept = gate.apply_observation_ceiling(payload, session_key=OTHER)
    assert kept[PAYLOAD_SCREENSHOT] == "/tmp/shot.jpeg"


def test_a_launch_refresh_takes_no_image_for_a_desktop_session(fake, held, keystone) -> None:
    keystone(**OFF)
    held.start_run(DESK)
    out = tools.dispatch_tool(
        "computer_launch_app", {"app": "Fake Draw"}, session_key=DESK, attested=True
    )
    assert _calls(fake, "launch_app"), out
    snaps = _calls(fake, "snapshot")
    assert snaps and all(call["want_image"] is False for call in snaps), out
    assert list(fake.shots.iterdir()) == []


@pytest.mark.asyncio
async def test_the_invoke_leg_opens_no_frame_scope_for_a_desktop_session(
    home, mock_sel, held, keystone, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.computer_use import screencast

    keystone(**OFF)
    seen: dict[str, Any] = {}

    def _fake_dispatch(tool_name, args, *, session_key, agent="", app="", **_kw):
        seen[session_key] = screencast.active_scope()
        return "ok"

    monkeypatch.setattr("kiro_crew.computer_use.tools.dispatch_tool", _fake_dispatch)
    async with _client(attest_declared_key=True) as client:
        for key in (DESK, OTHER):
            await client.post(
                "/api/computer-use/invoke",
                json={"tool": "computer_get_state", "args": FILES, "session_key": key},
                headers={"X-Session-Key": key},
            )
    assert seen[DESK] is None
    assert seen[OTHER] is not None and seen[OTHER].session_key == OTHER


# ── the hold at the chokepoint ──


@pytest.mark.parametrize("move, refusal", [("stop", REFUSAL_STOPPED), ("pause", REFUSAL_PAUSED)])
def test_a_stopped_or_paused_run_refuses_the_desktop_sessions_clicks(
    fake, held, move: str, refusal: str
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    getattr(held, move)()
    text = tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=DESK, attested=True
    )
    assert refusal in text
    assert _calls(fake, "click") == []
    # Reads still answer, and another session is untouched.
    assert "Fake Files" in _get_state(DESK)
    _get_state(OTHER)
    tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=OTHER, attested=True
    )
    assert len(_calls(fake, "click")) == 1


def test_a_desktop_sessions_click_names_the_target(fake, held) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=DESK, attested=True
    )
    run = held.snapshot()
    assert (run.target_app, run.target_pid) == ("Fake Files", 4101)


def test_the_person_moving_the_mouse_refuses_only_a_pointer_moving_click(
    fake, held, idle: Idle
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_MOUSE_MOVED] = 0.2
    text = tools.dispatch_tool(
        "computer_click",
        {**FILES, "x": 300, "y": 200, "click_method": "global"},
        session_key=DESK,
        attested=True,
    )
    assert REFUSAL_PERSON_ACTIVE in text
    assert _calls(fake, "click") == []
    tools.dispatch_tool(
        "computer_click", {**FILES, "element_index": 4}, session_key=DESK, attested=True
    )
    assert len(_calls(fake, "click")) == 1
    _get_state(OTHER)
    tools.dispatch_tool(
        "computer_click",
        {**FILES, "x": 300, "y": 200, "click_method": "global"},
        session_key=OTHER,
        attested=True,
    )
    assert len(_calls(fake, "click")) == 2


def test_a_pointer_click_waits_for_a_second_of_quiet(fake, held, idle: Idle) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_MOUSE_MOVED] = 1.5
    tools.dispatch_tool(
        "computer_click",
        {**FILES, "x": 300, "y": 200, "click_method": "global"},
        session_key=DESK,
        attested=True,
    )
    assert len(_calls(fake, "click")) == 1


KEYS = ("computer_type_text", {**FILES, "element_index": 4, "text": "hi"}, "type_text")
PRESS = ("computer_click", {**FILES, "element_index": 4}, "click")


@pytest.mark.parametrize("event_type", [CG_EVENT_KEY_DOWN, CG_EVENT_LEFT_MOUSE_DOWN])
@pytest.mark.parametrize("tool, args, method", [KEYS, PRESS])
def test_a_verb_waits_while_the_person_works_in_its_window(
    fake, held, idle: Idle, clock: Clock, tool: str, args: Any, method: str, event_type: int
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[event_type] = 0.1
    began = clock.now
    out = tools.dispatch_tool(tool, args, session_key=DESK, attested=True)
    assert len(_calls(fake, method)) == 1, out
    assert clock.now - began >= HANDS_QUIET_SECS - 0.1
    assert held.snapshot().state == RUN_RUNNING
    # Another chat's call is none of the desktop agent's.
    idle.by_type[event_type] = 0.0
    began = clock.now
    _get_state(OTHER)
    tools.dispatch_tool(tool, args, session_key=OTHER, attested=True)
    assert clock.now == began


@pytest.mark.parametrize("call, waits", [(PRESS, False), (KEYS, True)])
def test_in_another_window_only_a_verb_that_takes_the_keys_waits(
    fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch, call: Any, waits: bool
) -> None:
    tool, args, method = call
    monkeypatch.setattr(fake, "keys_elsewhere", lambda _app: True)
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    began = clock.now
    tools.dispatch_tool(tool, args, session_key=DESK, attested=True)
    assert len(_calls(fake, method)) == 1
    assert (clock.now > began) is waits


def test_a_person_who_starts_after_the_wait_is_found_right_before_the_act(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.computer_use import served_call

    _get_state(DESK)
    held.start_run(DESK)

    def types_meanwhile(*_args: Any, **_kwargs: Any) -> Any:
        idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
        served_call.check()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "type_text", types_meanwhile)
    text = tools.dispatch_tool(KEYS[0], KEYS[1], session_key=DESK, attested=True)
    assert REFUSAL_PERSON_THERE in text
    assert held.snapshot().state == RUN_RUNNING


def test_a_scroll_while_the_driver_checks_the_window_refuses_the_point(
    fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.computer_use import served_call

    _get_state(DESK)
    held.start_run(DESK)
    clock.now = time.monotonic() + 10  # the snapshot's own clock

    def scrolled(*_args: Any, **_kwargs: Any) -> Any:
        idle.by_type[CG_EVENT_SCROLL_WHEEL] = 0.0
        served_call.check()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "click", scrolled)
    click = {**FILES, "x": 300, "y": 200, "click_method": "app_post"}
    out = tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    assert REFUSAL_POINT_OLD in out, out


@pytest.mark.parametrize(
    ("method", "lasts", "why"),
    [
        ("global", 0.1, REFUSAL_PERSON_ACTIVE),
        ("global", 2.0, REFUSAL_POINT_OLD),
        ("app_post", 0.1, REFUSAL_POINT_OLD),
        ("sky_click", 0.1, REFUSAL_POINT_OLD),
    ],
)
def test_a_scroll_during_the_last_look_at_the_screen_keeps_the_click_back(
    fake,
    held,
    idle: Idle,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    lasts: float,
    why: str,
) -> None:
    from kiro_crew.computer_use import served_call

    _get_state(DESK)
    held.start_run(DESK)

    def scrolled(*_args: Any, **_kwargs: Any) -> Any:
        clock.now = time.monotonic()  # the call's own clock
        served_call.check()
        # While it is asked whose pixel that is, which can take longer than the pointer rule
        # looks back.
        clock.now = time.monotonic() + 0.1 + lasts
        idle.by_type[CG_EVENT_SCROLL_WHEEL] = lasts
        served_call.check_over()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "click", scrolled)
    out = _click(click_method=method)
    assert why in out, out
    assert held.snapshot().sky_clicked == frozenset(), "kept back is not tried"


def test_a_key_during_the_last_read_of_the_field_keeps_the_write_back(
    fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.computer_use import served_call

    _get_state(DESK)
    held.start_run(DESK)

    def typed(*_args: Any, **_kwargs: Any) -> Any:
        clock.now = time.monotonic()  # the call's own clock
        served_call.check()
        served_call.check_over()
        clock.now = time.monotonic() + 1
        idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
        served_call.check_over()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "set_value", typed)
    write = {**FILES, "element_index": 4, "value": "hi"}
    out = tools.dispatch_tool("computer_set_value", write, session_key=DESK, attested=True)
    assert REFUSAL_PERSON_THERE in out, out


def test_a_stop_while_the_app_says_whether_it_is_in_front_keeps_the_click_back(
    fake, held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow answer is asked for before the last look at the run, not after it."""
    from kiro_crew.computer_use import served_call

    monkeypatch.setattr(fake, "frontmost", lambda _app: True)
    _get_state(DESK)
    held.start_run(DESK)

    def answers_late(_app: Any) -> bool:
        held.stop()
        return True

    def click(*_args: Any, **_kwargs: Any) -> Any:
        monkeypatch.setattr(fake, "frontmost", answers_late)
        served_call.check()
        raise AssertionError("it acted")

    monkeypatch.setattr(fake, "click", click)
    out = _click(click_method="global")
    assert REFUSAL_STOPPED in out, out


@pytest.mark.parametrize(
    ("args", "meanwhile"),
    [
        (PRESS[1], "it expired"),
        (PRESS[1], "another call read the window"),
        ({**FILES, "x": 300, "y": 200}, "another call read the window"),
        # The point is of no read at all, so that one says nothing of it.
        ({**FILES, "x": 300, "y": 200}, "the first read of the window"),
    ],
)
def test_a_call_whose_read_is_gone_after_the_wait_does_not_act(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch, args: dict, meanwhile: str
) -> None:
    if meanwhile != "the first read of the window":
        _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    index, passes = cu_service.get_shared_service().index, held._wait

    def long_wait(secs: float) -> None:
        passes(secs)
        if meanwhile == "it expired":
            monkeypatch.setattr(index, "_ttl", -1.0)
        else:  # to another depth, say, so its numbers are of other elements
            _get_state(DESK)

    held._wait = long_wait
    out = tools.dispatch_tool(PRESS[0], args, session_key=DESK, attested=True)
    assert _calls(fake, PRESS[2]) == []
    assert tools.REFUSAL_READ_AGAIN in out and "Fake Files" in out, out


def test_computer_use_turned_off_during_the_wait_ends_the_call(
    fake, held, idle: Idle, keystone
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    passes = held._wait

    def turned_off(secs: float) -> None:
        keystone(enabled=False)  # in the file itself, so no Stop comes with it
        passes(secs)

    held._wait = turned_off
    out = tools.dispatch_tool(PRESS[0], PRESS[1], session_key=DESK, attested=True)
    assert tools.REFUSAL_DISABLED in out, out
    assert _calls(fake, "click") == []


def test_a_point_from_before_the_persons_scroll_is_refused(
    fake, held, idle: Idle, clock: Clock
) -> None:
    click = {**FILES, "x": 300, "y": 200, "click_method": "app_post"}
    _get_state(DESK)
    held.start_run(DESK)
    clock.now = time.monotonic() + 10  # the snapshot's own clock
    idle.by_type[CG_EVENT_SCROLL_WHEEL] = 5.0
    out = tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    assert REFUSAL_POINT_OLD in out, out
    idle.by_type[CG_EVENT_SCROLL_WHEEL] = 60.0
    tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 1


def test_another_read_during_the_wait_does_not_make_the_point_new(
    fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    clock.now = time.monotonic() + 10  # the snapshot's own clock
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    index, passes = cu_service.get_shared_service().index, held._wait
    kept, read_again = index.held, []

    def reads(secs: float) -> None:
        passes(secs)
        read_again.append(clock.now)

    def newest(*args: Any, **kwargs: Any) -> Any:
        snap = kept(*args, **kwargs)
        return replace(snap, captured_at=read_again[-1]) if read_again and snap else snap

    held._wait = reads
    monkeypatch.setattr(index, "held", newest)
    click = {**FILES, "x": 300, "y": 200, "click_method": "app_post"}
    out = tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    assert read_again and REFUSAL_POINT_OLD in out, out
    assert _calls(fake, "click") == []


def test_an_app_the_owner_took_off_the_list_during_the_wait_is_refused(
    fake, held, idle: Idle, keystone
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    passes = held._wait

    def changes(secs: float) -> None:
        keystone(allowed_apps=["Fake Draw"])
        passes(secs)

    held._wait = changes
    tools.dispatch_tool(PRESS[0], PRESS[1], session_key=DESK, attested=True)
    assert _calls(fake, "click") == []


def test_a_mouse_that_moves_during_the_wait_keeps_the_pointer(
    fake, held, idle: Idle, clock: Clock
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    drag = {
        **FILES,
        "from_x": 300,
        "from_y": 200,
        "to_x": 320,
        "to_y": 220,
        "click_method": "global",
    }
    # It moves right after the first look at the pointer rule.
    asked: list[int] = []

    def moves(event_type: int) -> float:
        asked.append(event_type)
        return 0.0 if event_type == CG_EVENT_MOUSE_MOVED and asked.count(event_type) > 1 else 9.0

    held._idle_reader = moves
    out = tools.dispatch_tool("computer_drag", drag, session_key=DESK, attested=True)
    assert REFUSAL_PERSON_ACTIVE in out, out
    assert _calls(fake, "drag") == []


@pytest.mark.parametrize("ends", ["stop", "shutdown"])
def test_what_ends_a_wait_ends_the_call(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
    ended: list[bool] = []

    def end(_secs: float) -> None:
        held.stop() if ends == "stop" else ended.append(True)

    held._wait = end
    stopping = SimpleNamespace(is_set=lambda: bool(ended))
    monkeypatch.setattr("kiro_crew.shutdown_event", stopping)
    text = tools.dispatch_tool(KEYS[0], KEYS[1], session_key=DESK, attested=True)
    assert (REFUSAL_STOPPED if ends == "stop" else REFUSAL_NOT_RUNNING) in text
    assert _calls(fake, "type_text") == []


def test_a_desktop_launch_names_the_launched_app(fake, held) -> None:
    held.start_run(DESK)
    out = tools.dispatch_tool("computer_launch_app", DRAW, session_key=DESK, attested=True)
    assert _calls(fake, "launch_app"), out
    run = held.snapshot()
    assert (run.target_app, run.target_pid) == ("Fake Draw", 4104)


@pytest.mark.parametrize(
    "tool, args",
    [
        ("computer_launch_app", DRAW),
        ("computer_click", {**FILES, "element_index": 4}),
        ("computer_get_state", FILES),
    ],
)
def test_the_runs_calls_leave_what_is_drawn(
    fake, held, monkeypatch: pytest.MonkeyPatch, tool, args
) -> None:
    from kiro_crew.computer_use.desktop_agent import drawing

    _get_state(DESK)
    held.start_run(DESK)
    ends: list[str] = []
    monkeypatch.setattr(drawing, "_shared", SimpleNamespace(end=lambda *why: ends.append(why[0])))
    tools.dispatch_tool(tool, args, session_key=DESK, attested=True)
    assert ends == []


def test_another_sessions_launch_names_no_target(fake, held) -> None:
    held.start_run(DESK)
    tools.dispatch_tool("computer_launch_app", DRAW, session_key=OTHER, attested=True)
    assert _calls(fake, "launch_app")
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)


def test_a_launch_that_finds_the_app_running_names_no_target(fake, held) -> None:
    held.start_run(DESK)
    out = tools.dispatch_tool("computer_launch_app", FILES, session_key=DESK, attested=True)
    assert "already" in out.lower(), out
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)


def test_a_click_after_the_panels_own_input_goes_through(
    fake, held, idle: Idle, clock: Clock
) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    click = {**FILES, "element_index": 4}
    tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    clock.now += 2
    # Allow, clicked in the panel, and its mark.
    idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.02
    held.note_panel_input()
    tools.dispatch_tool("computer_click", click, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 2
    assert held.snapshot().state == RUN_RUNNING


def test_a_desktop_pointer_click_is_refused_while_another_sessions_is_in_flight(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _get_state(DESK)
    _get_state(OTHER)
    held.start_run(DESK)
    inside, release = threading.Event(), threading.Event()
    clicked = fake.click
    blocked: list[bool] = []

    def click_that_holds_the_first_call(*args: Any, **kwargs: Any) -> Any:
        if not blocked:
            blocked.append(True)
            inside.set()
            assert release.wait(timeout=10)
        return clicked(*args, **kwargs)

    monkeypatch.setattr(fake, "click", click_that_holds_the_first_call)
    global_click = {**FILES, "x": 300, "y": 200, "click_method": "global"}
    other_out: list[str] = []
    other = threading.Thread(
        target=lambda: other_out.append(
            tools.dispatch_tool("computer_click", global_click, session_key=OTHER, attested=True)
        )
    )
    other.start()
    try:
        assert inside.wait(timeout=10)
        idle.by_type[CG_EVENT_MOUSE_MOVED] = 0.1
        text = tools.dispatch_tool("computer_click", global_click, session_key=DESK, attested=True)
    finally:
        release.set()
        other.join(timeout=10)
    assert not other.is_alive()
    assert REFUSAL_POINTER_BUSY in text
    assert len(_calls(fake, "click")) == 1 and other_out


# ── a real click on an app behind another one ──

POINT = {"x": 300, "y": 200}
NOT_WITH_THE_MOUSE = "the real mouse was not used"


def _click(key: str = DESK, app: "dict[str, str]" = FILES, **args: Any) -> str:
    body = {**app, **POINT, **args}
    return tools.dispatch_tool("computer_click", body, session_key=key, attested=True)


@pytest.fixture
def behind(fake, held, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A running ask of the desktop chat, with every app behind another one."""
    monkeypatch.setattr(fake, "frontmost", lambda _app: False)
    _get_state(DESK)
    held.start_run(DESK)
    return fake


@pytest.mark.parametrize("front", [False, None])
@pytest.mark.parametrize("count", [1, 2])
def test_a_real_click_on_an_app_behind_waits_for_a_sky_click(
    behind, monkeypatch: pytest.MonkeyPatch, front: "bool | None", count: int
) -> None:
    monkeypatch.setattr(behind, "frontmost", lambda _app: front)
    text = _click(click_method="global", click_count=count)
    assert NOT_WITH_THE_MOUSE in text and "sky_click" in text
    assert text.startswith("Error: This app is not in front") is (front is False)
    assert ("Could not tell whether this app is in front" in text) is (front is None)
    assert _calls(behind, "click") == []
    _click(click_method="sky_click")
    assert NOT_WITH_THE_MOUSE not in _click(click_method="global", click_count=count)
    assert len(_calls(behind, "click")) == 2


def test_a_sky_click_the_driver_refuses_counts_as_tried(
    behind, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = DriverResult(ok=False, text="no such click on this system")
    with monkeypatch.context() as patch:
        patch.setattr(behind, "click", lambda *_args, **_kwargs: refused)
        assert refused.text in _click(click_method="sky_click")
    assert NOT_WITH_THE_MOUSE not in _click(click_method="global")


def test_a_sky_click_that_never_reached_the_driver_does_not_count(
    behind, monkeypatch: pytest.MonkeyPatch
) -> None:
    def moved(*_args: Any, **_kwargs: Any) -> None:
        raise ComputerUseError("the window moved")

    with monkeypatch.context() as patch:
        patch.setattr(cu_service.ComputerUseService, "check_point_frame", moved)
        assert "the window moved" in _click(click_method="sky_click")
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


def test_a_sky_click_that_the_person_kept_back_does_not_count(
    behind, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing was sent, which says nothing about whether the app takes one."""
    from kiro_crew.computer_use import served_call

    clock.now = time.monotonic() + 10  # the snapshot's own clock

    def scrolled(*_args: Any, **_kwargs: Any) -> DriverResult:
        idle.by_type[CG_EVENT_SCROLL_WHEEL] = 0.0
        return DriverResult(ok=False, text=str(served_call.current().refusal()))

    with monkeypatch.context() as patch:
        patch.setattr(behind, "click", scrolled)
        assert REFUSAL_POINT_OLD in _click(click_method="sky_click")
    idle.by_type.clear()
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


def test_a_triple_sky_click_does_not_count(behind, monkeypatch: pytest.MonkeyPatch) -> None:
    """The driver refuses it before anything is posted, so nothing was tried."""
    refused = DriverResult(ok=False, text="two clicks at most")
    with monkeypatch.context() as patch:
        patch.setattr(behind, "click", lambda *_args, **_kwargs: refused)
        assert refused.text in _click(click_method="sky_click", click_count=3)
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


def test_a_sky_click_counts_for_its_own_window_only(behind) -> None:
    login = {"app": "Fake Login"}
    tools.dispatch_tool("computer_get_state", login, session_key=DESK, attested=True)
    _click(click_method="sky_click")
    assert NOT_WITH_THE_MOUSE in _click(app=login, click_method="global")


@pytest.mark.parametrize("method", ["auto", "app_post"])
def test_another_background_click_does_not_open_the_real_one(behind, method: str) -> None:
    _click(click_method=method)
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


def test_a_resume_keeps_what_was_tried_and_the_next_ask_starts_empty(behind, held) -> None:
    _click(click_method="sky_click")
    held.pause()
    held.resume()
    assert NOT_WITH_THE_MOUSE not in _click(click_method="global")
    held.start_run(DESK)
    assert NOT_WITH_THE_MOUSE in _click(click_method="global")


@pytest.mark.parametrize("args", [{"mouse_button": "right"}, {"click_count": 3}])
def test_a_real_click_that_sky_click_has_no_form_of_is_not_asked(behind, args: Any) -> None:
    assert NOT_WITH_THE_MOUSE not in _click(click_method="global", **args)
    assert len(_calls(behind, "click")) == 1


def test_a_real_drag_and_another_chats_real_click_are_not_asked(behind) -> None:
    drag = {"from_x": 300, "from_y": 200, "to_x": 320, "to_y": 220, "click_method": "global"}
    tools.dispatch_tool("computer_drag", {**FILES, **drag}, session_key=DESK, attested=True)
    assert len(_calls(behind, "drag")) == 1
    _get_state(OTHER)
    _click(OTHER, click_method="global")
    assert len(_calls(behind, "click")) == 1


# ── no run going ──

CLICK_4 = {**FILES, "element_index": 4}
ACTS = (
    ("computer_click", CLICK_4),
    ("computer_click", {**FILES, "x": 300, "y": 200, "click_method": "global"}),
    ("computer_type_text", {**CLICK_4, "text": "hi"}),
    ("computer_launch_app", DRAW),
)


def _acted(fake: Any) -> int:
    return sum(len(_calls(fake, name)) for name in ("click", "type_text", "launch_app"))


def test_a_sub_agent_acting_after_its_parents_turn_ended_is_refused(fake, held, keystone) -> None:
    """A background ``spawn_run`` child is a desktop session through its parent, and its
    parent's turn end took the Stop away: it acts no more."""
    keystone(**OFF)
    _get_state(CHILD)
    held.start_run(DESK)
    tools.dispatch_tool("computer_click", CLICK_4, session_key=CHILD, attested=True)
    assert len(_calls(fake, "click")) == 1, "while the run is going the child acts under it"
    held.turn_ended(DESK)
    for tool, args in ACTS:
        text = tools.dispatch_tool(tool, args, session_key=CHILD, attested=True)
        assert REFUSAL_NOT_RUNNING in text, tool
    assert _acted(fake) == 1
    # Its reads still answer, and the screenshot is still withheld from it.
    seen = _get_state(CHILD)
    assert "Fake Files" in seen and OBS_SUPPRESSED_DESKTOP_NOTE in seen


@pytest.mark.parametrize("tool, args", ACTS)
def test_a_turn_on_the_desktop_chat_that_no_ask_started_acts_on_nothing(
    fake, held, tool: str, args: dict[str, Any]
) -> None:
    """The chat page, a channel or an injected event (a sub-agent's completion, a cron
    notification, an auto-nudge) ran the desktop chat's turn, or the gateway restarted
    under it: no ask set a run going, so nothing it does to an app is sent. A
    pointer-moving click meets this before the pointer rule."""
    _get_state(DESK)
    text = tools.dispatch_tool(tool, args, session_key=DESK, attested=True)
    assert REFUSAL_NOT_RUNNING in text
    assert _acted(fake) == 0
    assert "Fake Files" in _get_state(DESK)
    # Any other session is untouched.
    _get_state(OTHER)
    tools.dispatch_tool(tool, args, session_key=OTHER, attested=True)
    assert _acted(fake) == 1


def test_the_desktop_chats_next_turn_after_the_run_ended_acts_on_nothing(fake, held) -> None:
    _get_state(DESK)
    held.start_run(DESK)
    tools.dispatch_tool("computer_click", CLICK_4, session_key=DESK, attested=True)
    held.turn_ended(DESK)
    text = tools.dispatch_tool("computer_click", CLICK_4, session_key=DESK, attested=True)
    assert REFUSAL_NOT_RUNNING in text
    assert len(_calls(fake, "click")) == 1


# ── a later request's run is that request's alone ──


def _b_after_a(held: Hold) -> None:
    """Desktop chat A's request ran and its turn ended; then the person chose New
    request and started desktop chat B."""
    held.start_run(DESK)
    held.turn_ended(DESK)
    held.start_run(DESK_B)


@pytest.mark.parametrize("caller", [CHILD, DESK], ids=["a_child_of_a", "a_itself"])
def test_an_ended_requests_lineage_acts_on_nothing_while_the_next_runs(
    fake, held, caller: str
) -> None:
    """B's run gives A's work no permission back: A's own chat, and a background
    child A started before its turn ended, are refused as a request that ended."""
    _get_state(caller)
    _b_after_a(held)
    for tool, args in ACTS:
        text = tools.dispatch_tool(tool, args, session_key=caller, attested=True)
        assert REFUSAL_NOT_RUNNING in text, tool
    assert _acted(fake) == 0
    # Nothing A did named B's app.
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)
    # A Pause and a Resume of B hand A nothing either.
    held.pause()
    held.resume()
    assert held.snapshot().state == RUN_RUNNING
    text = tools.dispatch_tool("computer_click", CLICK_4, session_key=caller, attested=True)
    assert REFUSAL_NOT_RUNNING in text
    assert _acted(fake) == 0
    # Its reads still answer.
    assert "Fake Files" in _get_state(caller)


@pytest.mark.parametrize("caller", [CHILD_B, DESK_B], ids=["a_child_of_b", "b_itself"])
def test_the_running_requests_own_lineage_acts(fake, held, caller: str) -> None:
    _get_state(caller)
    _b_after_a(held)
    tools.dispatch_tool("computer_click", CLICK_4, session_key=caller, attested=True)
    assert len(_calls(fake, "click")) == 1
    run = held.snapshot()
    assert (run.target_app, run.target_pid) == ("Fake Files", 4101)


@pytest.mark.parametrize("caller", [LOST, "unresolved:4242"], ids=["lost_parent", "unresolved"])
def test_a_caller_whose_request_cannot_be_named_acts_on_nothing(fake, held, caller: str) -> None:
    """While B runs, a caller nothing can trace to B's chat (a parent the lookup cannot
    read, a key the shim could not resolve) is a desktop session, and it is refused."""
    _get_state(caller)
    held.start_run(DESK_B)
    for tool, args in ACTS:
        text = tools.dispatch_tool(tool, args, session_key=caller, attested=True)
        assert REFUSAL_NOT_RUNNING in text, tool
    assert _acted(fake) == 0


def test_the_screenshot_switch_still_covers_an_ended_requests_lineage(fake, held, keystone) -> None:
    keystone(**OFF)
    _b_after_a(held)
    for caller in (CHILD, DESK, LOST, CHILD_B):
        seen = _get_state(caller)
        assert OBS_SUPPRESSED_DESKTOP_NOTE in seen, caller
    assert all(call["want_image"] is False for call in _calls(fake, "snapshot"))
    assert list(fake.shots.iterdir()) == []


def test_a_launch_by_a_caller_the_hold_did_not_check_names_no_target(
    fake, held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a caller step 1c checked names the run's target: a launch the
    classification answered "not a desktop session" for at step 1c stays one, even when
    a second reading would now answer otherwise."""
    from kiro_crew.computer_use import desktop_agent

    held.start_run(DESK_B)
    asked: list[str] = []

    def first_no_then_yes(key: str, *, attested: bool) -> Any:
        asked.append(key)
        return desktop_agent.DesktopCaller(desktop=len(asked) > 1, root=None)

    monkeypatch.setattr(desktop_agent, "desktop_caller", first_no_then_yes)
    tools.dispatch_tool("computer_launch_app", DRAW, session_key=OTHER, attested=True)
    assert _calls(fake, "launch_app")
    assert (held.snapshot().target_app, held.snapshot().target_pid) == ("", 0)


# ── the keystone write ──


def test_the_keystone_patch_takes_only_a_json_bool() -> None:
    assert keystone_patch({STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True}) == {
        STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True
    }
    assert keystone_patch({STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: False}) == {
        STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: False
    }
    for bad in ("true", 1, None, [True]):
        with pytest.raises(KeystoneFieldRefused) as refused:
            keystone_patch({STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: bad})
        assert refused.value.code == "invalid_field_type"


@pytest.mark.asyncio
async def test_the_owner_turns_screenshots_off_in_the_keystone(home: Path, mock_sel) -> None:
    async with _client() as client:
        body = await (await client.get("/api/computer-use/config")).json()
        assert body["desktop_agent_screenshots"] is True
        resp = await client.put(
            "/api/computer-use/config", json={STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: False}
        )
        body = await resp.json()
    assert resp.status == 200
    assert body["desktop_agent_screenshots"] is False
    stored = json.loads((home / "computer_use.json").read_text(encoding="utf-8"))
    assert stored[STATE_KEY_DESKTOP_AGENT_SCREENSHOTS] is False


@pytest.mark.asyncio
async def test_an_app_token_cannot_turn_screenshots_on(home: Path, mock_sel) -> None:
    from aiohttp import web

    @web.middleware
    async def app_token(request: web.Request, handler: Any) -> web.StreamResponse:
        request["app"], request["user"] = "some-app", "app:some-app"
        return await handler(request)

    app = web.Application(middlewares=[app_token])
    app.router.add_put("/api/computer-use/config", cu_api.api_computer_use_config_save)
    async with TestClient(TestServer(app)) as client:
        resp = await client.put(
            "/api/computer-use/config", json={STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True}
        )
    assert resp.status == 403
    assert not (home / "computer_use.json").exists()


@pytest.mark.asyncio
async def test_turning_computer_use_off_stops_the_run(
    home: Path, mock_sel, held, keystone, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.dashboard.handlers.sessions as sessions_mod

    async def _no_reset(_request: Any) -> int:
        return 0

    monkeypatch.setattr(sessions_mod, "_reset_all_sessions", _no_reset)
    held.start_run(DESK)
    async with _client() as client:
        resp = await client.put("/api/computer-use/config", json={"enabled": False})
    assert resp.status == 200
    assert (held.snapshot().state, held.snapshot().reason) == ("stopped", "computer_use_off")


@pytest.mark.asyncio
async def test_the_enable_change_reads_the_keystone_off_the_event_loop(
    home: Path, mock_sel, held, keystone, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    import kiro_crew.dashboard.handlers.sessions as sessions_mod

    async def _no_reset(_request: Any) -> int:
        return 0

    on_loop: list[bool] = []
    real_is_enabled = enable_state.is_enabled

    def is_enabled_off_the_loop(*args: Any, **kwargs: Any) -> bool:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real_is_enabled(*args, **kwargs)

    monkeypatch.setattr(sessions_mod, "_reset_all_sessions", _no_reset)
    monkeypatch.setattr(enable_state, "is_enabled", is_enabled_off_the_loop)
    held.start_run(DESK)
    async with _client() as client:
        resp = await client.put("/api/computer-use/config", json={"enabled": False})
    assert resp.status == 200
    assert held.snapshot().state == "stopped"
    assert on_loop and not any(on_loop)


@pytest.mark.parametrize("key", [DESK, OTHER])
@pytest.mark.parametrize("again", [False, True])
def test_a_driver_about_to_act_learns_that_the_person_pressed_stop(
    fake, held, monkeypatch: pytest.MonkeyPatch, key: str, again: bool
) -> None:
    """A driver reads and waits between step 1c and its first key. A new ask in the same
    chat does not let the old call through."""
    _get_state(key)
    held.start_run(DESK)
    asked: list["str | None"] = []
    pressed = fake.press_key

    def press_key(app, rec, spec, *, budget=None):
        ask = tools.served_call.current().refusal
        asked.append(ask())
        held.stop()
        if again:
            held.start_run(DESK)
        asked.append(ask())
        return pressed(app, rec, spec, budget=budget)

    monkeypatch.setattr(fake, "press_key", press_key)
    args = {**FILES, "element_index": 4, "key": "return"}
    tools.dispatch_tool("computer_press_key", args, session_key=key, attested=True)
    refused = REFUSAL_NOT_RUNNING if again else REFUSAL_STOPPED
    assert asked == [None, refused if key == DESK else None]
