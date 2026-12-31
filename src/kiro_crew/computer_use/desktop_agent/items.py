"""What of an app's window is a person's own press: the one that sends, deletes, pays or the like.

A window's rows as named things (:func:`of_window`), and the rule over them:
:func:`waits_for_a_click` for a press, :func:`return_waits` and :func:`key_waits` for a key. It
goes by what the app calls the thing and what kind of thing it is. Pure functions.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Sequence

from kiro_crew.computer_use import keymap
from kiro_crew.computer_use.desktop_agent import never
from kiro_crew.computer_use.structured import FIELD_ROLES, Row, Window
from kiro_crew.computer_use.types import KeyParseError

_SAYS = {
    "statictext": "text",
    "label": "text",
    "statusbar": "text",
    "icon": "item",
    "menu": "menu button",
    "paragraph": "text",
    "textfield": "field",
    "textbox": "field",
    "searchbox": "field",
    "combobox": "field",
    "textarea": "text area",
    "popupbutton": "menu button",
    "menubutton": "menu button",
    "checkbox": "switch",
    "togglebutton": "switch",
    "radiobutton": "choice",
    "radio": "choice",
    "menuitem": "menu item",
    "hyperlink": "link",
    "tabitem": "tab",
    "listitem": "item",
    "treeitem": "item",
    "option": "item",
    "row": "item",
    "cell": "item",
}
#: What only holds others, or has nothing to tell without a name.
_HOLDERS = frozenset(
    "window webarea group scrollarea splitgroup toolbar menubar list table outline tree treetable "
    "tablist scrollbar splitter column rowgroup navigation main form region banner "
    "contentinfo complementary article section panel filler valueindicator growarea directorypane "
    "menu dialog layeredpane viewport".split()
)
#: A press on one of these opens, picks or ticks what its name says: that name is content, not an
#: act. What a tick agrees to is sent by a button.
_OPENS = frozenset({"item", "tab", "choice", "switch", "text", "heading", "image", "img"})
#: A link of more words than this is a title of a page and not an act.
_LINK_ACT_WORDS = 3
#: Fields where Return looks something up and sends nothing.
_LOOKS_UP = (
    *("search", "find", "filter", "go to"),
    *(
        "搜索",
        "查找",
        "筛选",
        "検索",
        "검색",
        "buscar",
        "búsqueda",
    ),
    *("rechercher", "recherche", "suche", "suchen", "suchleiste", "cerca", "ricerca", "pesquisar"),
    *("pesquisa", "поиск", "ara", "arama", "खोज", "খুঁজুন", "অনুসন্ধান"),
)
#: Fields where Return mostly sends.
_MESSAGES = (
    *("message", "imessage", "reply", "comment", "chat", "消息", "信息", "评论", "回复", "聊天"),
    *(
        "メッセージ",
        "コメント",
        "메시지",
        "댓글",
        "mensaje",
        "comentario",
        "commentaire",
        "nachricht",
    ),
    *("kommentar", "messaggio", "commento", "mensagem", "comentário", "сообщение", "комментарий"),
    *("mesaj", "yorum", "संदेश", "বার্তা"),
)
#: Apps that are chats, by bundle id: their field can have no name.
CHATS: "frozenset[str]" = frozenset(
    "com.apple.mobilesms com.tinyspeck.slackmacgap net.whatsapp.whatsapp ru.keepcoder.telegram "
    "org.telegram.desktop com.tencent.xinwechat com.tencent.qq com.hnc.discord com.microsoft.teams "
    "com.microsoft.teams2 jp.naver.line.mac com.electron.lark com.bytedance.macos.feishu "
    "com.alibaba.dingtalkmac org.whispersystems.signal-desktop com.facebook.archon "
    "com.google.chat us.zoom.xos".split()
)
#: The same as programs of Windows and Linux.
_CHAT_PROGRAMS: "frozenset[str]" = frozenset(
    "slack telegram telegram-desktop whatsapp discord teams ms-teams msteams signal signal-desktop "
    "wechat weixin qq line lark feishu dingtalk zoom element element-desktop".split()
)
#: Keys that delete, send, close for good or end a session, whatever has the focus. In the
#: words of ``keymap.parse_spec``, where the Mac's command key is ``ctrl`` too.
_COMMITTING_KEYS = frozenset(
    {
        ("backspace", "ctrl"),
        ("return", "ctrl"),
        ("d", "ctrl", "shift"),
        ("q", "ctrl"),
        ("q", "ctrl", "shift"),
        ("f4", "alt"),
    }
)
#: One name for the keys that do the same here, of those ``keymap`` tells apart.
_KEY_NAMES = {
    "keypadenter": "return",
    "delete": "backspace",
    "forwarddelete": "backspace",
    "spacebar": "space",
    "win": "ctrl",
}


@dataclass(frozen=True)
class Item:
    """One thing of a window."""

    #: How a call addresses it: an element's index.
    key: str
    kind: str
    #: What it is called, free of credentials.
    label: str = ""
    #: It takes text, or a press.
    types: bool = False
    presses: bool = False
    focused: bool = False
    #: Its whole name as the app gave it, for the checks here. Never told.
    name: str = ""


def of_window(window: Window) -> "list[Item]":
    """*window*'s rows, in the order the app gives them, which is the order they are read in."""
    out = []
    for row in window.rows:
        kind = _SAYS.get(row.role, row.role)
        types = row.role in FIELD_ROLES
        if row.role == "combobox" and "editable" not in row.words:
            kind, types = "menu button", False
        presses = bool(row.actions) and not types
        if row.secure:
            out.append(Item(str(row.index), "password field"))
        elif types or (presses or row.role not in _HOLDERS) and (row.label or row.held):
            out.append(
                Item(
                    str(row.index),
                    kind,
                    row.label,
                    types and row.enabled,
                    presses and row.enabled,
                    row.focused,
                    _name(row),
                )
            )
    return out


def _name(row: Row) -> str:
    """What the app calls *row*. A field that it says is a search field is called one."""
    name = row.name or row.label
    return f"{name} search" if row.subrole == "AXSearchField" else name


def _bare(text: str) -> str:
    """The letters and digits of *text*, folded, with nothing between them; its signs when it has
    neither, as "+" has."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in folded if c.isalnum()) or "".join(folded.split())


def _words(text: str) -> "list[str]":
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c if c.isalnum() else " " for c in folded).split()


# ── what the person does themselves ──


def is_chat(bundle_id: str) -> bool:
    """Whether the app is a chat, by its bundle id or its program's name."""
    known = bundle_id.casefold()
    return known in CHATS or known.removesuffix(".exe") in _CHAT_PROGRAMS


def _is_act(item: Item) -> bool:
    if item.types or item.kind in _OPENS:  # a click in a field only puts the cursor there
        return False
    if item.kind == "link" and len(item.name.split()) > _LINK_ACT_WORDS:
        return False
    return never.commits(item.name or item.label)


def waits_for_a_click(item: Item, items: "Sequence[Item]", title: str = "") -> bool:
    """Whether a press of *item* sends, deletes, pays, signs in, grants or the like, by its name
    and kind; or only says yes, in a window that tells of such an act."""
    if _is_act(item):
        return True
    answers = item.kind not in _OPENS and never.only_answers(item.name or item.label)
    return answers and (
        never.commits(title) or any(never.commits(one.name) for one in items if one is not item)
    )


def sends(items: "Sequence[Item]") -> bool:
    """Whether the window has a control that commits something, as a chat has its Send."""
    return any(one.presses and _is_act(one) for one in items)


def looks_up(field: "Item | None") -> bool:
    """Whether *field* is a search field, as a browser's address bar says it is too. An "address"
    is none: a form asks for one, and Return sends the form."""
    if field is None:
        return False
    return _named_in(field, _LOOKS_UP)


def return_waits(field: "Item | None", items: "Sequence[Item]", *, chat: bool = False) -> bool:
    """Whether Return, or a line break in a text, can send what is in *field*: in a chat app, in a
    field for a message, and beside a control that sends, as in a form. Never in a search field."""
    if looks_up(field):
        return False
    if chat or sends(items):
        return True
    return field is not None and _named_in(field, _MESSAGES)


def _named_in(field: Item, terms: "Sequence[str]") -> bool:
    name = field.name or field.label
    bare, words = _bare(name), set(_words(name))
    return any(
        _bare(term) in bare if not term.isascii() or " " in term else term in words
        for term in terms
    )


def _parts_of(key: str) -> "tuple[str, tuple[str, ...]]":
    """The key itself, and what is held with it, as the drivers read *key*. ``("", ())`` for one
    they refuse."""
    try:
        spec = keymap.parse_spec(key.strip() or "space")
    except KeyParseError:
        return "", ()
    held = {_KEY_NAMES.get(name, name) for name in spec.modifiers}
    return _KEY_NAMES.get(spec.key, spec.key), tuple(sorted(held))


def presses_focus(key: str) -> bool:
    """Whether *key* presses the button that has the focus. With a key held it is a shortcut."""
    last, held = _parts_of(key)
    return last in ("return", "space") and held in ((), ("shift",))


def key_waits(
    key: str,
    focus: "Item | None",
    items: "Sequence[Item]",
    *,
    chat: bool = False,
    elsewhere: bool = False,
) -> bool:
    """Whether the press of *key* is one the person makes themselves. With *elsewhere* the focus is
    on something that is not known."""
    last, held = _parts_of(key)
    if (last, *held) in _COMMITTING_KEYS or (elsewhere and last in ("return", "space")):
        return True
    if last == "return":  # with a key held that is no shortcut above, it breaks the line
        return not held and return_waits(focus, items, chat=chat)
    # In a field it takes back a letter, in a list it deletes the item.
    return last == "backspace" and (focus is None or not focus.types)


__all__ = [
    "Item",
    "is_chat",
    "key_waits",
    "looks_up",
    "of_window",
    "presses_focus",
    "return_waits",
    "sends",
    "waits_for_a_click",
]
