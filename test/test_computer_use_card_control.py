"""The control an approval card names, and the click that must meet it.

A call numbers its control; its card names it from the reading of the window the call is
checked against (``computer_use/card_control.py``), and the call an Allow was for is
refused when its number has become another control's. Through the real snapshot cache,
dispatcher and dashboard turn, with the fake desktop.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401 -- fixtures by name
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _enable

from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.computer_use import card_control
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.types import SNAPSHOT_TTL_SECS, AppRef, ElementRec, Snapshot
from kiro_crew.testing.wait import finished

APP = AppRef(name="Messages", pid=7, bundle_id="com.apple.MobileSMS", window_id=1)
SEND = ElementRec(index=4, role="AXButton", title="Send")
CANCEL = ElementRec(index=4, role="AXButton", title="Cancel")
CLICK = "computer_click"
ARGS = {"app": "Messages", "element_index": 4}


@pytest.fixture(autouse=True)
def fresh_index():
    cu_index.reset_shared_index()
    yield
    cu_index.reset_shared_index()


def _read(*records: ElementRec, app: AppRef = APP, session: str = "s", age: float = 0.0) -> None:
    snap = Snapshot(app=app, elements=records, captured_at=time.monotonic() - age)
    cu_index.get_shared_index().put(snap, session_key=session)


def _name(session: str = "s", app: object = "Messages", number: object = 4) -> "str | None":
    control = card_control.name_for(session, app, number)
    return None if control is None else control.name


# ── The name ──


def test_the_name_is_the_controls_own_in_this_sessions_live_reading():
    assert _name() is None
    _read(SEND)
    for spelled in ("Messages", " messages ", "com.apple.MobileSMS", "Mess"):
        assert _name(app=spelled) == "Send"
    assert _name(session="other") is None
    assert _name(number=5) is None
    assert _name(app="Notes") is None and _name(app="") is None and _name(app=None) is None
    # A click at a point numbers none.
    assert _name(number=None) is None and _name(number=True) is None


def test_a_newer_reading_names_and_an_expired_one_does_not():
    _read(SEND)
    _read(CANCEL)
    assert _name() == "Cancel"
    _read(SEND, age=SNAPSHOT_TTL_SECS + 1)
    assert _name() is None


def test_of_several_windows_the_one_read_last_names_it():
    other = replace(APP, window_id=2)
    _read(SEND)
    _read(CANCEL, app=other)
    assert _name() == "Cancel"
    _read(SEND)
    assert _name() == "Send"
    # The whole name of an app comes before a part of another's.
    _read(CANCEL, app=AppRef(name="Messages Helper", pid=8, window_id=9))
    assert _name() == "Send"
    # A part that two apps share names neither.
    assert _name(app="Mess") is None


def test_a_window_is_found_by_its_title_as_the_drivers_find_it():
    _read(SEND, app=replace(APP, window_title="Trip to Lisbon"))
    assert _name(app="trip to lisbon") == "Send" and _name(app="Lisbon") == "Send"


@pytest.mark.parametrize(
    ("record", "name"),
    [
        (dict(role="AXTextField", title="Message", value="see you at six"), "Message"),
        # A field's content is not its name.
        (dict(role="AXTextField", value="see you at six"), None),
        (dict(role="AXTextArea", value="see you at six"), None),
        (dict(role="AXTextField", subrole="AXSecureTextField", value="pw", secure=True), None),
        (dict(role="AXStaticText", value="pw", secure=True), None),
        # A password field's title can be the account's name.
        (dict(role="AXTextField", title="me@example.com", value="pw", secure=True), None),
        # A button that says what it is only in its description.
        (dict(role="AXButton", value="Send", described=True), "Send"),
        (dict(role="AXStaticText", value="Send"), None),
        (dict(role="AXButton", value="1"), None),
        (dict(role="AXButton", title="  Send\n  now "), "Send now"),
        (dict(role="AXButton", title="x" * 80), "x" * 59 + "…"),
        (dict(role="AXButton", title=" \n "), None),
    ],
)
def test_what_names_a_control(record, name):
    _read(ElementRec(index=4, **record))
    assert _name() == name


# ── The click ──


def _shown() -> bool:
    return card_control.show("s", CLICK, ARGS, card_control.name_for("s", "Messages", 4))


def _allow() -> None:
    card_control.allow("s", CLICK, ARGS)


def _refused(rec: ElementRec = SEND, app: AppRef = APP) -> "str | None":
    return card_control.checked("s", CLICK, ARGS, app, rec)[1]


def test_an_allowed_call_meets_the_control_its_card_named_or_is_refused():
    _read(SEND)
    assert _shown()
    # Nobody said yes yet: a call that runs now had no card of its own.
    assert _refused(CANCEL) is None
    _allow()
    refused = _refused(CANCEL)
    assert refused is not None and '"Send"' in refused and '"Cancel"' in refused
    # The yes was for one run.
    assert _refused(CANCEL) is None


def test_the_same_control_in_another_window_is_another_control():
    _read(SEND)
    _read(SEND, app=replace(APP, window_id=2))
    for app, allowed in ((APP, False), (replace(APP, window_id=2), True)):
        _shown()
        _allow()
        assert (_refused(app=app) is None) is allowed


def test_a_control_named_by_its_description_is_held_to_it():
    send = ElementRec(index=4, role="AXButton", value="Send", described=True)
    _read(send)
    for now, allowed in ((send, True), (replace(send, value="Cancel"), False)):
        _shown()
        _allow()
        rec, refused = card_control.checked("s", CLICK, ARGS, APP, now)
        assert (refused is None) is allowed
        # The driver's own lookup compares it too, for this run alone.
        assert rec.held_to_value is allowed
    assert not card_control.checked("s", CLICK, ARGS, APP, send)[0].held_to_value


def test_a_yes_does_not_outlive_a_reading(monkeypatch):
    _read(SEND)
    _shown()
    _allow()
    late = time.monotonic() + SNAPSHOT_TTL_SECS + 1
    monkeypatch.setattr(card_control.time, "monotonic", lambda: late)
    assert _refused(CANCEL) is None


def test_a_card_that_ended_or_was_followed_by_one_with_no_name_holds_nothing():
    _read(SEND)
    for ends in (
        lambda: card_control.show("s", CLICK, ARGS, None),
        lambda: card_control.forget("s", CLICK, ARGS),
    ):
        _shown()
        ends()
        _allow()
        assert _refused(CANCEL) is None


def test_past_the_bound_a_further_card_names_nothing_and_an_open_one_keeps_its_promise():
    _read(SEND)
    assert _shown()
    control = card_control.name_for("s", "Messages", 4)
    more = [{**ARGS, "text": f"secret {n}"} for n in range(card_control.MAX_CARDS)]
    named = [card_control.show("s", "computer_type_text", args, control) for args in more]
    assert named.count(False) == 1 and named[-1] is False
    assert "secret" not in repr(card_control._cards)
    _allow()
    assert _refused(CANCEL) is not None


# ── Through a dashboard turn and the dispatcher ──


def _event(h, args: dict, **attrs):
    event = h._permission_event(title=f"@kirocrew-computer/{CLICK}")
    event.request_id = "req-1"
    event.tool_call_id = "tc-1"
    event.tool_name = CLICK
    event.mcp_server_name = "kirocrew-computer"
    event.raw_tool_params = args
    event.tool_input = json.dumps(args)
    event.raw_params_trusted = event.mcp_identity_trusted = event.shell_classified = True
    event.sub_session_id = ""
    event.native_child_call = False
    for name, value in attrs.items():
        setattr(event, name, value)
    return event


async def _card(tmp_path, args: dict, *, answer="approved", backend=ACP_BACKEND_KAS, **attrs):
    """The card of a click in a chat, answered; returns its fields and the chat's session."""
    import dashboard_approval_helpers as h

    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.state import parse_cls_meta

    builder = h._context_builder()
    builder.hooks._config = SimpleNamespace(confirm_tools=[], confirm_tools_unknown=False)
    state, client = h._make_state(tmp_path, context_builder=builder)
    client.capabilities = capabilities_for(backend)
    slot = h._make_slot()
    session = effective_session_key(slot)
    prime = attrs.pop("prime", None)
    if prime is not None:
        prime(session)
    h._set_stream(client, [_event(h, args, **attrs), h._complete_event()])
    answerer = asyncio.get_event_loop().create_task(h._answer_approval(slot, "req-1", answer))
    try:
        with h._patch_stats():
            await finished(_run_chat(state, slot, "hello"), "the chat turn completing")
    finally:
        await h._drain(answerer)
    row = next(m for m in slot.messages if m.get("role") == "permission")
    return parse_cls_meta(row["cls"]) or {}, session


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "args",
    [
        ARGS,
        {**ARGS, "element_index": "4"},
        {"tool_id": f"kirocrew-computer::{CLICK}", "arguments": ARGS},
    ],
)
async def test_the_card_names_the_control(tmp_path, args):
    meta, _session = await _card(tmp_path, args, prime=lambda s: _read(SEND, session=s))
    assert meta["computer_control"] == "Send"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attrs",
    [
        {"sub_session_id": "child-1"},
        {"native_child_call": True},
        {"mcp_identity_trusted": False},
        {"mcp_server_name": "other-tools"},
        {"backend": ACP_BACKEND_CLAUDE},
        {"tool_name": "computer_nothing"},
    ],
)
async def test_a_call_whose_reading_is_not_known_to_be_the_chats_gets_no_name(tmp_path, attrs):
    meta, _session = await _card(tmp_path, ARGS, prime=lambda s: _read(SEND, session=s), **attrs)
    assert "computer_control" not in meta


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["approved", "rejected_once"])
async def test_an_allowed_click_whose_number_became_another_control_is_refused(
    tmp_path, home, keystone, fake_backend, answer  # noqa: F811
):
    _enable(keystone)
    state = {}

    def prime(session: str) -> None:
        cu_tools.dispatch_tool("computer_get_state", {"app": "Files"}, session_key=session)
        cache = cu_index.get_shared_index()
        ((_s, window),) = cache.keys
        snap = cache.held(window, session_key=session)
        first = next(r for r in snap.elements if r.title and "AXPress" in r.actions)
        state.update(
            snap=snap, rec=first, args={"app": snap.app.name, "element_index": first.index}
        )

    prime("dashboard:probe")
    cu_index.reset_shared_index()
    meta, session = await _card(tmp_path, state["args"], prime=prime, answer=answer)
    assert meta["computer_control"] == state["rec"].title
    assert bool(card_control._cards) is (answer == "approved")
    # The window is read again before the click comes, and the number is another control's.
    changed = tuple(
        replace(r, title="Delete everything") if r is state["rec"] else r
        for r in state["snap"].elements
    )
    cu_index.get_shared_index().put(replace(state["snap"], elements=changed), session_key=session)
    fake_backend.calls.clear()
    answered = cu_tools.dispatch_tool(CLICK, state["args"], session_key=session)
    clicked = [name for name, _ in fake_backend.calls if name == "click"]
    assert not clicked
    if answer == "approved":
        assert "the person allowed this for" in answered and "Nothing was done." in answered
        # It carries a fresh reading, so the agent can ask for the right one.
        assert state["rec"].title in answered.split("Nothing was done.")[1]
    else:
        # No yes: only today's own check speaks.
        assert "the person allowed" not in answered
