"""Command-line entry point: python -m archipelogger [--config config.toml]."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import webbrowser
from pathlib import Path

import aiohttp

from .ap_client import FatalConnectionError
from .config import Config, load_config
from .paths import default_config_path
from .rules import ConfigError
from .runtime import build_client, run_with_sinks
from .sinks.console import ConsoleSink

log = logging.getLogger("archipelogger")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="archipelogger", description=__doc__)
    parser.add_argument("--config", type=Path, default=default_config_path())
    parser.add_argument("-v", "--verbose", action="store_true", help="show debug logging")
    parser.add_argument("--gui", action="store_true", help="open the desktop window")
    parser.add_argument("--connect", action="store_true", help="with --gui: connect as soon as it opens")
    parser.add_argument("--twitch-login", action="store_true", help="sign in to Twitch, then exit")
    parser.add_argument("--twitch-test", action="store_true",
                        help="check the Twitch setup by posting a fixed test message, then exit")
    args = parser.parse_args(argv)

    if args.gui:
        from .gui.app import run

        return run(args.config, connect=args.connect)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        log.error("Config error: %s", exc)
        return 2

    if args.twitch_login:
        return asyncio.run(_twitch_login(config))
    if args.twitch_test:
        return asyncio.run(_twitch_test(config))

    sinks: list = []
    if config.console.enabled:
        sinks.append(ConsoleSink(config.console))
    if config.twitch.enabled:
        from .twitch.chat import TwitchChatSink

        if not config.twitch.token_file.is_file():
            log.warning("Twitch is enabled but not signed in: run python -m archipelogger --twitch-login")
        sinks.append(TwitchChatSink(config.twitch))
    if config.overlay.enabled:
        from .overlay.server import OverlaySink

        sinks.append(OverlaySink(config.overlay.filters, config.overlay.relay_chat, config.overlay.port))
    if not sinks:
        log.error("Every output is disabled in %s; nothing to do", args.config)
        return 2

    client = build_client(config, sinks)
    try:
        asyncio.run(run_with_sinks(client, sinks))
    except FatalConnectionError as exc:
        log.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


async def _twitch_login(config: Config) -> int:
    from .twitch.auth import TokenStore, TwitchAuthError, finish_device_flow, start_device_flow

    if not config.twitch.client_id:
        log.error("Set [sinks.twitch] client_id in the config first")
        return 2
    try:
        async with aiohttp.ClientSession() as http:
            device = await start_device_flow(http, config.twitch.client_id)
            print(f"\nOpen {device.verification_uri} and enter the code: {device.user_code}\n"
                  "Sign in with the account that should post the messages.\n", flush=True)
            webbrowser.open(device.verification_uri)
            token = await finish_device_flow(http, config.twitch.client_id, device)
    except TwitchAuthError as exc:
        log.error("%s", exc)
        return 1
    TokenStore(config.twitch.token_file).save(token)
    log.info("Signed in to Twitch as %s", token.login)
    return 0


async def _twitch_test(config: Config) -> int:
    from .twitch.auth import TokenStore, TwitchAuth, TwitchAuthError
    from .twitch.chat import TEST_MESSAGE, TwitchChatClient, TwitchError

    if not config.twitch.client_id or not config.twitch.channel:
        log.error("Set [sinks.twitch] client_id and channel in the config first")
        return 2
    chat = TwitchChatClient(config.twitch, TwitchAuth(TokenStore(config.twitch.token_file),
                                                      config.twitch.client_id))
    try:
        async with aiohttp.ClientSession() as http:
            ok = await chat.send(http, TEST_MESSAGE)
    except (TwitchAuthError, TwitchError) as exc:
        log.error("%s", exc)
        return 1
    log.info("Sent to #%s" if ok else "Twitch did not post the message to #%s (see above)",
             config.twitch.channel)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
