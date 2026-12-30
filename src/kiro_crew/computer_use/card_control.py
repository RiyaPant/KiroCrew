"""The control an approval card names, and the check that the call meets that one.

A Computer Use call names its control by number only (``element_index``), so its card
could not say what an Allow presses. The number is of the last reading of the window this
session was shown, which the snapshot cache holds in this process (:mod:`index`), and the
call is checked against that same reading before it acts. So :func:`name_for` reads the
control's own name there: no new reading, no wait, and never the call's words.

A window can be read again while the card is open, and the number can be another
control's then. :func:`show` keeps which control the card named, :func:`allow` puts it in
force once the card was answered with a yes, and :func:`checked` refuses the one call the
yes was for when its number meets another control, or another window. A call that had no
card, or whose card named no control, is checked as before.

Pure: no ctypes, no I/O, no platform calls.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from kiro_crew.computer_use import index as snapshot_index
from kiro_crew.computer_use import render
from kiro_crew.computer_use.types import SNAPSHOT_TTL_SECS, AppRef, ElementRec, StaleIndex

#: The longest name a card shows of a control.
MAX_NAME = 60
#: The open cards that may name a control at once, over all sessions. Past it a further card
#: names none: what a card on the screen promises is never dropped.
MAX_CARDS = 512
#: A card nobody ended for this long is off every screen (``CARD_NOTE_TTL_SECS``).
_CARD_LIVES_SECS = 86400.0

_ALLOWED_ANOTHER = "the person allowed this for {named}, and element_index {index} is now {now}."


@dataclass(frozen=True)
class NamedControl:
    """A control as a card names it, in the one window it was read in."""

    name: str
    window: str
    identity: str


@dataclass(frozen=True)
class _Card:
    control: NamedControl
    shown_at: float
    #: When the person's yes came, or ``None`` while the card waits.
    allowed_at: "float | None" = None

    def over(self, now: float) -> bool:
        if self.allowed_at is not None:
            return now - self.allowed_at > SNAPSHOT_TTL_SECS
        return now - self.shown_at > _CARD_LIVES_SECS


_lock = threading.Lock()
_cards: dict[tuple[str, str], _Card] = {}


def _call_key(session_key: str, tool: str, args: Mapping[str, Any]) -> tuple[str, str]:
    """The one spelling of a call that its card and its dispatch share: *args* as validated.
    A digest, since they can hold what is typed."""
    spelled = json.dumps([tool, dict(args)], sort_keys=True, default=repr)
    return session_key, hashlib.sha256(spelled.encode("utf-8", "surrogatepass")).hexdigest()


def _by_value(rec: ElementRec) -> bool:
    """Whether what the app calls *rec* is its description, which its value holds then."""
    return rec.described and not rec.title.strip()


def _name_of(rec: ElementRec) -> str:
    """What the app calls *rec*, on one line and cut, or ``""``.

    A field's value is its content and names nothing. Of a password field nothing is said,
    as in every reading of one (``render``).
    """
    if rec.secure:
        return ""
    name = " ".join((rec.value if _by_value(rec) else rec.title).split())
    return name if len(name) <= MAX_NAME else name[: MAX_NAME - 1].rstrip() + "…"


def _identity_of(rec: ElementRec) -> str:
    """What the drift check knows *rec* by, and the description that names it."""
    value = render.known_by(rec)[1] if _by_value(rec) else ""
    return f"{render.fingerprint(rec)}|{value}"


def name_for(session_key: str, app: object, number: object) -> "NamedControl | None":
    """The control with the index *number* in *app*, or ``None`` when its name is not known.

    Not known: the call names a point, nothing live was read of the app, or no control or
    none with a name has the number. Of several windows, it is the one this session read
    last, whose numbers it was shown last. The call can still meet another: it is refused
    then (:func:`checked`).
    """
    if not isinstance(number, int) or isinstance(number, bool) or not isinstance(app, str):
        return None
    cache = snapshot_index.get_shared_index()
    windows = cache.live_windows(app, session_key=session_key)
    last = [w for w in windows if cache.last_read(w.app, session_key=session_key) == w.key]
    if len(last) != 1:
        return None
    try:
        rec = cache.resolve(last[0], number)
    except StaleIndex:
        return None
    name = _name_of(rec)
    return NamedControl(name, last[0].key, _identity_of(rec)) if name else None


def show(
    session_key: str, tool: str, args: Mapping[str, Any], control: "NamedControl | None"
) -> bool:
    """Whether the card of this call may name *control*. It ends what an earlier one named."""
    key, now = _call_key(session_key, tool, args), time.monotonic()
    with _lock:
        _cards.pop(key, None)
        for old in [old for old, card in _cards.items() if card.over(now)]:
            del _cards[old]
        if control is None or len(_cards) >= MAX_CARDS:
            return False
        _cards[key] = _Card(control, now)
        return True


def allow(session_key: str, tool: str, args: Mapping[str, Any]) -> None:
    """The card of this call was answered with a yes: its next run must meet that control."""
    key = _call_key(session_key, tool, args)
    with _lock:
        card = _cards.get(key)
        if card is not None:
            _cards[key] = replace(card, allowed_at=time.monotonic())


def forget(session_key: str, tool: str, args: Mapping[str, Any]) -> None:
    """The card of this call ended with no yes, or its call will not run."""
    with _lock:
        _cards.pop(_call_key(session_key, tool, args), None)


def checked(
    session_key: str, tool: str, args: Mapping[str, Any], target: AppRef, rec: ElementRec
) -> "tuple[ElementRec, str | None]":
    """*rec* as the call may act on it, and why it may not: its card named another control.

    Asked once per run, which uses up the yes. A yes older than a reading lives is nobody's
    any more: the call it was for never came. A control the card named by its description
    is held to it in the driver's own lookup too, whose drift check reads the title alone.
    """
    key = _call_key(session_key, tool, args)
    with _lock:
        card = _cards.get(key)
        if card is None or card.allowed_at is None:
            return rec, None
        del _cards[key]
    if card.over(time.monotonic()):
        return rec, None
    if (card.control.window, card.control.identity) == (target.window_key, _identity_of(rec)):
        return replace(rec, held_to_value=_by_value(rec)), None
    named = f'"{card.control.name}"'
    return rec, _ALLOWED_ANOTHER.format(
        named=named, index=rec.index, now=render.describe_record(rec)
    )
