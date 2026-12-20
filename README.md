# archipelogger

Relays Archipelago multiworld events (items sent and received, hints, goals, chat) to
other places. It connects to the room as an extra text-only client on your slot, next to
your game client, so it needs no game, tracker or log files.

Outputs:
- **Window and console**: done
- **Twitch chat**: done, with `!commands` and Channel Points traps
- **OBS overlay**: done

## Windows app

Download `Archipelogger-<version>.exe` and run it. It is one file; nothing to install.
Settings, the item-name cache and the Twitch sign-in are kept in `%APPDATA%\archipelogger\`
(the Log tab shows the exact path). The exe is not code-signed, so Windows SmartScreen may
warn the first time: choose "More info", then "Run anyway".

## Build the exe

```sh
pip install -e ".[build]"
python packaging/build.py          # -> dist/Archipelogger-<version>.exe and its .sha256
```

`packaging/make_icon.py` redraws the icon in `archipelogger/assets/`.

## Setup from source

Requires Python 3.11+.

```sh
python -m venv .venv
.venv\Scripts\activate          # Windows; on macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
copy config.example.toml config.toml   # optional: the window creates it if missing
```

## Run

**Window:**

```sh
archipelogger-gui                       # or: python -m archipelogger --gui
```

Enter the server, slot and password and press Connect (or start it with `--connect` to
connect as soon as it opens, e.g. from a desktop shortcut). The **Feed** tab shows events as
they happen. The **Filters** tab changes what is shown, and the feed updates immediately;
the room's players are listed there once connected, so you can follow or mute them or
give them their own item types. The **Log** tab shows connection messages.

The window saves its settings to `config.toml` as you change them. It rewrites the file
without comments, so keep `config.example.toml` for reference.

**Terminal only:**

```sh
python -m archipelogger                 # uses ./config.toml
python -m archipelogger --config other.toml -v
```

It reconnects automatically if the server restarts. A wrong slot name or password stops
it with a message saying which.

## Twitch chat

1. Register an app at <https://dev.twitch.tv/console/apps/create>: any name, OAuth Redirect
   URL `http://localhost`, Category "Chat Bot", **Client Type "Public"**. Copy its Client ID.
2. In the window's **Twitch** tab, paste the Client ID, enter the channel to post in, press
   **Sign in…** and approve on Twitch with the account that should post. A separate bot
   account that is a moderator in your channel (`/mod botname`) works best.
3. Press **Send test message**, tick **Post events to Twitch chat**, and connect.

From a terminal instead: set `[sinks.twitch]` in `config.toml`, then
`python -m archipelogger --twitch-login` and `python -m archipelogger --twitch-test`.

Bursts are grouped, one message per kind: progression items in one
(`⭐ Alice sent Hookshot to Robin (Lost Woods) | ⭐ …`), filler in another, likewise traps, hints
and so on. A release or collect posts just one line, not every item it sends.
Chat can have its own filters (for example only progression items and goals), set on the
Twitch tab or under `[sinks.twitch.filters]`.

**Safeguards.** archipelogger only posts in the signed-in account's own channel or a channel
it moderates (checked with Twitch), so it can't be pointed at someone else's chat. Messages
are only game events, never free text: Archipelago chat is not posted unless you turn on
"Also post Archipelago chat" (`relay_chat`), because anyone in the multiworld could type
anything there. No message can start with `/` or `.`, so none can act as a chat command.

The sign-in is saved in `.twitch-token.json` next to `config.toml`. It is a password-like
secret: it is ignored by git; don't share it. It renews itself, but Twitch ends it after
30 days without use, so sign in again then.

## Chat commands

On the **Commands** tab, tick **Answer !commands in Twitch chat** and connect. Viewers can ask:

| Command | Answer |
|---|---|
| `!checks` | `Robin (Zelda): 142/380 locations checked (37%)` |
| `!hints` | Your open hints: items you still need, and where they are |
| `!goal` | Who has reached their goal, and who is still playing |
| `!players` | The room's players and their games |

Each command can be turned off or limited to mods, and has a cooldown; each viewer also
gets at most one answer every 15 seconds (mods and the streamer skip the cooldowns).
Answers are replies from the signed-in account, built only from the room's data: a
viewer's text is never repeated. Sign-ins from before this version need to sign in again
once, to give archipelogger permission to read chat.

## Channel Points traps

Viewers spend Channel Points to send a trap into a player's game. On the **Traps** tab:

1. Tick **Let viewers send traps with Channel Points**. This needs a Twitch Affiliate or
   Partner channel, signed in on the Twitch tab as the channel owner.
2. Enter the room's **admin password** (its `server_password`): traps are sent with the
   server's `/send` admin command. It is not a join password; players connect as usual.
   To give a room one:
   - **archipelago.gg**: fill in **Server Password** on the Generate page, or for a room
     that already exists, type `/option server_password YourPassword` in the command box
     on the room's page (in the browser you created the room with).
   - **Seeds generated locally** (hosted yourself or uploaded): set `server_password` under
     `server_options` in `host.yaml` before generating, or type the `/option` command above
     in the ArchipelagoServer console. A resumed game keeps the password saved with it.

   The password is saved in its own file, `.archipelago-admin`, not in `config.toml`.
3. Mark who can get traps (you are added when you turn traps on; ask others first), and
   connect. **Send a test trap** checks the admin password works, without Channel Points
   (it doesn't need Twitch set up).

archipelogger creates the reward ("Send an Archipelago trap", with the cost and cooldown you
set), pauses it while not connected to Archipelago, hides it from viewers when you turn
traps off (it comes back when you turn them on and connect), and refunds the points
whenever a trap can't be sent. The viewer types a player's name when redeeming, or `random`. The trap is
picked at random from that game's items with "Trap" in their name, or from the items you
choose with **Choose trap items…** (games without any can't get traps). The overlay and
Twitch chat show `💥 viewer sent Ice Trap to Robin with Channel Points`.

Good to know: everyone in the room sees each `/send` command in Archipelago chat; the
server allows one admin at a time, so archipelogger logs in again if someone else does;
and if archipelogger is closed abruptly, waiting redemptions are refunded at the next start.

## OBS overlay

In the window's **Overlay** tab, tick **Show events in an OBS overlay** and press **Copy**.
In OBS add a **Browser** source, paste the address, and set the size (600 x 800 is a good
start). OBS and archipelogger can be opened in any order: the address is a page saved next to
your settings (`overlay.html`), which waits for archipelogger. Events appear as cards that fade out; cards that involve you get an outline.

The Overlay tab sets the look (cards on screen, fade time, side, newest at top or bottom,
size, and dark, light or text-only style); the options are part of the address, so paste
it into OBS again after changing them. **Preview sample cards** opens the page with sample
events, handy for positioning the source before a game; **Send test event** shows one card.

The overlay runs while its box is ticked, even when not connected to a room, and only this
computer can open it (it listens on 127.0.0.1). Like Twitch, it can follow the Feed's
filters or have its own, and Archipelago chat is off unless you turn it on.

From a terminal: set `[sinks.overlay] enabled = true` and open `http://localhost:8765/`.

## Filters

`config.toml` controls which events are shown: event types, item categories (progression,
useful, filler, trap), whether to include items between other players, and per-player
`follow` / `mute` / overrides. Each output can layer its own filters on top. See
`config.example.toml` for every option.

## Tests

```sh
pytest
```

The tests include a fake Archipelago server that runs the real client end to end.
