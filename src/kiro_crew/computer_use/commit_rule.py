"""Whether a Computer Use call presses what sends, deletes, pays, signs in or the like.

Read by the one rule for it (``desktop_agent/items.py``): by the control's own name and kind,
and for Return by the field and the window it is pressed in. The control is the one the
call's number has in the session's live reading of the window, never the call's words. An app
can have several windows, and the call can meet any of them: one where it commits is enough.
Pure: no reading, no wait.

A click that names no control known here (a point, a button with no name, a window that was
not read) is not told apart, and answers ``False``: who asks keeps the verdict it had.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import replace
from typing import Any

from kiro_crew.computer_use import index as snapshot_index
from kiro_crew.computer_use import structured
from kiro_crew.computer_use.atspi_actions import ACTION_SHOWMENU
from kiro_crew.computer_use.desktop_agent import items
from kiro_crew.computer_use.tools_args import (
    ARG_ACTION,
    ARG_APP,
    ARG_ELEMENT_INDEX,
    ARG_KEY,
    ARG_MOUSE_BUTTON,
    ARG_TEXT,
)
from kiro_crew.computer_use.types import (
    MOUSE_BUTTON_RIGHT,
    TOOL_CLICK,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_TYPE_TEXT,
    UNLISTED_ACTIONS,
    WINDOWS_ACTION_COLLAPSE,
    WINDOWS_ACTION_EXPAND,
    AppRef,
    ElementRec,
    Snapshot,
)

#: Stands for a window this session has no live reading of.
_NOT_READ = AppRef(name="", pid=0)
#: The actions that open a menu, scroll or unfold. Every other one can operate the control.
_NO_PRESS = frozenset(
    name.casefold()
    for name in (
        *UNLISTED_ACTIONS,
        ACTION_SHOWMENU,
        WINDOWS_ACTION_EXPAND,
        WINDOWS_ACTION_COLLAPSE,
    )
)


def _takes_press(rec: ElementRec) -> bool:
    return any(action.casefold() not in _NO_PRESS for action in rec.actions)


def _clicked(records: tuple[ElementRec, ...], at: int) -> "Iterator[ElementRec]":
    """What a click on *records*' element *at* can press: that one, and when it lists no press,
    the nearest around it that does, which the Mac driver presses then."""
    yield records[at]
    depth = records[at].depth
    if not _takes_press(records[at]):
        for rec in reversed(records[:at]):
            if rec.depth < depth:
                depth = rec.depth
                if _takes_press(rec):
                    yield rec
                    return


def _commits_in(snap: Snapshot, tool: str, args: Mapping[str, Any]) -> bool:
    window, number = structured.export(snap), args.get(ARG_ELEMENT_INDEX)
    clicks, key = tool in (TOOL_CLICK, TOOL_PERFORM_ACTION), str(args.get(ARG_KEY) or "")
    shown = items.of_window(window)

    def item_of(rec: ElementRec) -> "items.Item | None":
        rows = tuple(row for row in window.rows if row.index == rec.index)
        return next(iter(items.of_window(replace(window, rows=rows))), None)

    def commits_pressed(item: "items.Item | None") -> bool:
        others = [one for one in shown if item and one.key != item.key]
        return item is not None and items.waits_for_a_click(item, others, window.title)

    meant = (
        n
        for n, rec in enumerate(snap.elements)
        if (rec.focused and not clicks if number is None else rec.index == number)
    )
    at = next(meant, None)
    if clicks:
        pressed = () if at is None else _clicked(snap.elements, at)
        return any(commits_pressed(item_of(rec)) for rec in pressed)
    item = None if at is None else item_of(snap.elements[at])
    if tool == TOOL_PRESS_KEY and items.presses_focus(key) and item and not item.types:
        return commits_pressed(item)
    chat = items.is_chat(window.bundle_id)
    if tool == TOOL_TYPE_TEXT:
        return items.return_waits(item, shown, chat=chat)
    return items.key_waits(key, item, shown, chat=chat, elsewhere=item is None)


def commits(session_key: str, tool: str, args: Mapping[str, Any]) -> bool:
    """Whether *tool* with *args*, as validated, commits something for the person."""
    if tool == TOOL_CLICK:
        presses = args.get(ARG_MOUSE_BUTTON) != MOUSE_BUTTON_RIGHT
    elif tool == TOOL_PERFORM_ACTION:
        presses = str(args.get(ARG_ACTION) or "").casefold() not in _NO_PRESS
    else:
        presses = tool == TOOL_PRESS_KEY or (
            tool == TOOL_TYPE_TEXT and "\n" in str(args.get(ARG_TEXT) or "")
        )
    if not presses:
        return False
    cache = snapshot_index.get_shared_index()
    # A name only the platform's driver can read, as "Mail#7" is, can mean any of them.
    read = (
        cache.live_windows(str(args.get(ARG_APP) or ""), session_key=session_key)
        or cache.live_windows("", session_key=session_key)
        or (Snapshot(app=_NOT_READ),)
    )
    return any(_commits_in(snap, tool, args) for snap in read)


__all__ = ["commits"]
