"""Twitch sign-in, refresh, sending and batching, against a fake Twitch API."""

import asyncio
import time
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

from archipelogger.config import TwitchConfig, parse_config
from archipelogger.rules import ConfigError, Filters
from archipelogger.twitch.auth import (Token, TokenStore, TwitchAuth, TwitchAuthError, finish_device_flow,
                                       start_device_flow)
from archipelogger.twitch.chat import (ChannelNotAllowed, RateLimiter, TwitchChatClient, TwitchChatSink,
                                       build_grouped_messages, build_messages, neutralize)

from .conftest import item_send

CLIENT_ID = "test-client"
ALL_SCOPES = ["user:write:chat", "user:read:moderated_channels", "user:read:chat", "channel:manage:redemptions"]
# The bot (user 42, "robinbot") moderates channel 1001 ("robin"), listed on the second page.
CHANNELS = {"robin": "1001", "stranger": "2002", "robinbot": "42"}


async def no_sleep(_seconds):
    await asyncio.sleep(0)


class FakeTwitch:
    def __init__(self) -> None:
        self.pending_polls = 2
        self.valid_access = {"access-1"}
        self.valid_refresh = {"refresh-1"}
        self.counter = 1
        self.sent: list[dict] = []
        self.reject_next_send_401 = False
        self.drop_next = False
        self.moderation_calls = 0

    def issue(self) -> dict:
        self.counter += 1
        access, refresh = f"access-{self.counter}", f"refresh-{self.counter}"
        self.valid_access.add(access)
        self.valid_refresh.add(refresh)
        return {"access_token": access, "refresh_token": refresh, "expires_in": 14400,
                "scope": ALL_SCOPES, "token_type": "bearer"}

    async def device(self, request):
        form = await request.post()
        assert form["client_id"] == CLIENT_ID and form["scopes"] == " ".join(ALL_SCOPES)
        return web.json_response({"device_code": "dev-1", "user_code": "ABCD1234", "interval": 1,
                                  "expires_in": 1800, "verification_uri": "https://www.twitch.tv/activate"})

    async def token(self, request):
        form = await request.post()
        if form["grant_type"] == "urn:ietf:params:oauth:grant-type:device_code":
            if self.pending_polls:
                self.pending_polls -= 1
                return web.json_response({"status": 400, "message": "authorization_pending"}, status=400)
            return web.json_response(self.issue())
        assert form["grant_type"] == "refresh_token" and "client_secret" not in form
        if form["refresh_token"] not in self.valid_refresh:
            return web.json_response({"status": 400, "message": "Invalid refresh token"}, status=400)
        self.valid_refresh.discard(form["refresh_token"])  # one-time use
        return web.json_response(self.issue())

    async def validate(self, request):
        token = request.headers["Authorization"].removeprefix("OAuth ")
        if token not in self.valid_access:
            return web.json_response({"status": 401, "message": "invalid access token"}, status=401)
        return web.json_response({"client_id": CLIENT_ID, "login": "robinbot", "user_id": "42",
                                  "scopes": ALL_SCOPES, "expires_in": 14400})

    def _authorized(self, request) -> bool:
        return (request.headers.get("Client-Id") == CLIENT_ID and
                request.headers.get("Authorization", "").removeprefix("Bearer ") in self.valid_access)

    async def users(self, request):
        if not self._authorized(request):
            return web.json_response({"status": 401}, status=401)
        login = request.query["login"]
        if login in CHANNELS:
            return web.json_response({"data": [{"id": CHANNELS[login], "login": login}]})
        return web.json_response({"data": []})

    async def moderation(self, request):
        if not self._authorized(request):
            return web.json_response({"status": 401}, status=401)
        assert request.query["user_id"] == "42"
        self.moderation_calls += 1
        if request.query.get("after") == "page2":
            return web.json_response({"data": [{"broadcaster_id": "1001", "broadcaster_login": "robin"}],
                                      "pagination": {}})
        return web.json_response({"data": [{"broadcaster_id": "3003", "broadcaster_login": "someone"}],
                                  "pagination": {"cursor": "page2"}})

    async def chat(self, request):
        if self.reject_next_send_401 or not self._authorized(request):
            self.reject_next_send_401 = False
            return web.json_response({"status": 401}, status=401)
        body = await request.json()
        assert body["broadcaster_id"] in ("1001", "42") and body["sender_id"] == "42"
        assert len(body["message"]) <= 500
        if self.drop_next:
            self.drop_next = False
            return web.json_response({"data": [{"message_id": "", "is_sent": False, "drop_reason": {
                "code": "msg_duplicate", "message": "duplicate"}}]})
        self.sent.append(body)
        return web.json_response({"data": [{"message_id": f"m{len(self.sent)}", "is_sent": True,
                                            "drop_reason": None}]})

    def add_routes(self, app: web.Application) -> None:
        """Subclasses add more of the Twitch API here."""

    async def start(self) -> str:
        app = web.Application()
        app.router.add_post("/oauth2/device", self.device)
        app.router.add_post("/oauth2/token", self.token)
        app.router.add_get("/oauth2/validate", self.validate)
        app.router.add_get("/helix/users", self.users)
        app.router.add_get("/helix/moderation/channels", self.moderation)
        app.router.add_post("/helix/chat/messages", self.chat)
        self.add_routes(app)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"


def run_with_fake(scenario):
    async def main():
        fake = FakeTwitch()
        base = await fake.start()
        try:
            async with aiohttp.ClientSession() as http:
                return await scenario(fake, base, http)
        finally:
            await fake.runner.cleanup()
    return asyncio.run(main())


def twitch_config(tmp_path: Path, **overrides) -> TwitchConfig:
    values = dict(enabled=True, client_id=CLIENT_ID, channel="robin", relay_chat=False, emoji=True,
                  batch_seconds=0.05, max_messages_per_batch=3, token_file=tmp_path / "token.json",
                  filters=Filters.from_dict({}))
    values.update(overrides)
    return TwitchConfig(**values)


def saved_token(tmp_path, **overrides) -> TokenStore:
    store = TokenStore(tmp_path / "token.json")
    values = dict(access_token="access-1", refresh_token="refresh-1", expires_at=time.time() + 3600,
                  login="robinbot", user_id="42", client_id=CLIENT_ID, scopes=tuple(ALL_SCOPES))
    values.update(overrides)
    store.save(Token(**values))
    return store


# -- sign-in and refresh ---------------------------------------------------------------


def test_device_flow_waits_for_approval(tmp_path):
    async def scenario(fake, base, http):
        device = await start_device_flow(http, CLIENT_ID, auth_base=f"{base}/oauth2")
        assert device.user_code == "ABCD1234"
        return await finish_device_flow(http, CLIENT_ID, device, auth_base=f"{base}/oauth2", sleep=no_sleep)

    token = run_with_fake(scenario)
    assert (token.login, token.user_id, token.client_id) == ("robinbot", "42", CLIENT_ID)
    assert token.access_token == "access-2" and token.refresh_token == "refresh-2"
    TokenStore(tmp_path / "t.json").save(token)
    assert TokenStore(tmp_path / "t.json").load() == token


def test_refresh_rotates_and_saves_the_one_time_refresh_token(tmp_path):
    store = saved_token(tmp_path, expires_at=time.time() + 10)  # inside the refresh margin

    async def scenario(fake, base, http):
        auth = TwitchAuth(store, CLIENT_ID, auth_base=f"{base}/oauth2")
        first = await auth.token(http)
        second = await auth.token(http)  # fresh now: no second refresh
        return fake, first, second

    fake, first, second = run_with_fake(scenario)
    assert first.access_token == "access-2" and second is first
    assert store.load().refresh_token == "refresh-2"
    assert "refresh-1" not in fake.valid_refresh


def test_dead_refresh_token_asks_to_sign_in_again(tmp_path):
    store = saved_token(tmp_path, refresh_token="revoked", expires_at=0)

    async def scenario(fake, base, http):
        with pytest.raises(TwitchAuthError, match="Sign in again"):
            await TwitchAuth(store, CLIENT_ID, auth_base=f"{base}/oauth2").token(http)

    run_with_fake(scenario)


def test_not_signed_in(tmp_path):
    async def scenario(fake, base, http):
        with pytest.raises(TwitchAuthError, match="Not signed in"):
            await TwitchAuth(TokenStore(tmp_path / "none.json"), CLIENT_ID).token(http)

    run_with_fake(scenario)


# -- sending ---------------------------------------------------------------------------


def test_send_retries_once_after_401_with_a_refresh(tmp_path):
    saved_token(tmp_path)

    async def scenario(fake, base, http):
        fake.reject_next_send_401 = True
        config = twitch_config(tmp_path)
        auth = TwitchAuth(TokenStore(config.token_file), CLIENT_ID, auth_base=f"{base}/oauth2")
        chat = TwitchChatClient(config, auth, api_base=f"{base}/helix")
        assert await chat.send(http, "hello")
        return fake

    fake = run_with_fake(scenario)
    assert [m["message"] for m in fake.sent] == ["hello"]


def test_dropped_message_reports_false(tmp_path):
    saved_token(tmp_path)

    async def scenario(fake, base, http):
        fake.drop_next = True
        config = twitch_config(tmp_path)
        auth = TwitchAuth(TokenStore(config.token_file), CLIENT_ID, auth_base=f"{base}/oauth2")
        return await TwitchChatClient(config, auth, api_base=f"{base}/helix").send(http, "x")

    assert run_with_fake(scenario) is False


def test_sink_filters_groups_and_posts(tmp_path, session):
    saved_token(tmp_path)

    async def scenario(fake, base, http):
        config = twitch_config(tmp_path)
        auth = TwitchAuth(TokenStore(config.token_file), CLIENT_ID, auth_base=f"{base}/oauth2")
        sink = TwitchChatSink(config, auth=auth, api_base=f"{base}/helix",
                              limiter=RateLimiter(moderator=True, sleep=no_sleep))
        task = asyncio.create_task(sink.run())
        for packet in (item_send(2, 1, 100, 600, 1),   # to me, progression: posted
                       item_send(1, 2, 200, 500, 4),   # from me, trap: posted
                       item_send(2, 3, 201, 600, 1),   # between others: filtered out
                       item_send(2, 1, 101, 600, 0)):  # filler: filtered out
            sink.handle(session.parse_print_json(packet), session)
        for _ in range(100):
            await asyncio.sleep(0.02)
            if len(fake.sent) >= 2:
                break
        task.cancel()
        return fake

    fake = run_with_fake(scenario)
    assert [m["message"] for m in fake.sent] == [
        "⭐ Alice sent Hookshot to Robin (Brinstar Pillar)", "💥 Robin sent Morph Ball to Alice (Lost Woods)"]


def test_sink_reports_missing_sign_in_once(tmp_path, session, caplog):
    async def scenario(fake, base, http):
        config = twitch_config(tmp_path)
        sink = TwitchChatSink(config, auth=TwitchAuth(TokenStore(config.token_file), CLIENT_ID),
                              api_base=f"{base}/helix", limiter=RateLimiter(True, sleep=no_sleep))
        for _ in range(3):
            await sink._send(http, "x")

    run_with_fake(scenario)
    assert sum("Not signed in" in r.message for r in caplog.records) == 1


# -- batching and rate limits --------------------------------------------------------------


def test_build_messages_packs_lines():
    assert build_messages(["a", "b", "c"], max_messages=3) == ["a | b | c"]
    assert build_messages(["a" * 300, "b" * 300], max_messages=3) == ["a" * 300, "b" * 300]


def test_build_messages_summarizes_overflow():
    lines = [f"item {i:03d} " + "x" * 90 for i in range(300)]
    messages = build_messages(lines, max_messages=3)
    assert len(messages) == 3
    assert all(len(m) <= 500 for m in messages)
    shown = sum(m.count("item ") for m in messages)
    assert messages[-1].endswith(f"(+{300 - shown} more)")


def test_grouped_messages_one_per_category():
    groups = [["⭐ a", "⭐ b"], ["📦 c"], ["💥 d", "💥 e"]]
    assert build_grouped_messages(groups, max_messages=3) == ["⭐ a | ⭐ b", "📦 c", "💥 d | 💥 e"]
    # More categories than the budget: each still gets its own message.
    assert len(build_grouped_messages(groups + [["💡 f"]], max_messages=3)) == 4
    assert build_grouped_messages([[], ["x"]], max_messages=3) == ["x"]


def test_grouped_messages_share_the_spare_budget():
    big = [f"item {i:03d} " + "x" * 90 for i in range(30)]   # needs 7 messages alone
    messages = build_grouped_messages([big, ["📦 small"]], max_messages=4)
    assert len(messages) == 4 and messages[-1] == "📦 small"
    assert messages[2].endswith("more)")


def test_build_messages_truncates_a_huge_line():
    [message] = build_messages(["y" * 900], max_messages=3)
    assert len(message) == 500 and message.endswith("…")


def test_rate_limiter_regular_account():
    now = [0.0]
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    async def scenario():
        limiter = RateLimiter(moderator=False, clock=lambda: now[0], sleep=fake_sleep)
        for _ in range(19):
            await limiter.acquire()
        return limiter

    asyncio.run(scenario())
    # 1.1s apart for the first 18, then the 19th waits for the 30s window to open up.
    assert waits[:17] == pytest.approx([1.1] * 17)
    assert now[0] == pytest.approx(30.0)


# -- config ------------------------------------------------------------------------------


def test_twitch_config_requires_client_id_and_channel(tmp_path):
    base = {"archipelago": {"server": "localhost", "slot": "Robin"}}
    with pytest.raises(ConfigError, match="client_id"):
        parse_config({**base, "sinks": {"twitch": {"enabled": True, "channel": "robin"}}}, tmp_path)
    with pytest.raises(ConfigError, match="channel"):
        parse_config({**base, "sinks": {"twitch": {"enabled": True, "client_id": "x"}}}, tmp_path)
    config = parse_config({**base, "sinks": {"twitch": {
        "enabled": True, "client_id": "x", "channel": "https://twitch.tv/Robin",
        "filters": {"events": ["goal"]}}}}, tmp_path)
    assert config.twitch.channel == "robin"
    assert config.twitch.filters.base.events == {"goal"}
    assert config.console.filters.base.events != {"goal"}
    assert config.twitch.token_file == tmp_path / ".twitch-token.json"


# -- safeguards ----------------------------------------------------------------------------


def make_chat(fake_base, tmp_path, **overrides):
    config = twitch_config(tmp_path, **overrides)
    auth = TwitchAuth(TokenStore(config.token_file), CLIENT_ID, auth_base=f"{fake_base}/oauth2")
    return TwitchChatClient(config, auth, api_base=f"{fake_base}/helix")


def test_posts_in_a_channel_it_moderates_and_caches_the_check(tmp_path):
    saved_token(tmp_path)

    async def scenario(fake, base, http):
        chat = make_chat(base, tmp_path)
        assert await chat.check_permission(http) == "moderator"
        assert await chat.send(http, "one") and await chat.send(http, "two")
        return fake

    fake = run_with_fake(scenario)
    assert fake.moderation_calls == 2  # two pages, checked once
    assert [m["message"] for m in fake.sent] == ["one", "two"]


def test_posts_in_its_own_channel(tmp_path):
    saved_token(tmp_path)

    async def scenario(fake, base, http):
        chat = make_chat(base, tmp_path, channel="robinbot")
        assert await chat.check_permission(http) == "broadcaster"
        return fake

    assert run_with_fake(scenario).moderation_calls == 0


def test_refuses_a_channel_it_does_not_moderate(tmp_path):
    saved_token(tmp_path)

    async def scenario(fake, base, http):
        chat = make_chat(base, tmp_path, channel="stranger")
        with pytest.raises(ChannelNotAllowed, match="not the owner or a moderator of #stranger"):
            await chat.send(http, "spam")
        return fake

    assert run_with_fake(scenario).sent == []


def test_old_sign_in_without_the_new_permission_must_sign_in_again(tmp_path):
    saved_token(tmp_path, scopes=("user:write:chat",))

    async def scenario(fake, base, http):
        with pytest.raises(TwitchAuthError, match="Sign in to Twitch again"):
            await make_chat(base, tmp_path).send(http, "x")
        return fake

    assert run_with_fake(scenario).sent == []


def test_archipelago_chat_is_not_relayed_unless_enabled(tmp_path, session):
    chat_packet = {"cmd": "PrintJSON", "type": "Chat", "team": 0, "slot": 2, "message": "/ban robin",
                   "data": [{"text": "Alice: /ban robin"}]}
    server_text = {"cmd": "PrintJSON", "data": [{"text": "Hint points: 0"}]}
    goal = {"cmd": "PrintJSON", "type": "Goal", "team": 0, "slot": 2, "data": []}
    for relay, expected in ((False, 1), (True, 2)):
        sink = TwitchChatSink(twitch_config(tmp_path, relay_chat=relay),
                              auth=TwitchAuth(TokenStore(tmp_path / "none.json"), CLIENT_ID))
        for packet in (chat_packet, server_text, goal):
            sink.handle(session.parse_print_json(packet), session)
        assert sink.queue.qsize() == expected  # chat only with relay; server text never


def test_messages_can_never_be_chat_commands():
    assert neutralize("/ban robin") == "▸ /ban robin"
    assert neutralize("  .timeout x") == "▸ .timeout x"
    assert neutralize("⭐ Alice sent Hookshot") == "⭐ Alice sent Hookshot"
