"""How ``dashboard_snapshot`` asks for a framed picture, and how it says it was framed.

Split from :mod:`kiro_crew.mcp_panel_snapshot` so that the panel server's start-up and
first calls never load it: only a ``dashboard_snapshot`` call imports it. The gateway
checks every argument again (``agent_panel_snapshot._view_from_query``); this module only
carries the tool's validated arguments to the route and words the answer's ``view``.
"""

from __future__ import annotations

from typing import Any, Final
from urllib.parse import urlencode

#: The tool arguments the route takes, as its query, in the order they are sent.
VIEW_ARGUMENTS: Final[tuple[str, ...]] = ("scheme", "width", "full_page")


def framing(view: Any) -> str:
    """How the gateway says it framed the picture, in words, or the default's words."""
    view = view if isinstance(view, dict) else {}
    scheme = view.get("scheme") if view.get("scheme") in ("light", "dark") else "light"
    width = view.get("width") if isinstance(view.get("width"), int) else 1280
    extent = "the whole page" if view.get("full_page") is True else "the top of the page"
    return f"in the Dashboard's default {scheme} look, {extent} at {width} CSS pixels wide"


def query(args: dict[str, Any] | None) -> str:
    """The route's query for the tool's own framing arguments, or ``""`` for none."""
    picked = {}
    for name in VIEW_ARGUMENTS:
        value = (args or {}).get(name)
        if value is None:
            continue
        picked[name] = ("true" if value else "false") if isinstance(value, bool) else str(value)
    return "?" + urlencode(picked) if picked else ""
