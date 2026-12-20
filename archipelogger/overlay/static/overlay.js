// Archipelogger overlay: shows Archipelago events as cards, for an OBS Browser Source.
//
// Options go in the address, e.g. /?max=6&fade=15&align=left&newest=bottom&scale=1&theme=dark
//   max     cards on screen at once (1-30, default 6)
//   fade    seconds before a card fades out; 0 keeps cards until pushed out (default 15)
//   align   left | right (default left)
//   newest  bottom | top (default bottom)
//   scale   size multiplier, 0.5-3 (default 1)
//   theme   dark | light | clear (default dark; clear = text with a shadow, no card)
//   demo=1  show sample events, to position the source without a game running
//   debug=1 show the connection status on the page
//   port    where archipelogger listens, when this page is opened as a file (default 8765)
//
// Every name comes from players, so it is only ever inserted as text (never as HTML).
"use strict";

(function () {
  const params = new URLSearchParams(location.search);
  const num = (name, def, min, max) => {
    const v = parseFloat(params.get(name));
    return Number.isFinite(v) ? Math.min(max, Math.max(min, v)) : def;
  };
  const opts = {
    max: Math.round(num("max", 6, 1, 30)),
    fade: num("fade", 15, 0, 3600),
    align: params.get("align") === "right" ? "right" : "left",
    newest: params.get("newest") === "top" ? "top" : "bottom",
    scale: num("scale", 1, 0.5, 3),
    theme: ["light", "clear"].includes(params.get("theme")) ? params.get("theme") : "dark",
    demo: params.get("demo") === "1",
    debug: params.get("debug") === "1",
  };

  const body = document.body;
  body.classList.add("align-" + opts.align, "theme-" + opts.theme);
  if (opts.newest === "top") body.classList.add("newest-top");
  document.documentElement.style.setProperty("--scale", String(opts.scale));
  const feed = document.getElementById("feed");
  const status = document.getElementById("status");

  // ---- rendering ---------------------------------------------------------------

  function span(cls, text) {
    const el = document.createElement("span");
    el.className = cls;
    el.textContent = text == null ? "?" : String(text);
    return el;
  }

  function line(parts) {
    const el = document.createElement("span");
    el.className = "line";
    for (const part of parts) {
      el.append(typeof part === "string" ? document.createTextNode(part) : part);
    }
    return el;
  }

  function content(ev) {
    const name = (n) => span("name", n);
    const item = () => span("item", ev.item);
    switch (ev.kind) {
      case "item":
        return {
          main: ev.self_find
            ? line([name(ev.sender), " found their ", item()])
            : line([name(ev.sender), " sent ", item(), " to ", name(ev.receiver)]),
          where: ev.location,
        };
      case "hint":
        return {
          main: line(["Hint: ", name(ev.receiver), "’s ", item()]),
          where: `${ev.location} in ${ev.sender}’s world${ev.hint_found ? " (found)" : ""}`,
        };
      case "goal": return { main: line([name(ev.sender), " completed their goal!"]) };
      case "release": return { main: line([name(ev.sender), " released their remaining items"]) };
      case "collect": return { main: line([name(ev.sender), " collected their remaining items"]) };
      case "join": return { main: line([name(ev.sender), " joined"]) };
      case "part": return { main: line([name(ev.sender), " left"]) };
      case "chat": return { main: line([name(ev.sender), ": ", ev.message || ""]) };
      case "server_chat": return { main: line(["[Server] ", ev.message || ""]) };
      default: return { main: line([ev.text || ""]) };
    }
  }

  function cardClass(ev) {
    if (ev.kind === "item") return ev.category || "filler";
    if (ev.kind === "hint" || ev.kind === "goal") return ev.kind;
    return "plain";
  }

  function remove(card) {
    if (card.classList.contains("leaving")) return;
    card.classList.add("leaving");
    setTimeout(() => card.remove(), 650);
  }

  function show(ev, { fresh = true, ageMs = 0 } = {}) {
    const card = document.createElement("div");
    card.className = "card " + cardClass(ev) + (ev.me ? " me" : "") + (fresh ? " fresh" : "");
    if (ev.emoji) card.append(span("emoji", ev.emoji));
    const box = document.createElement("div");
    box.className = "body";
    const { main, where } = content(ev);
    box.append(main);
    if (where) box.append(span("where", where));
    card.append(box);

    if (opts.newest === "top") feed.prepend(card); else feed.append(card);
    const live = [...feed.querySelectorAll(".card:not(.leaving)")];
    const excess = live.length - opts.max;
    if (excess > 0) {
      const oldest = opts.newest === "top" ? live.slice(-excess) : live.slice(0, excess);
      oldest.forEach(remove);
    }
    if (opts.fade > 0) setTimeout(() => remove(card), Math.max(500, opts.fade * 1000 - ageMs));
  }

  // ---- connection --------------------------------------------------------------

  function setStatus(text) {
    if (!opts.debug) return;
    status.hidden = !text;
    status.textContent = text || "";
  }

  // Opened as a file (what OBS uses), the page loads even while archipelogger is closed,
  // and keeps trying until it is there.
  const host = location.protocol === "file:"
    ? "127.0.0.1:" + Math.round(num("port", 8765, 1024, 65535)) : location.host;
  let delay = 1000;
  function connect() {
    const ws = new WebSocket("ws://" + host + "/ws");
    ws.onopen = () => { delay = 1000; setStatus(""); };
    ws.onmessage = (msg) => {
      let data;
      try { data = JSON.parse(msg.data); } catch (e) { return; }
      if (data.type === "event" && data.event) {
        show(data.event);
      } else if (data.type === "recent" && Array.isArray(data.events)) {
        // After a reload (or OBS reopening), show what is still within the fade time.
        const now = Date.now();
        for (const ev of data.events.slice(-opts.max)) {
          const age = now - (ev.time || now);
          if (opts.fade === 0 || age < opts.fade * 1000) show(ev, { fresh: false, ageMs: age });
        }
      }
    };
    ws.onclose = () => {
      setStatus("Archipelogger: reconnecting…");
      setTimeout(connect, delay);
      delay = Math.min(delay * 2, 3000);
    };
  }

  // ---- demo -------------------------------------------------------------------------

  const DEMO = [
    { kind: "item", category: "progression", emoji: "⭐", sender: "Dana", receiver: "Robin",
      item: "Firefighter Costume", location: "Catacombs - Item #5", me: true },
    { kind: "item", category: "useful", emoji: "🔷", sender: "Robin", receiver: "Sam",
      item: "Special Stock (Jedah)", location: "Snowy Valley (5-1) – Treasure Box", me: true },
    { kind: "item", category: "trap", emoji: "💥", sender: "Kai", receiver: "Robin",
      item: "Ice Trap", location: "Any 1P Trophy - Warp Star", me: true },
    { kind: "hint", category: "progression", emoji: "💡", sender: "Sam", receiver: "Robin",
      item: "Magic Turban", location: "Clear with Q-Bee", hint_found: false, me: true },
    { kind: "item", category: "filler", emoji: "📦", sender: "Dana", receiver: "Dana",
      item: "Penny", location: "Basement 1 - Item #2", self_find: true },
    { kind: "goal", emoji: "🏁", sender: "Kai" },
  ];

  if (opts.demo) {
    let i = 0;
    const next = () => { show(DEMO[i % DEMO.length]); i += 1; };
    next();
    setInterval(next, 1800);
  } else {
    connect();
  }
})();
