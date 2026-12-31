"""What of a window is a person's own press, by name and kind (``desktop_agent/items.py``)."""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.computer_use.desktop_agent import never
from kiro_crew.computer_use.desktop_agent.items import (
    Item,
    is_chat,
    key_waits,
    presses_focus,
    return_waits,
    waits_for_a_click,
)


def _item(label: str, kind: str = "button", **more: Any) -> Item:
    return Item(
        "1", kind, label, presses=kind != "field", types=kind == "field", name=label, **more
    )


@pytest.mark.parametrize(
    "label",
    "Send|Delete|Pay now|Buy now|Place order|Submit|Publish|Sign in|Allow|Install|Merge|Deploy|"
    "Move to Trash|Confirm|发送|删除|立即支付|提交|登录|確認|送信|삭제|Enviar|Supprimer|Löschen|"
    "Elimina|Excluir|Удалить|Sil|हटाएं|মুছুন|Comment|Block|Report…|Cancel subscription|Close account|"
    "Terminate instance|Make public|Rollback|Withdraw funds|评论|拉黑|确认支付|確定|İzin Ver".split(
        "|"
    ),
)
def test_what_commits_waits(label: str) -> None:
    assert waits_for_a_click(_item(label), [])


@pytest.mark.parametrize(
    "label",
    "New Note|Reply|Forward|Share|Bold|Next|Back|Play|Save|Close|Add to cart|Details|Archive|"
    "OK|Continue|Search|Settings|Undo|Copy|回复|下一首|播放|保存|閉じる|저장|Guardar|"
    "Reset zoom|重置缩放|Comments|Weekly report|Block quote|Release notes|Trade history|Cancel|评论区|我的预订".split(
        "|"
    ),
)
def test_what_can_be_taken_back_is_done(label: str) -> None:
    assert not waits_for_a_click(_item(label), [_item("Cancel")])


def test_a_name_that_is_content_is_opened() -> None:
    assert not waits_for_a_click(_item("Please confirm the payment", "item"), [])
    assert not waits_for_a_click(_item("How to delete cookies in a browser", "link"), [])
    assert waits_for_a_click(_item("Delete account", "link"), [])
    # A click in a field only puts the cursor there.
    assert not waits_for_a_click(_item("Order number", "field"), [])


def test_a_yes_is_judged_by_what_it_answers() -> None:
    ask = Item("2", "text", "Delete 3 files?", name="Delete 3 files?")
    assert waits_for_a_click(_item("OK"), [ask, _item("Cancel")])
    assert not waits_for_a_click(_item("OK"), [Item("2", "text", "Saved.", name="Saved.")])
    # The next page of a list agrees to nothing, also beside a row's Delete.
    assert not waits_for_a_click(_item("Next"), [_item("Delete")])
    assert never.control_refused("Next")


def test_return() -> None:
    send, field = _item("Send"), _item("", "field")
    assert return_waits(field, [send]) and not return_waits(field, [_item("=")])
    assert not return_waits(_item("Search mail", "field"), [send])
    assert return_waits(_item("Message", "field"), []) and return_waits(field, [], chat=True)
    for form in ("Email address", "地址", "Adresse", "Location"):
        assert return_waits(_item(form, "field"), [send]), "Return sends the form"
    for bar in ("Address and search bar", "地址和搜索栏", "Adress- und Suchleiste"):
        assert not return_waits(_item(bar, "field"), [send])


def test_a_chat_is_known_on_every_platform() -> None:
    for known in ("com.tinyspeck.slackmacgap", "slack.exe", "Telegram.exe", "telegram-desktop"):
        assert is_chat(known), known
    assert not is_chat("notepad.exe") and not is_chat("")


def test_keys() -> None:
    field, shown = _item("Name", "field"), [_item("New")]
    for key in ("cmd+q", "cmd+backspace", "cmd+return", "ctrl+enter", "command + delete"):
        assert key_waits(key, field, shown), key
    for key in ("escape", "down", "cmd+n", "cmd+t", "tab", "backspace", "cmd+z", "space"):
        assert not key_waits(key, field, shown), key
    assert key_waits("delete", None, shown), "in a list it deletes the entry"
    for key in ("space", "return"):
        assert key_waits(key, None, shown, elsewhere=True), "nobody knows what it presses"
        assert presses_focus(key) and not presses_focus("tab")
    # As the drivers read a key: its other names, a capital's Shift, and a shortcut is no press.
    assert presses_focus("spacebar") and presses_focus("KeypadEnter") and presses_focus(" ")
    assert not presses_focus("ctrl+enter") and not presses_focus("no such key")
    message = _item("Message", "field")
    assert key_waits("enter", message, []) and not key_waits("shift+enter", message, [])
    assert key_waits("cmd+D", field, shown) and key_waits("cmd+shift+d", field, shown)


def test_every_language_says_what_commits_and_a_draft_is_none() -> None:
    for words in never._ACTS.values():
        assert [word for word in words if never.commits(word)]
    assert never.names_hard_act("Reply") and not never.commits("Reply")
    assert not never.commits("Kapat") and never.names_hard_act("Kapat")
