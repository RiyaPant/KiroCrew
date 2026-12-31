"""Which Computer Use calls commit something, and that Approve for me leaves those to a card.

The rule (``desktop_agent/items.py``) is read on the session's last reading of the window
(``computer_use/commit_rule.py``).
"""

from __future__ import annotations

import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.computer_use import commit_rule
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use.types import AppRef, ElementRec, Snapshot

CHAT = "com.apple.MobileSMS"
PRESS = ("AXPress",)


@pytest.fixture(autouse=True)
def fresh_index():
    cu_index.reset_shared_index()
    yield
    cu_index.reset_shared_index()


def _button(index: int, title: str, **more) -> ElementRec:
    return ElementRec(index=index, role="AXButton", title=title, actions=PRESS, **more)


def _field(index: int, title: str, **more) -> ElementRec:
    return ElementRec(index=index, role="AXTextField", title=title, **more)


def _read(
    *records: ElementRec, session: str = "s", bundle: str = "", title: str = "", window: int = 1
) -> None:
    app = AppRef(name="Shop", pid=7, bundle_id=bundle, window_id=window, window_title=title)
    snap = Snapshot(app=app, elements=records, window_title=title, captured_at=time.monotonic())
    cu_index.get_shared_index().put(snap, session_key=session)


def _commits(tool: str = "computer_click", **args) -> bool:
    return commit_rule.commits("s", tool, {"app": "Shop", **args})


@pytest.mark.parametrize(
    "name",
    ["Send", "Pay now", "Delete row", "Force push", "Terminate", "Revoke", "发送", "Löschen"],
)
def test_a_click_that_commits(name):
    _read(_button(1, "Preview"), _button(4, name))
    assert _commits(element_index=4)
    assert _commits("computer_perform_action", element_index=4, action="AXPress")
    assert not _commits(element_index=1)
    assert not _commits("computer_scroll", element_index=4, direction="down")


@pytest.mark.parametrize("name", ["Next", "Next month", "Dana", "Zoom in", "Reply", "Reset zoom"])
def test_a_click_that_only_looks_or_moves_on(name):
    _read(_button(1, "Preview"), _button(4, name))
    assert not _commits(element_index=4)


def test_a_yes_counts_only_beside_what_it_agrees_to():
    _read(_button(4, "OK"))
    assert not _commits(element_index=4)
    _read(_button(4, "OK"), title="Delete 3 files?")
    assert _commits(element_index=4)


def test_every_window_the_name_can_mean_counts():
    _read(_button(4, "Send"))
    _read(_button(4, "Preview"), window=2)
    assert _commits(element_index=4)
    _read(_button(4, "Preview"))
    assert not _commits(element_index=4)
    # The app of that very name, and no other window that only speaks of it.
    downloads = AppRef(name="Files", pid=9, window_id=9, window_title="Shop downloads")
    snap = Snapshot(app=downloads, elements=(_button(4, "Send"),), captured_at=time.monotonic())
    cu_index.get_shared_index().put(snap, session_key="s")
    assert not _commits(element_index=4)
    # A name only the platform's driver can read, as the Mac's window number is.
    _read(_button(4, "Send"), window=3)
    assert commit_rule.commits("s", "computer_click", {"app": "Shop#3", "element_index": 4})
    assert not commit_rule.commits("other", "computer_click", {"app": "Shop", "element_index": 4})


def test_opening_the_menu_of_a_button_presses_nothing():
    _read(_button(4, "Delete"))
    assert not _commits(element_index=4, mouse_button="right")
    for action in ("AXShowMenu", "AXScrollToVisible", "expand", "showmenu"):
        assert not _commits("computer_perform_action", element_index=4, action=action)
    assert _commits(element_index=4, mouse_button="left")


@pytest.mark.parametrize("name", ["", "Send"])
def test_the_text_in_a_button_presses_the_button(name):
    menu = ("AXShowMenu", "AXScrollToVisible")
    text = ElementRec(index=5, role="AXStaticText", value=name, depth=2, actions=menu)
    _read(_button(4, "Send", depth=1), text)
    assert _commits(element_index=5)
    _read(_button(4, "Send", depth=1), replace(text, depth=1))
    assert not _commits(element_index=5)


def test_a_click_with_no_known_control_is_not_told_apart():
    assert not _commits(element_index=4)
    _read(_button(4, ""), _button(5, "Send"))
    assert not _commits(element_index=4)
    assert not _commits(x=10, y=20)
    assert not _commits(element_index=9)


@pytest.mark.parametrize(
    ("records", "bundle", "commits"),
    [
        ([_field(2, "", focused=True)], CHAT, True),
        ([ElementRec(index=2, role="Edit", focused=True)], "slack.exe", True),
        ([_field(2, "Message", focused=True)], "", True),
        ([_field(2, "To", focused=True), _button(3, "Send")], "", True),
        ([_field(2, "Search", focused=True), _button(3, "Send")], CHAT, False),
        ([_field(2, "Title", focused=True)], "", False),
        ([_field(2, "Query", focused=True, subrole="AXSearchField")], CHAT, False),
    ],
)
def test_return_in_a_field_that_sends(records, bundle, commits):
    _read(*records, bundle=bundle)
    for number in ({}, {"element_index": 2}):
        assert _commits("computer_press_key", key="Return", **number) is commits
        assert _commits("computer_type_text", text="see you\n", **number) is commits
        assert not _commits("computer_type_text", text="see you", **number)
        assert not _commits("computer_press_key", key="a", **number)


def test_a_key_on_a_button_presses_it_and_an_unknown_focus_counts():
    _read(_button(4, "Send", focused=True), _button(5, "Preview"))
    assert _commits("computer_press_key", key="space")
    assert not _commits("computer_press_key", key="space", element_index=5)
    # Windows lists no action for a button with only a legacy one.
    _read(ElementRec(index=4, role="Button", title="Send", focused=True))
    assert _commits("computer_press_key", key="space")
    _read(_button(4, "Preview"))
    assert _commits("computer_press_key", key="Return")
    assert not _commits("computer_press_key", key="Tab")


def test_what_a_windows_field_holds_is_not_its_name():
    text = ElementRec(index=2, role="Edit", value="search tomorrow", focused=True)
    _read(text, _button(3, "Send"))
    assert _commits("computer_press_key", key="Return")
    assert not _commits("computer_press_key", key="Backspace")


def test_a_shortcut_that_sends_does_so_from_any_button():
    _read(_button(4, "Bold"))
    assert _commits("computer_press_key", key="ctrl+enter", element_index=4)


def _turn(monkeypatch, name: str, grant: tuple[str, ...] = (), on: bool = True):
    """A click on *name* that the engine found safe, in a chat on Approve for me."""
    import asyncio

    from turn_harness import UNANSWERED, Do, SlotSpec, TurnScript, run_turn

    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        STOP_REASON_END_TURN,
        AcpEvent,
    )
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    monkeypatch.setattr("kiro_crew.dashboard.approve_for_me.owner_allows", lambda *_a: on)
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", lambda: True)
    monkeypatch.setattr("kiro_crew.platform.governance.confirm_tools_unknown_now", lambda: False)

    def _prepare(ctx) -> None:
        from kiro_crew.hooks import HookManager, HooksConfig

        config = HooksConfig(auto_approve_tools=list(grant))
        ctx.state.context_builder = SimpleNamespace(hooks=HookManager(config))
        ctx.provider.capabilities = capabilities_for(ACP_BACKEND_KAS)
        _read(_button(4, name), session=effective_session_key(ctx.slot))

    args = {"app": "Shop", "element_index": 4}
    call = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="req-1",
        title="@kirocrew-computer/computer_click",
        tool_name="computer_click",
        mcp_server_name="kirocrew-computer",
        raw_tool_params=args,
        raw_params_trusted=True,
        mcp_identity_trusted=True,
        shell_classified=True,
        kas_auto_approval="classifier",
    )
    done = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    script = TurnScript(events=[Do(_prepare), call, done], answers={"req-1": UNANSWERED})
    return asyncio.run(run_turn(script, slot=SlotSpec()))


@pytest.mark.parametrize(("name", "cards"), [("Send", 1), ("Dana", 0)])
def test_approve_for_me_leaves_a_committing_click_to_a_card(monkeypatch, name, cards):
    assert len(_turn(monkeypatch, name).approval_cards) == cards


@pytest.mark.parametrize(("on", "cards"), [(True, 1), (False, 0)])
def test_a_standing_grant_answers_it_only_outside_approve_for_me(monkeypatch, on, cards):
    grant = ("@kirocrew-computer/computer_click",)
    assert len(_turn(monkeypatch, "Send", grant, on).approval_cards) == cards
    assert not _turn(monkeypatch, "Dana", grant, on).approval_cards


def test_a_press_that_can_not_be_read_asks(monkeypatch):
    def _fails(*_a, **_k):
        raise RuntimeError

    monkeypatch.setattr(commit_rule, "commits", _fails)
    assert len(_turn(monkeypatch, "Dana").approval_cards) == 1
