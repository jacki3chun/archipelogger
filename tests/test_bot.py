"""Chat commands, Channel Points traps and EventSub, against fake Twitch and Archipelago servers."""

import asyncio
import json
import shlex
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

from archipelogger.ap_client import AdminError, ArchipelagoClient
from archipelogger.config import (CommandSetting, CommandsConfig, ConfigError, TrapsConfig, parse_config)
from archipelogger.datapackage import DataPackage
from archipelogger.events import EventKind
from archipelogger.formatter import format_event
from archipelogger.parser import STATUS_GOAL
from archipelogger.rules import Filters
from archipelogger.twitch.auth import TokenStore, TwitchAuth
from archipelogger.twitch.bot import CHAT_MESSAGE, REDEMPTION, TwitchBot
from archipelogger.twitch.chat import RateLimiter, TwitchChatClient, neutralize
from archipelogger.twitch.commands import ChatCommands
from archipelogger.twitch.traps import automatic_trap_items, read_admin_password, save_admin_password

from .conftest import CONNECTED, GAMES
from .test_twitch import CLIENT_ID, FakeTwitch, no_sleep, saved_token, twitch_config

ROBIN_HINT = {"receiving_player": 1, "finding_player": 2, "location": 600, "item": 100, "found": False,
              "entrance": "", "item_flags": 1, "status": 30, "class": "Hint"}
FOUND_HINT = dict(ROBIN_HINT, item=101, found=True, status=40)


async def until(predicate, timeout=5.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.01)


def chat_event(text, user="7", badges=(), message_id="msg-1", **extra):
    event = {"broadcaster_user_id": "1001", "chatter_user_id": user, "chatter_user_login": f"viewer{user}",
             "chatter_user_name": f"Viewer{user}", "message_id": message_id, "message": {"text": text},
             "badges": [{"set_id": b, "id": "1", "info": ""} for b in badges],
             "source_broadcaster_user_id": None}
    event.update(extra)
    return event


# -- room state and commands ----------------------------------------------------------------


@pytest.fixture
def room(session):
    session.checked, session.missing = {500}, {501}
    session.set_data("_read_hints_0_1", [ROBIN_HINT, FOUND_HINT])
    session.set_data("_read_client_status_0_2", STATUS_GOAL)
    session.set_data("_read_client_status_0_3", 20)
    return session


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def commands(session, clock=None, **settings):
    config = CommandsConfig(enabled=True, user_cooldown=15,
                            commands={name: CommandSetting(**settings.get(name, {}))
                                      for name in ("checks", "hints", "goal", "players")})
    return ChatCommands(config, lambda: session, clock=clock or Clock())


def test_room_state_from_packets(session):
    connected = dict(CONNECTED, checked_locations=[500], missing_locations=[501])
    session.load_connected(connected)
    assert (session.checked, session.missing) == ({500}, {501})
    session.update_room({"cmd": "RoomUpdate", "checked_locations": [501]})
    assert (session.checked, session.missing) == ({500, 501}, set())
    assert session.storage_keys() == ["_read_hints_0_1", "_read_client_status_0_1",
                                      "_read_client_status_0_2", "_read_client_status_0_3"]
    goal = session.parse_print_json({"cmd": "PrintJSON", "type": "Goal", "team": 0, "slot": 3, "data": []})
    assert goal.kind == EventKind.GOAL and session.goal_done(3)


def test_command_answers(room):
    c = commands(room)
    assert c.answer("checks") == "Robin (Zelda): 1/2 locations checked (50%)"
    # Only the hint for an item Robin still needs; the found one is left out.
    assert c.answer("hints") == "Robin's open hints: Hookshot at Alice's Brinstar Pillar"
    assert c.answer("goal") == "Goal: 1/3 done — ✔ Alice | still playing: Robin, Bob"
    assert c.answer("players") == "3 players: Robin (Zelda) | Alice (Metroid) | Bob (Zelda)"
    assert c.command_name("!traps") is None  # removed


def test_commands_need_a_connection():
    c = ChatCommands(CommandsConfig(enabled=True, commands={"checks": CommandSetting()}), lambda: None)
    assert c.reply_for(chat_event("!checks")) == "Not connected to Archipelago right now."


def test_command_parsing_aliases_and_noise(room):
    c = commands(room)
    assert c.command_name("!Check please") == "checks"
    assert c.command_name("!status") == "goal"
    assert c.command_name("hello !checks") is None
    assert c.command_name("!ban someone") is None
    assert c.command_name("!") is None


def test_cooldowns_and_mods(room):
    clock = Clock()
    c = commands(room, clock, players={"mods_only": True}, goal={"enabled": False})
    assert c.reply_for(chat_event("!checks", user="1"))
    assert c.reply_for(chat_event("!checks", user="2")) is None      # command cooldown (30s)
    assert c.reply_for(chat_event("!hints", user="1")) is None       # same viewer within 15s
    assert c.reply_for(chat_event("!hints", user="2"))               # another viewer, another command
    assert c.reply_for(chat_event("!checks", user="3", badges=["moderator"]))  # mods skip cooldowns
    assert c.reply_for(chat_event("!players", user="4")) is None     # mods only
    assert c.reply_for(chat_event("!players", user="4", badges=["broadcaster"]))
    assert c.reply_for(chat_event("!goal", user="5")) is None        # turned off
    clock.now += 31
    assert c.reply_for(chat_event("!checks", user="2"))


def test_shared_chat_messages_are_ignored(room):
    c = commands(room)
    assert c.reply_for(chat_event("!checks", source_broadcaster_user_id="9999")) is None
    assert c.reply_for(chat_event("!checks", source_broadcaster_user_id="1001"))


def test_long_answers_fit_one_message(room):
    room.hints = [dict(ROBIN_HINT, location=600) for _ in range(60)]
    answer = commands(room).answer("hints")
    assert len(answer) <= 500 and answer.endswith("more)")


def test_posts_never_trigger_commands():
    assert neutralize("!checks") == "▸ !checks"


def test_own_admin_chat_is_hidden(session):
    packet = {"cmd": "PrintJSON", "type": "Chat", "team": 0, "slot": 1, "message": "!admin /send Bob x",
              "data": [{"text": "Robin: !admin /send Bob x"}]}
    assert session.parse_print_json(packet) is None
    assert session.parse_print_json(dict(packet, slot=2)) is not None


# -- config ------------------------------------------------------------------------------------


def base_config(**twitch):
    return {"archipelago": {"server": "localhost", "slot": "Robin"},
            "sinks": {"twitch": {"client_id": "abc", "channel": "robin", **twitch}}}


def test_config_parses_commands_and_traps(tmp_path):
    config = parse_config(base_config(
        commands={"enabled": True, "user_cooldown": 5, "hints": {"mods_only": True, "cooldown": 0}},
        traps={"enabled": True, "cost": 1000, "players": ["Robin", "Bob"], "items": {"Zelda": ["Ice Trap"]}},
    ), tmp_path)
    t = config.twitch
    assert t.bot_enabled and not t.enabled
    assert t.commands.setting("hints") == CommandSetting(enabled=True, mods_only=True, cooldown=0)
    assert t.commands.setting("checks") == CommandSetting()
    assert t.traps.allows_player("bob") and not t.traps.allows_player("Alice")
    assert t.traps.items == {"Zelda": ("Ice Trap",)}
    assert t.traps.admin_password_file == tmp_path / ".archipelago-admin"


@pytest.mark.parametrize("twitch, message", [
    ({"traps": {"title": "x" * 46}}, "45 characters"),
    ({"traps": {"cost": 0}}, "cost"),
    ({"traps": {"players": "Robin"}}, "players"),
    ({"commands": {"checks": {"cooldown": -1}}}, "cooldown"),
    ({"client_id": "", "commands": {"enabled": True}}, "client_id and channel"),
])
def test_config_rejects_bad_bot_settings(tmp_path, twitch, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(base_config(**twitch), tmp_path)


def test_admin_password_file(tmp_path):
    path = tmp_path / ".archipelago-admin"
    assert read_admin_password(path) == ""
    save_admin_password(path, " secret \n")
    assert read_admin_password(path) == "secret"
    save_admin_password(path, "")
    assert not path.exists()


def test_automatic_trap_items():
    assert automatic_trap_items(["Ice Trap", "Trap: Slow", "Traps Bundle", "Trapeze", "Hookshot"]) == [
        "Ice Trap", "Trap: Slow", "Traps Bundle"]


# -- the admin /send command against a fake Archipelago server --------------------------------------


class AdminServer:
    """Answers like Archipelago's MultiServer: !admin login, then !admin /send."""

    def __init__(self, server_password="secret", steal_login_after=0):
        self.server_password = server_password
        self.steal_login_after = steal_login_after  # someone else logs in as admin after N sends
        self.admin = False
        self.sends = 0
        self.said: list[str] = []

    def text(self, text, ptype=None, **extra):
        packet = {"cmd": "PrintJSON", "data": [{"text": text}], **extra}
        if ptype:
            packet["type"] = ptype
        return packet

    async def handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json([{"cmd": "RoomInfo", "password": False, "games": list(GAMES),
                             "datapackage_checksums": {g: d["checksum"] for g, d in GAMES.items()}}])
        async for msg in ws:
            for packet in json.loads(msg.data):
                cmd = packet["cmd"]
                if cmd == "GetDataPackage":
                    await ws.send_json([{"cmd": "DataPackage", "data": {"games": GAMES}}])
                elif cmd == "Connect":
                    await ws.send_json([dict(CONNECTED, checked_locations=[500], missing_locations=[501])])
                elif cmd == "Get":
                    await ws.send_json([{"cmd": "Retrieved", "keys": {k: None for k in packet["keys"]}}])
                elif cmd == "Say":
                    self.said.append(packet["text"])
                    await ws.send_json(self.answer(packet["text"]))
        return ws

    def answer(self, text):
        command = text.removeprefix("!admin ").strip()
        masked = "!admin login ****" if command.startswith("login") else text
        out = [self.text(f"Robin: {masked}", "Chat", team=0, slot=1, message=masked)]
        if not self.server_password:
            return out + [self.text("Sorry, Remote administration is disabled", "CommandResult")]
        if command.startswith("login "):
            ok = command == f"login {self.server_password}"
            self.admin = ok
            return out + [self.text("Login successful. You can now issue server side commands." if ok
                                    else "Password incorrect.", "CommandResult")]
        if not self.admin:
            return out + [self.text("You must first login using !admin login [password]", "CommandResult")]
        args = shlex.split(command)
        assert args[0] == "/send"
        player, item = args[1], " ".join(args[2:])
        game = {"Robin": "Zelda", "Bob": "Zelda", "Alice": "Metroid"}[player]
        if item not in GAMES[game]["item_name_to_id"]:
            return out + [self.text(f"No item matches {item}", "AdminCommandResult")]
        self.sends += 1
        if self.steal_login_after and self.sends >= self.steal_login_after:
            self.admin = False
        return out + [self.text(f'Cheat console: sending "{item}" to {player}')]

    async def start(self):
        app = web.Application()
        app.router.add_get("/", self.handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        return f"ws://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"


def run_admin(tmp_path, steps, **server_options):
    async def main():
        server = AdminServer(**server_options)
        url = await server.start()
        from archipelogger.config import ArchipelagoConfig

        events = []
        client = ArchipelagoClient(ArchipelagoConfig(server=url, slot="Robin"), DataPackage(tmp_path),
                                   lambda e, s: events.append(e))
        task = asyncio.create_task(client.run())
        try:
            await until(lambda: client.online)
            return server, events, await steps(client)
        finally:
            task.cancel()
            await server.runner.cleanup()
    return asyncio.run(main())


def test_send_item_logs_in_once_and_sends(tmp_path):
    async def steps(client):
        await client.send_item("Bob", "Ice Trap", "secret")
        await client.send_item("Robin", "Ice Trap", "secret")
        return client

    server, events, client = run_admin(tmp_path, steps)
    assert server.said == ["!admin login secret", "!admin /send Bob 'Ice Trap'", "!admin /send Robin 'Ice Trap'"]
    assert client.session.checked == {500}
    # Our own "!admin ..." chat lines are not shown as chat.
    assert not [e for e in events if e.kind == EventKind.CHAT]


def test_send_item_logs_in_again_when_replaced(tmp_path):
    async def steps(client):
        await client.send_item("Bob", "Ice Trap", "secret")
        await client.send_item("Bob", "Ice Trap", "secret")

    server, _, _ = run_admin(tmp_path, steps, steal_login_after=1)
    assert server.said.count("!admin login secret") == 2 and server.sends == 2


@pytest.mark.parametrize("options, password, item, message", [
    ({}, "wrong", "Ice Trap", "password is wrong"),
    ({"server_password": ""}, "secret", "Ice Trap", "no admin password"),
    ({}, "secret", "Fire Trap", "No item matches"),
    ({}, "", "Ice Trap", "No Archipelago admin password"),
])
def test_send_item_failures(tmp_path, options, password, item, message):
    async def steps(client):
        with pytest.raises(AdminError, match=message):
            await client.send_item("Bob", item, password)

    run_admin(tmp_path, steps, **options)


# -- the bot against a fake Twitch: EventSub, rewards, redemptions ------------------------------------


class FakeBotTwitch(FakeTwitch):
    def __init__(self, affiliate=True, leftovers=()):
        super().__init__()
        self.affiliate = affiliate
        self.rewards: list[dict] = []
        self.reward_patches: list[dict] = []
        self.leftovers = list(leftovers)
        self.redemption_updates: list[tuple[list[str], str]] = []
        self.subscriptions: list[dict] = []
        self.sessions: dict[str, web.WebSocketResponse] = {}
        self.connections = 0

    def add_routes(self, app):
        app.router.add_get("/helix/channel_points/custom_rewards", self.get_rewards)
        app.router.add_post("/helix/channel_points/custom_rewards", self.create_reward)
        app.router.add_patch("/helix/channel_points/custom_rewards", self.update_reward)
        app.router.add_get("/helix/channel_points/custom_rewards/redemptions", self.get_redemptions)
        app.router.add_patch("/helix/channel_points/custom_rewards/redemptions", self.update_redemptions)
        app.router.add_post("/helix/eventsub/subscriptions", self.subscribe)
        app.router.add_get("/ws", self.eventsub)

    def _check(self, request):
        assert self._authorized(request) and request.query["broadcaster_id"] == "42"
        if not self.affiliate:
            return web.json_response({"status": 403, "message": "The broadcaster is not a partner or affiliate."},
                                     status=403)
        return None

    async def get_rewards(self, request):
        if (denied := self._check(request)) is not None:
            return denied
        assert request.query["only_manageable_rewards"] == "true"
        return web.json_response({"data": self.rewards})

    async def create_reward(self, request):
        if (denied := self._check(request)) is not None:
            return denied
        body = await request.json()
        assert "is_paused" not in body and len(body["title"]) <= 45
        reward = dict(body, id=f"reward-{len(self.rewards) + 1}", is_paused=False)
        self.rewards.append(reward)
        return web.json_response({"data": [reward]})

    async def update_reward(self, request):
        if (denied := self._check(request)) is not None:
            return denied
        body = await request.json()
        self.reward_patches.append(body)
        reward = next(r for r in self.rewards if r["id"] == request.query["id"])
        reward.update(body)
        return web.json_response({"data": [reward]})

    async def get_redemptions(self, request):
        if (denied := self._check(request)) is not None:
            return denied
        assert request.query["status"] == "UNFULFILLED"
        return web.json_response({"data": [{"id": i} for i in self.leftovers]})

    async def update_redemptions(self, request):
        if (denied := self._check(request)) is not None:
            return denied
        ids = request.query.getall("id")
        self.redemption_updates.append((ids, (await request.json())["status"]))
        return web.json_response({"data": [{"id": i} for i in ids]})

    async def subscribe(self, request):
        assert self._authorized(request)
        body = await request.json()
        assert body["transport"]["session_id"] in self.sessions
        self.subscriptions.append(body)
        return web.json_response({"data": [dict(body, id="sub", status="enabled")]}, status=202)

    async def eventsub(self, request):
        ws = web.WebSocketResponse(autoping=True)
        await ws.prepare(request)
        self.connections += 1
        session_id = f"session-{self.connections}"
        self.sessions[session_id] = ws
        await ws.send_json({"metadata": {"message_id": f"w{self.connections}", "message_type": "session_welcome"},
                            "payload": {"session": {"id": session_id, "status": "connected",
                                                    "keepalive_timeout_seconds": 10, "reconnect_url": None}}})
        async for msg in ws:  # the client must not send anything
            raise AssertionError(f"client sent {msg.data!r}")
        self.sessions.pop(session_id, None)
        return ws

    @property
    def live(self):
        return [ws for ws in self.sessions.values() if not ws.closed]

    async def notify(self, sub_type, event, message_id=None):
        self.counter += 1
        await self.live[-1].send_json({
            "metadata": {"message_id": message_id or f"n{self.counter}", "message_type": "notification",
                         "subscription_type": sub_type},
            "payload": {"subscription": {"type": sub_type}, "event": event}})


class StubAP:
    """Stands in for the Archipelago client: a session, and a /send that records what it got."""

    def __init__(self, session):
        self.session = session
        self.online = True
        self.sent = []
        self.events = []
        self.fail = None

    async def send_item(self, player, item, password):
        if self.fail:
            raise AdminError(self.fail)
        self.sent.append((player, item, password))

    def on_event(self, event, session):
        self.events.append(event)


def bot_config(tmp_path, commands=True, traps=True, **trap_options):
    (tmp_path / ".archipelago-admin").write_text("secret", encoding="utf-8")
    trap_values = dict(enabled=traps, players=("Robin", "Bob", "Alice"),
                       admin_password_file=tmp_path / ".archipelago-admin")
    trap_values.update(trap_options)
    return twitch_config(tmp_path, channel="robinbot", enabled=False, filters=Filters.from_dict({}),
                         commands=CommandsConfig(enabled=commands, commands={
                             n: CommandSetting() for n in ("checks", "hints", "goal", "players")}),
                         traps=TrapsConfig(**trap_values))


def run_bot(tmp_path, session, steps, fake=None, scopes=None, **config_options):
    saved_token(tmp_path, **({"scopes": scopes} if scopes else {}))
    fake = fake or FakeBotTwitch()

    async def main():
        base = await fake.start()
        config = bot_config(tmp_path, **config_options)
        chat = TwitchChatClient(config, TwitchAuth(TokenStore(config.token_file), CLIENT_ID,
                                                   auth_base=f"{base}/oauth2"), api_base=f"{base}/helix")
        bot = TwitchBot(config, chat=chat, limiter=RateLimiter(sleep=no_sleep), api_base=f"{base}/helix",
                        eventsub_url=base.replace("http", "ws") + "/ws")
        ap = StubAP(session)
        bot.attach(ap)
        task = asyncio.create_task(bot.run())
        try:
            return await steps(fake, bot, ap)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await fake.runner.cleanup()
    return fake, asyncio.run(main())


def redemption(user_input, rid="r1", reward_id="reward-1"):
    return {"id": rid, "broadcaster_user_id": "42", "user_id": "7", "user_login": "viewer7",
            "user_name": "Viewer7", "user_input": user_input, "status": "unfulfilled",
            "reward": {"id": reward_id, "title": "Send an Archipelago trap", "cost": 500, "prompt": ""}}


def test_bot_subscribes_creates_reward_and_follows_connection(tmp_path, room):
    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)
        assert fake.rewards[0]["is_paused"] is True  # not connected to Archipelago yet
        bot.on_ap_status("online", "")
        await until(lambda: fake.rewards[0]["is_paused"] is False)
        bot.on_ap_status("offline", "")
        await until(lambda: fake.rewards[0]["is_paused"] is True)

    fake, _ = run_bot(tmp_path, room, steps)
    chat_sub, reward_sub = fake.subscriptions
    assert chat_sub["type"] == CHAT_MESSAGE and chat_sub["condition"] == {"broadcaster_user_id": "42", "user_id": "42"}
    assert reward_sub["type"] == REDEMPTION and reward_sub["condition"]["reward_id"] == "reward-1"
    reward = fake.rewards[0]
    assert reward["title"] == "Send an Archipelago trap" and reward["cost"] == 500
    assert reward["is_user_input_required"] and reward["global_cooldown_seconds"] == 60


def test_bot_answers_commands_as_replies(tmp_path, room):
    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)
        # Twitch may deliver the same notification twice: answered once.
        await fake.notify(CHAT_MESSAGE, chat_event("!checks", message_id="abc"), message_id="same")
        await fake.notify(CHAT_MESSAGE, chat_event("!checks", badges=["moderator"], message_id="abc"),
                          message_id="same")
        await fake.notify(CHAT_MESSAGE, chat_event("just chatting", user="8", message_id="def"))
        await until(lambda: fake.sent)
        await asyncio.sleep(0.1)

    fake, _ = run_bot(tmp_path, room, steps)
    assert fake.sent == [{"broadcaster_id": "42", "sender_id": "42", "reply_parent_message_id": "abc",
                          "message": "Robin (Zelda): 1/2 locations checked (50%)"}]


def test_redemption_sends_a_trap_and_completes_it(tmp_path, room):
    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)
        bot.on_ap_status("online", "")
        await fake.notify(REDEMPTION, redemption("bo"))  # unique start of "Bob"
        await until(lambda: fake.redemption_updates)
        return ap

    fake, ap = run_bot(tmp_path, room, steps)
    assert ap.sent == [("Bob", "Ice Trap", "secret")]
    assert fake.redemption_updates == [(["r1"], "FULFILLED")]
    event = ap.events[0]
    assert event.redeemed_by == "Viewer7" and "trap" in event.categories
    assert format_event(event) == "Viewer7 sent Ice Trap to Bob with Channel Points"
    assert Filters.from_dict({"items": []}).allows(event, room.me)  # always shown


@pytest.mark.parametrize("user_input, fail, reason", [
    ("Alice", None, "that is not a player who can get traps (choose Robin, Bob or random)"),  # no Metroid traps
    ("<script>spam", None, "that is not a player"),
    ("random", "server said no", "the trap could not be sent"),
])
def test_redemption_problems_are_refunded(tmp_path, room, user_input, fail, reason):
    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)
        bot.on_ap_status("online", "")
        ap.fail = fail
        await fake.notify(REDEMPTION, redemption(user_input))
        await until(lambda: fake.redemption_updates and fake.sent)
        return ap

    fake, ap = run_bot(tmp_path, room, steps)
    assert fake.redemption_updates == [(["r1"], "CANCELED")]
    message = fake.sent[0]["message"]
    assert message.startswith(f"@Viewer7 {reason}") and message.endswith("Your points were refunded.")
    assert "<script>" not in message and not ap.events


def test_redemption_while_offline_is_refunded(tmp_path, room):
    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)
        ap.online = False
        await fake.notify(REDEMPTION, redemption("Bob"))
        await until(lambda: fake.redemption_updates)
        return ap

    fake, ap = run_bot(tmp_path, room, steps)
    assert fake.redemption_updates == [(["r1"], "CANCELED")] and not ap.sent


def test_other_rewards_are_ignored_and_leftovers_refunded(tmp_path, room):
    fake = FakeBotTwitch(leftovers=["old1", "old2"])

    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)
        await fake.notify(REDEMPTION, redemption("Bob", reward_id="someone-elses"))
        await asyncio.sleep(0.2)
        return ap

    fake, ap = run_bot(tmp_path, room, steps, fake=fake)
    assert fake.redemption_updates == [(["old1", "old2"], "CANCELED")] and not ap.sent


def test_existing_reward_is_reused_and_updated(tmp_path, room):
    fake = FakeBotTwitch()
    fake.rewards.append({"id": "mine", "title": "send an archipelago TRAP", "cost": 50, "is_paused": False})

    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)
        bot.apply(bot.commands.config, TrapsConfig(enabled=True, cost=900, players=("Robin",)))
        await until(lambda: fake.rewards[0]["cost"] == 900)

    fake, _ = run_bot(tmp_path, room, steps, fake=fake)
    assert len(fake.rewards) == 1 and fake.subscriptions[1]["condition"]["reward_id"] == "mine"


def test_non_affiliate_keeps_commands_working(tmp_path, room, caplog):
    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 1)
        await asyncio.sleep(0.1)

    fake, _ = run_bot(tmp_path, room, steps, fake=FakeBotTwitch(affiliate=False))
    assert [s["type"] for s in fake.subscriptions] == [CHAT_MESSAGE]
    assert "Affiliate or Partner" in caplog.text


def test_session_reconnect_moves_without_resubscribing(tmp_path, room):
    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)
        old = fake.live[-1]
        await old.send_json({"metadata": {"message_id": "rc", "message_type": "session_reconnect"},
                             "payload": {"session": {"id": "session-1", "status": "reconnecting",
                                                     "reconnect_url": bot.eventsub.url}}})
        await until(lambda: fake.connections == 2 and old.closed)
        await fake.notify(CHAT_MESSAGE, chat_event("!players"))
        await until(lambda: fake.sent)

    fake, _ = run_bot(tmp_path, room, steps)
    assert len(fake.subscriptions) == 2  # the subscriptions moved with the session
    assert fake.sent[0]["message"].startswith("3 players")


def test_missing_permissions_are_reported(tmp_path, room, caplog):
    async def steps(fake, bot, ap):
        await asyncio.sleep(0.5)

    # A sign-in from before this version: it can post, but not read chat or manage rewards.
    fake, _ = run_bot(tmp_path, room, steps, scopes=("user:write:chat", "user:read:moderated_channels"))
    assert fake.subscriptions == []
    assert "read chat" in caplog.text and "create the Channel Points reward" in caplog.text


def test_renaming_reuses_the_reward_and_hides_old_copies(tmp_path, room):
    fake = FakeBotTwitch()
    fake.rewards += [{"id": "old", "title": "Trap the streamer", "cost": 50, "is_enabled": False},
                     {"id": "copy", "title": "Another old one", "cost": 50, "is_enabled": True}]

    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)

    fake, _ = run_bot(tmp_path, room, steps, fake=fake)
    assert len(fake.rewards) == 2  # nothing new created
    renamed, extra = fake.rewards
    assert renamed["title"] == "Send an Archipelago trap" and renamed["is_enabled"] is True
    assert extra["is_enabled"] is False
    assert fake.subscriptions[1]["condition"]["reward_id"] == "old"


def test_turning_traps_off_ignores_redemptions(tmp_path, room):
    async def steps(fake, bot, ap):
        await until(lambda: len(fake.subscriptions) == 2)
        bot.on_ap_status("online", "")
        bot.apply(bot.commands.config, TrapsConfig(enabled=False, players=("Robin", "Bob")))
        await fake.notify(REDEMPTION, redemption("Bob"))
        await asyncio.sleep(0.3)
        return ap

    fake, ap = run_bot(tmp_path, room, steps)
    assert not ap.sent and not fake.redemption_updates


def test_bot_with_traps_off_hides_a_leftover_reward(tmp_path, room):
    fake = FakeBotTwitch()
    fake.rewards.append({"id": "mine", "title": "Send an Archipelago trap", "cost": 500, "is_enabled": True})

    async def steps(fake, bot, ap):
        await until(lambda: fake.subscriptions)
        await until(lambda: fake.rewards[0]["is_enabled"] is False)

    fake, _ = run_bot(tmp_path, room, steps, fake=fake, traps=False)
    assert [s["type"] for s in fake.subscriptions] == [CHAT_MESSAGE]


def test_hide_reward(tmp_path, room):
    saved_token(tmp_path)
    fake = FakeBotTwitch()
    fake.rewards += [{"id": "a", "title": "x", "is_enabled": True}, {"id": "b", "title": "y", "is_enabled": False}]

    async def main():
        from archipelogger.twitch.traps import TrapManager

        base = await fake.start()
        config = bot_config(tmp_path)
        chat = TwitchChatClient(config, TwitchAuth(TokenStore(config.token_file), CLIENT_ID,
                                                   auth_base=f"{base}/oauth2"), api_base=f"{base}/helix")
        try:
            async with aiohttp.ClientSession() as http:
                manager = TrapManager(config.traps, chat, say=None, api_base=f"{base}/helix")
                manager.reward_id = "a"
                return manager, await manager.hide_reward(http)
        finally:
            await fake.runner.cleanup()

    manager, hidden = asyncio.run(main())
    assert hidden == 1 and manager.reward_id is None
    assert [r["is_enabled"] for r in fake.rewards] == [False, False]
    assert fake.reward_patches == [{"is_enabled": False}]  # the hidden one was left alone
