# Changelog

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
