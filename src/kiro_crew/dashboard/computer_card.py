"""What the approval card of a Computer Use call says of the control the call acts on.

The name is the app's own, read from the chat's last reading of that window in this
process (``computer_use/card_control.py``), never from the call. Only the chat's own call
by its proven identity gets one, on a harness whose sub-agent calls say whose they are: a
sub-agent reads its windows under a session this card does not know, so its number is of
a reading that is not the chat's.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.platform.governance import CU_MCP_SERVER

logger = logging.getLogger(__name__)

#: The card field that carries the name. Text of another app: a client shows it quoted.
CONTROL_META_KEY = "computer_control"


def _call(event: Any, client: Any) -> "tuple[str, dict[str, Any]] | None":
    """``(tool, arguments)`` of the chat's own Computer Use call, as its server validates it."""
    from kiro_crew.browser_host_trust import call_arguments, chats_own_call

    if not chats_own_call(event, client, CU_MCP_SERVER):
        return None
    from kiro_crew.validation import (
        MCP_COMPUTER_SCHEMAS,
        ValidationError,
        coerce_mcp_tool_args,
        validate_tool_args,
    )

    schema = MCP_COMPUTER_SCHEMAS.get(event.tool_name)
    args = call_arguments(event.raw_tool_params, CU_MCP_SERVER, event.tool_name)
    if schema is None or args is None:
        return None
    # Text that stands for a number is read as one, as the server's own entry does.
    args = coerce_mcp_tool_args(dict(args), schema, scalar_strings=True)
    try:
        return event.tool_name, validate_tool_args(args, schema)
    except ValidationError:
        return None  # the call will be refused


def card_fields(event: Any, client: Any, session_key: str) -> dict[str, str]:
    """The field of a card that is shown now, and a note of the control it names. Memory only.

    The caller redacts it as every field of the card; :func:`end` ends the note.
    """
    from kiro_crew.computer_use import card_control

    try:
        call = _call(event, client)
        if call is None:
            return {}
        args = call[1]
        control = card_control.name_for(session_key, args.get("app"), args.get("element_index"))
        shown = card_control.show(session_key, *call, control)
        return {CONTROL_META_KEY: control.name} if control and shown else {}
    except Exception:
        logger.warning("could not read the control a card names", exc_info=True)
        return {}


def end(event: Any, client: Any, session_key: str, *, allowed: bool) -> None:
    """The card of this call ended. After a yes the call must meet the control it named.

    Never raises: a turn's end calls it. What a card named was kept by the same code.
    """
    try:
        from kiro_crew.computer_use import card_control

        call = _call(event, client)
        if call is not None:
            (card_control.allow if allowed else card_control.forget)(session_key, *call)
    except Exception:
        logger.warning("could not note how a card ended", exc_info=True)
