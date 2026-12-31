"""Whether a Computer Use call of the chat is one the person presses themselves.

Under Approve for me the engine judges a call by its arguments, which name a control by its
number only. The control's own name is in the chat's last reading of that window, in this
process (``computer_use/commit_rule.py``). Only the chat's own call by its proven identity is
judged here, on a harness whose sub-agent calls say whose they are: a sub-agent reads its
windows under a session of its own.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.platform.governance import CU_MCP_SERVER

logger = logging.getLogger(__name__)


def _commits(event: Any, session_key: str) -> bool:
    """Whether *event*, the chat's own call, sends, deletes, pays or the like."""
    from kiro_crew.agent_sdk import mcp_call_arguments
    from kiro_crew.computer_use import commit_rule
    from kiro_crew.validation import (
        MCP_COMPUTER_SCHEMAS,
        coerce_mcp_tool_args,
        validate_tool_args,
    )

    schema = MCP_COMPUTER_SCHEMAS[event.tool_name]
    args = mcp_call_arguments(event, CU_MCP_SERVER, event.tool_name)
    # Text that stands for a number is read as one, as the server's own entry does.
    args = validate_tool_args(coerce_mcp_tool_args(dict(args), schema, scalar_strings=True), schema)
    return commit_rule.commits(session_key, event.tool_name, args)


async def asks_first(state: Any, event: Any, client: Any, session_key: str) -> bool:
    """Whether the chat is on Approve for me and *event* is a press for its person.

    No verdict of the engine and no grant answers such a call. One that cannot be read
    counts: what it presses is not known.
    """
    from kiro_crew.browser_host_trust import chats_own_call
    from kiro_crew.dashboard import approve_for_me
    from kiro_crew.platform.governance_profiles import pinned_profile_snapshot, profile_pin

    if not chats_own_call(event, client, CU_MCP_SERVER):
        return False
    try:
        with pinned_profile_snapshot(await asyncio.to_thread(profile_pin)):
            on = approve_for_me.reads_on(state, session_key)
        return on and await asyncio.to_thread(_commits, event, session_key)
    except Exception:
        logger.warning("could not read what a computer use call presses; it asks", exc_info=True)
        return True
