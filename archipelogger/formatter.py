"""Plain-text wording for events, shared by every output."""

from __future__ import annotations

from .events import Event, EventKind

# Most important category first; used for icons and colors.
CATEGORY_ORDER = ("trap", "progression", "useful", "filler")


def primary_category(event: Event) -> str:
    cats = event.categories
    return next(c for c in CATEGORY_ORDER if c in cats)


def format_event(event: Event) -> str:
    s = event.sender.name if event.sender else "?"
    r = event.receiver.name if event.receiver else "?"
    k = event.kind

    if k == EventKind.ITEM:
        if event.redeemed_by:
            return f"{event.redeemed_by} sent {event.item} to {r} with Channel Points"
        if event.is_self_find:
            return f"{s} found their {event.item} ({event.location})"
        return f"{s} sent {event.item} to {r} ({event.location})"
    if k == EventKind.HINT:
        status = "found" if event.hint_found else "not found yet"
        return f"Hint: {r}'s {event.item} is at {event.location} in {s}'s world ({status})"
    if k == EventKind.GOAL:
        return f"{s} has completed their goal!"
    if k == EventKind.RELEASE:
        return f"{s} released their remaining items"
    if k == EventKind.COLLECT:
        return f"{s} collected their remaining items"
    if k == EventKind.JOIN:
        return f"{s} joined"
    if k == EventKind.PART:
        return f"{s} left"
    if k == EventKind.CHAT:
        return f"{s}: {event.message}"
    if k == EventKind.SERVER_CHAT:
        return f"[Server] {event.message}"
    return event.text


ITEM_EMOJI = {"progression": "⭐", "useful": "🔷", "filler": "📦", "trap": "💥"}
KIND_EMOJI = {
    EventKind.HINT: "💡", EventKind.GOAL: "🏁", EventKind.RELEASE: "📤", EventKind.COLLECT: "📥",
    EventKind.JOIN: "👋", EventKind.PART: "👋", EventKind.CHAT: "💬", EventKind.SERVER_CHAT: "📢",
    EventKind.COUNTDOWN: "⏱️",
}


def emoji_for(event: Event) -> str:
    if event.kind == EventKind.ITEM:
        return ITEM_EMOJI[primary_category(event)]
    return KIND_EMOJI.get(event.kind, "🏝️")
