# Changelog

## 0.4.0rc4

- The overlay works when OBS is opened before archipelogger. Copy the new address from the
  Overlay tab into the OBS Browser source once; the old address still needs archipelogger
  to be running first.

## 0.4.0rc3

- A release or collect shows one line ("X released their remaining items") instead of
  one line per item, which could be hundreds in chat, the overlay and the feed.
- Twitch chat posts each kind of event in its own message when several arrive together:
  progression items in one, useful in another, filler, traps, hints and other events each in
  their own, in the order they first came up.

## 0.4.0rc2

- Corrected the admin password help (Traps tab, README): rooms on archipelago.gg can have
  one, set with Server Password when generating or `/option server_password` on the room page.

## 0.4.0rc1: chat commands and Channel Points traps

- **Chat commands**: `!checks`, `!hints`, `!goal` and `!players`, answered as
  replies. Each can be turned off, limited to mods, and has a cooldown, plus a per-viewer
  cooldown. Answers never repeat viewer text. New Commands tab.
- **Channel Points traps**: viewers redeem a reward to send a trap item into the game of a
  player who agreed to it, through the Archipelago server's `/send` admin command.
  archipelogger creates the reward, pauses it while offline, hides it when traps are turned
  off, and refunds points whenever a trap can't be sent. Trap items are found automatically per game or chosen by hand. New
  Traps tab with a test button. Needs an Affiliate/Partner channel and a room with an admin
  password (`server_password`; archipelago.gg rooms can have one too).
- New Twitch permissions (read chat, manage rewards): sign in again once to use the above;
  posting keeps working with an older sign-in.
- Messages posted by archipelogger never start with "!", so they can't trigger chat bots.
- Your own `!admin` commands are no longer shown as chat in the feed.

## 0.3.0rc1: OBS overlay and Twitch safeguards

- **OBS overlay**: a local page (Browser source) showing events as animated cards, with
  options for the number of cards, fade time, side, order, size and style, and a demo mode.
  Its own Overlay tab in the window.
- **Twitch safeguards**: posts only in the signed-in account's own channel or a channel it
  moderates (checked with Twitch; existing sign-ins must sign in again once for the new
  permission). Archipelago chat is no longer posted unless "Also post Archipelago chat" is
  on. No message can start with "/" or ".". `--twitch-test` sends only its fixed message.
  The moderator checkbox is gone: moderator limits are used since posting requires it.
- Filler items use 📦 instead of a dot.
- The window opens a little taller.
- `--connect` connects as soon as the window opens.

Known limitations:
- Twitch posting is tested against a fake Twitch API built from Twitch's documentation,
  not yet against real Twitch chat.
- The exe is not code-signed, so Windows SmartScreen may warn on first launch
  ("More info" → "Run anyway").

## 0.2.0rc1: first release candidate

Archipelogger relays Archipelago multiworld events (items sent and received, hints, goals,
chat) to a desktop window and to Twitch chat. It joins the room as an extra text-only
client on your slot, next to your game client.

- **Window**: connection bar, live color-coded feed, filters that re-filter the feed as you
  change them, per-player follow/mute/item types from the room's player list, and a log.
- **Twitch chat**: sign in on Twitch with a code (no app secret), test message, own
  filters for chat. Bursts are grouped into one message and big releases summarized as
  "(+N more)", within Twitch's rate limits for regular and moderator accounts.
- **Windows app**: a single `Archipelogger-0.2.0rc1.exe`. Settings are kept in
  `%APPDATA%\archipelogger\`.
- Terminal mode (`python -m archipelogger`) with `--twitch-login` and `--twitch-test`.

Known limitations:
- Not yet used in a real multiworld session or with real Twitch: tested against fake
  Archipelago and Twitch servers.
- The exe is not code-signed, so Windows SmartScreen may warn on first launch
  ("More info" → "Run anyway").
- No OBS overlay yet (planned).
