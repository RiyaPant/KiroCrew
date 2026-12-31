"""A sign-in on one port must not log out a live Crew on another port.

Every gateway on 127.0.0.1 shares one browser cookie jar. A hub page with
embedded panes holds its live siblings' ``mc_token_<port>`` /
``mc_refresh_<port>`` cookies there, and other localhost apps add their own.
Only Kiro Crew's cookies count toward the prune threshold; expired ones go
first, then whole ports longest-unissued first, and a port issued within the
session lifetime stays unless the Crew cookies near the header limit.
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_request,
    _ok_handler,
    clear_nonces,
)

from kiro_crew.dashboard import refresh_tokens as rt
from kiro_crew.dashboard.handlers import auth_refresh as h
from kiro_crew.dashboard.token_auth import generate_token, token_auth_middleware

PORT = 7777
LIVE = (5476, 17779)
# Oldest first: the order they must be dropped in.
DEAD = (6821, 6822, 6823)
HOUR = 3600.0


@pytest.fixture(autouse=True)
def _isolated_refresh_state(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(
        rt, "_state_singleton", rt.RefreshStateManager(tmp_path / "chains.json")
    )


def _foreign_token(iat: float, size: int = 600, session_exp: float | None = None) -> str:
    """A token another gateway signed: readable payload, signature this one cannot check."""
    claims: dict[str, object] = {"sub": "alice", "iat": iat, "pad": "p" * size}
    if session_exp is not None:
        claims["session_exp"] = session_exp
    payload = json.dumps(claims).encode()
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode() + ".c2lnbmVkLWVsc2V3aGVyZQ"


def _pair(port: int, iat: float, size: int = 600) -> dict[str, str]:
    token = _foreign_token(iat, size)
    return {f"mc_token_{port}": token, f"mc_refresh_{port}": token}


def _jar() -> dict[str, str]:
    """Two live siblings issued a minute ago, three ports dead for days: over 6 KiB."""
    now = time.time()
    jar: dict[str, str] = {}
    for port in LIVE:
        jar |= _pair(port, now - 60)
    for age, port in enumerate(DEAD):
        jar |= _pair(port, now - (100 - age) * HOUR)
    assert rt.cookie_jar_needs_pruning(jar)
    return jar


async def _sign_in(cookies: dict[str, str]) -> web.StreamResponse:
    req = _make_request(
        query={"token": generate_token("alice")},
        cookies=cookies,
        headers={"Host": f"localhost:{PORT}"},
    )
    app_get = req.app.get
    req.app.get = lambda key, *default: "" if key == "dashboard_url" else app_get(key, *default)
    resp = await token_auth_middleware()(req, _ok_handler)
    assert resp.status == 200
    return resp


def _refresh_trim(cookies: dict[str, str]) -> web.Response:
    app = web.Application()
    app["port"] = PORT
    transport = MagicMock()
    transport.get_extra_info = lambda key, default=None: default
    request = make_mocked_request(
        "POST",
        "/api/auth/refresh",
        headers={
            "Host": f"localhost:{PORT}",
            "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
        },
        app=app,
        transport=transport,
    )
    resp = web.json_response({})
    h._expire_foreign_port_cookies(resp, request)
    return resp


def _expired(resp: web.StreamResponse) -> set[str]:
    return {name for name, morsel in resp.cookies.items() if morsel["max-age"] == "0"}


def _ports(names: set[str]) -> set[int]:
    return {int(name.rsplit("_", 1)[1]) for name in names}


def _left(jar: dict[str, str], expired: set[str]) -> dict[str, str]:
    return {name: value for name, value in jar.items() if name not in expired}


@pytest.mark.asyncio
async def test_signing_in_on_one_port_keeps_live_siblings_and_drops_dead_ports() -> None:
    jar = _jar()
    expired = _expired(await _sign_in(jar)) - {"mc_token"}
    assert _ports(expired) == {DEAD[0], DEAD[1]}
    assert not rt.cookie_jar_needs_pruning(_left(jar, expired))


def test_a_refresh_keeps_live_siblings_and_drops_dead_ports_oldest_first() -> None:
    jar = _jar()
    expired = _expired(_refresh_trim(jar))
    assert expired == {f"mc_{kind}_{port}" for kind in ("token", "refresh") for port in DEAD[:2]}
    assert not rt.cookie_jar_needs_pruning(_left(jar, expired))


def test_two_live_ports_beside_another_apps_cookies_keep_both_pairs() -> None:
    now = time.time()
    jar = _pair(LIVE[0], now - 120) | _pair(LIVE[1], now - 60) | {"other_app": "o" * 6000}
    assert rt.prunable_foreign_port_cookies(jar, PORT) == []


def test_another_apps_cookies_never_cause_a_deletion() -> None:
    jar = _pair(DEAD[0], time.time() - 100 * HOUR) | {"other_app": "o" * 30000}
    assert not rt.cookie_jar_needs_pruning(jar)
    assert rt.prunable_foreign_port_cookies(jar, PORT) == []


def test_a_jar_of_recent_ports_alone_is_left_alone() -> None:
    now = time.time()
    jar = _pair(LIVE[0], now - 120, 2000) | _pair(LIVE[1], now - 60, 2000)
    assert rt.cookie_jar_needs_pruning(jar)
    assert rt.prunable_foreign_port_cookies(jar, PORT) == []


def test_twenty_old_ports_are_pruned_and_a_recent_one_stays() -> None:
    now = time.time()
    old = range(6000, 6020)
    jar = _pair(LIVE[0], now - 60)
    for age, port in enumerate(old):
        jar |= _pair(port, now - (100 - age) * HOUR)
    expired = {name for name, _path in rt.prunable_foreign_port_cookies(jar, PORT)}
    assert LIVE[0] not in _ports(expired)
    assert _ports(expired) == set(old[: len(_ports(expired))])
    assert not rt.cookie_jar_needs_pruning(_left(jar, expired))
    last = f"_{old[len(_ports(expired)) - 1]}"
    assert rt.cookie_jar_needs_pruning(_left(jar, {n for n in expired if not n.endswith(last)}))


def test_an_expired_token_is_pruned_even_on_a_recent_port() -> None:
    now = time.time()
    lapsed = _foreign_token(now - 60, session_exp=now - 1)
    jar = _pair(LIVE[0], now - 60, 3500) | {f"mc_token_{LIVE[1]}": lapsed}
    jar[f"mc_refresh_{LIVE[1]}"] = _foreign_token(now - 60, session_exp=now + HOUR)
    assert rt.prunable_foreign_port_cookies(jar, PORT) == [(f"mc_token_{LIVE[1]}", "/")]


def test_recent_ports_still_go_oldest_first_near_the_header_limit() -> None:
    now = time.time()
    recent = range(8000, 8020)
    jar: dict[str, str] = {}
    for age, port in enumerate(recent):
        jar |= _pair(port, now - (100 - age) * 60, 1000)
    assert rt._crew_cookie_bytes(jar) > rt.COOKIE_JAR_HARD_LIMIT_BYTES
    expired = {name for name, _path in rt.prunable_foreign_port_cookies(jar, PORT)}
    assert _ports(expired) == set(recent[: len(_ports(expired))])
    assert rt._crew_cookie_bytes(_left(jar, expired)) <= rt.COOKIE_JAR_HARD_LIMIT_BYTES


def test_a_cookie_with_no_readable_issue_time_goes_first() -> None:
    now = time.time()
    jar = _pair(LIVE[0], now - 60, 1500) | {"mc_token_9999": "not-a-token" * 300}
    assert rt.prunable_foreign_port_cookies(jar, PORT) == [("mc_token_9999", "/")]


def test_a_small_jar_is_left_alone() -> None:
    assert rt.prunable_foreign_port_cookies(_pair(DEAD[0], 0.0, 10), PORT) == []
