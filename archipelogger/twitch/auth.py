"""Twitch sign-in with the Device Code Grant Flow, and token storage and refresh.

A "public" Twitch app needs no client secret: the user opens a Twitch page, enters a short
code, and approves. Tokens from this flow last 4 hours and are refreshed automatically.
Each refresh token works only once, so a new one is saved immediately after every refresh.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import aiohttp

log = logging.getLogger(__name__)

AUTH_BASE = "https://id.twitch.tv/oauth2"
# Post chat messages, and list the channels the account moderates (archipelogger only
# posts in the account's own channel or ones it moderates).
REQUIRED_SCOPES = ("user:write:chat", "user:read:moderated_channels")
# Read chat (for !commands), and create the Channel Points reward for traps and refund it.
CHAT_SCOPE = "user:read:chat"
REWARDS_SCOPE = "channel:manage:redemptions"
SCOPES = REQUIRED_SCOPES + (CHAT_SCOPE, REWARDS_SCOPE)
REFRESH_MARGIN_SECONDS = 300


class TwitchAuthError(Exception):
    """Sign-in failed or is needed again."""


@dataclass
class Token:
    access_token: str
    refresh_token: str
    expires_at: float
    login: str = ""
    user_id: str = ""
    client_id: str = ""
    scopes: tuple[str, ...] = ()

    def expires_soon(self, now: float | None = None) -> bool:
        return (now or time.time()) >= self.expires_at - REFRESH_MARGIN_SECONDS


@dataclass(frozen=True)
class DeviceCode:
    device_code: str
    user_code: str
    verification_uri: str
    interval: int
    expires_at: float


class TokenStore:
    """The saved sign-in, as a JSON file next to config.toml. It is a secret: keep it private."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Token | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            data["scopes"] = tuple(data.get("scopes", ()))
            return Token(**data)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as exc:
            log.warning("Ignoring unreadable Twitch sign-in file %s: %s", self.path, exc)
            return None

    def save(self, token: Token) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(asdict(token), indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


# -- device code flow -------------------------------------------------------------------


async def start_device_flow(http: aiohttp.ClientSession, client_id: str,
                            auth_base: str = AUTH_BASE) -> DeviceCode:
    data = await _post_form(http, f"{auth_base}/device",
                            {"client_id": client_id, "scopes": " ".join(SCOPES)})
    return DeviceCode(
        device_code=data["device_code"], user_code=data["user_code"],
        verification_uri=data["verification_uri"], interval=int(data.get("interval", 5)),
        expires_at=time.time() + int(data.get("expires_in", 1800)),
    )


async def finish_device_flow(http: aiohttp.ClientSession, client_id: str, device: DeviceCode,
                             auth_base: str = AUTH_BASE,
                             sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> Token:
    """Wait until the user approves on Twitch, then return a validated token."""
    interval = max(device.interval, 1)
    while True:
        if time.time() > device.expires_at:
            raise TwitchAuthError("The sign-in code expired. Start again.")
        await sleep(interval)
        status, data = await _post_form_raw(http, f"{auth_base}/token", {
            "client_id": client_id, "scopes": " ".join(SCOPES), "device_code": device.device_code,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        })
        if status == 200:
            return await _complete_token(http, client_id, data, auth_base)
        message = str(data.get("message", "")).lower()
        if "authorization_pending" in message:
            continue
        if "slow_down" in message:
            interval += 5
            continue
        if "denied" in message:
            raise TwitchAuthError("Sign-in was declined on Twitch.")
        raise TwitchAuthError(f"Twitch sign-in failed: {data.get('message') or status}")


async def refresh_token(http: aiohttp.ClientSession, client_id: str, token: Token,
                        auth_base: str = AUTH_BASE) -> Token:
    status, data = await _post_form_raw(http, f"{auth_base}/token", {
        "client_id": client_id, "grant_type": "refresh_token", "refresh_token": token.refresh_token,
    })
    if status != 200:
        raise TwitchAuthError("The Twitch sign-in has expired. Sign in again.")
    return await _complete_token(http, client_id, data, auth_base)


async def validate(http: aiohttp.ClientSession, access_token: str,
                   auth_base: str = AUTH_BASE) -> dict[str, Any] | None:
    async with http.get(f"{auth_base}/validate",
                        headers={"Authorization": f"OAuth {access_token}"}) as resp:
        if resp.status == 401:
            return None
        resp.raise_for_status()
        return await resp.json()


async def _complete_token(http: aiohttp.ClientSession, client_id: str, data: dict[str, Any],
                          auth_base: str) -> Token:
    info = await validate(http, data["access_token"], auth_base)
    if info is None:
        raise TwitchAuthError("Twitch returned a token it then rejected. Sign in again.")
    return Token(
        access_token=data["access_token"], refresh_token=data.get("refresh_token", ""),
        expires_at=time.time() + int(data.get("expires_in", 3600)),
        login=info.get("login", ""), user_id=str(info.get("user_id", "")), client_id=client_id,
        scopes=tuple(info.get("scopes") or data.get("scope") or ()),
    )


async def _post_form_raw(http: aiohttp.ClientSession, url: str,
                         form: dict[str, str]) -> tuple[int, dict[str, Any]]:
    async with http.post(url, data=form) as resp:
        try:
            data = await resp.json(content_type=None)
        except ValueError:
            data = {"message": await resp.text()}
        return resp.status, data if isinstance(data, dict) else {"message": str(data)}


async def _post_form(http: aiohttp.ClientSession, url: str, form: dict[str, str]) -> dict[str, Any]:
    status, data = await _post_form_raw(http, url, form)
    if status != 200:
        hint = " (is the Client ID right, and the app's client type Public?)" if status in (400, 401, 403) else ""
        raise TwitchAuthError(f"Twitch refused the sign-in request: {data.get('message') or status}{hint}")
    return data


# -- token holder used while sending ------------------------------------------------------


class TwitchAuth:
    """Hands out a valid access token, refreshing it (once, under a lock) when needed."""

    def __init__(self, store: TokenStore, client_id: str, auth_base: str = AUTH_BASE) -> None:
        self.store = store
        self.client_id = client_id
        self.auth_base = auth_base
        self._token: Token | None = None
        self._lock = asyncio.Lock()

    async def token(self, http: aiohttp.ClientSession, force_refresh: bool = False) -> Token:
        async with self._lock:
            if self._token is None or force_refresh:
                # Re-read: the window may have signed in (or refreshed) since we last looked.
                stored = self.store.load()
                if stored is not None and (self._token is None or stored.access_token != self._token.access_token):
                    self._token = stored
                    force_refresh = force_refresh and stored.expires_soon()
            token = self._token
            if token is None:
                raise TwitchAuthError("Not signed in to Twitch.")
            if token.client_id and token.client_id != self.client_id:
                raise TwitchAuthError("The saved Twitch sign-in is for a different Client ID. Sign in again.")
            if set(REQUIRED_SCOPES) - set(token.scopes):
                raise TwitchAuthError("Sign in to Twitch again: archipelogger now also needs permission "
                                      "to see which channels the account moderates.")
            if force_refresh or token.expires_soon():
                log.info("Refreshing the Twitch sign-in")
                try:
                    token = await refresh_token(http, self.client_id, token, self.auth_base)
                except TwitchAuthError:
                    self._token = None
                    raise
                self.store.save(token)
                self._token = token
            return token
