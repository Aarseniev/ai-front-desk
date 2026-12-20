/*
 * Front desk chat widget. One line on any website:
 *   <script src="https://YOUR-SERVER/widget.js" defer></script>
 * Options: data-accent="#0f5c63"  data-open="true"  data-target="#id" (show inside an element)
 * Add the website's address to CORS_ORIGINS on the server.
 */
(() => {
  "use strict";
  const script = document.currentScript;
  const API = (script.dataset.api || new URL(script.src).origin).replace(/\/$/, "");
  const ACCENT = script.dataset.accent || "#0f5c63";
  const KEY = "front-desk-session";
  const target = script.dataset.target && document.querySelector(script.dataset.target);

  const host = document.createElement("div");
  (target || document.body).append(host);
  const root = host.attachShadow({ mode: "open" });       // the site's CSS cannot break the chat
  root.innerHTML = `
  <style>
    :host { all: initial; ${target ? "display:block;height:100%" : ""} }
    * { box-sizing: border-box; font: 15px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; }
    button { cursor: pointer; border: 0; background: none; color: inherit; }
    :focus-visible { outline: 3px solid #f2a65a; outline-offset: 2px; }
    .launch { position: fixed; right: 20px; bottom: 20px; z-index: 2147483000; background: ${ACCENT};
      color: #fff; padding: 14px 20px; border-radius: 12px; font-weight: 600;
      box-shadow: 0 8px 24px rgba(10,30,40,.28); }
    .panel { display: none; flex-direction: column; overflow: hidden; background: #fff; color: #16272d; }
    .panel.open { display: flex; }
    .float { position: fixed; right: 20px; bottom: 20px; z-index: 2147483001; width: 384px; height: 600px;
      max-height: calc(100dvh - 40px); border-radius: 14px; box-shadow: 0 18px 60px rgba(10,30,40,.3); }
    .inline { height: 100%; }
    header { background: ${ACCENT}; color: #fff; padding: 14px 16px; display: flex; gap: 8px; align-items: center; }
    header div { flex: 1; min-width: 0; }
    header b { display: block; font-weight: 650; }
    header small { font-size: 13px; opacity: .9; }
    header button { padding: 8px 10px; border-radius: 8px; background: rgba(255,255,255,.16); font-size: 14px; }
    .log { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 10px; background: #f3f7f7; }
    .msg { max-width: 84%; padding: 9px 13px; border-radius: 12px; white-space: pre-wrap; overflow-wrap: anywhere; }
    .bot { align-self: flex-start; background: #fff; border: 1px solid #dbe6e6; }
    .me { align-self: flex-end; background: ${ACCENT}; color: #fff; }
    .staff { align-self: flex-start; background: #fff3e2; border: 1px solid #f0d6ad; }
    .who { display: block; font-size: 12px; font-weight: 600; color: #7a4d0b; }
    .note { align-self: center; font-size: 13px; color: #53676d; text-align: center; }
    .card { align-self: stretch; background: #fff; border: 1px solid #dbe6e6; border-left: 4px solid ${ACCENT};
      border-radius: 10px; padding: 12px 14px; }
    .card b { font-weight: 650; display: block; }
    .card span { display: block; color: #3d5258; font-size: 14px; }
    .chips { display: flex; flex-wrap: wrap; gap: 8px; padding: 0 16px 12px; background: #f3f7f7; }
    .chips button { border: 1px solid #b9cdce; background: #fff; border-radius: 8px; padding: 7px 11px; font-size: 14px; color: #16444a; }
    form { display: flex; border-top: 1px solid #dbe6e6; background: #fff; }
    input { flex: 1; min-width: 0; border: 0; padding: 15px 16px; font-size: 16px; outline-offset: -3px; color: inherit; background: none; }
    form button { padding: 0 18px; font-weight: 650; color: ${ACCENT}; }
    form button:disabled { opacity: .45; }
    @media (max-width: 480px) { .float { inset: 0; width: 100%; height: 100dvh; max-height: none; border-radius: 0; } }
  </style>
  <button class="launch" type="button">Chat with us</button>
  <section class="panel ${target ? "inline" : "float"}" role="dialog" aria-label="Chat with the front desk">
    <header><div><b>Front desk</b><small>AI assistant, answers right away</small></div>
      <button class="call" type="button" hidden>Talk</button>
      <button class="close" type="button" aria-label="Close chat" ${target ? "hidden" : ""}>✕</button></header>
    <div class="log" aria-live="polite"></div>
    <div class="chips"></div>
    <form><input aria-label="Your message" placeholder="Type your question" maxlength="1000" autocomplete="off">
      <button>Send</button></form>
  </section>`;

  const $ = (q) => root.querySelector(q);
  const panel = $(".panel"), log = $(".log"), chips = $(".chips"), input = $("input"), sendBtn = $("form button");
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const show = (node) => { log.append(node); log.scrollTop = log.scrollHeight; return node; };
  const memory = {
    get: () => { try { return localStorage.getItem(KEY); } catch { return null; } },
    set: (v) => { try { localStorage.setItem(KEY, v); } catch { /* private mode */ } },
  };
  let session = memory.get(), lastId = 0, busy = false, poll = null, info = null, call = null;

  function staffMessage(text) {
    const m = el("div", "msg staff", text);
    m.prepend(el("span", "who", "From the team"));
    show(m);
  }

  function booking(b) {
    const c = el("div", "card");
    c.append(el("b", "", b.status === "cancelled" ? "Visit cancelled" : "Visit booked"),
      el("span", "", b.service), el("span", "", b.when), el("span", "", "With " + b.provider),
      el("span", "", "Booking code " + b.ref));
    show(c);
  }

  async function checkStaff() {
    try {
      const r = await fetch(`${API}/api/messages?session_id=${session}&after=${lastId}`);
      if (!r.ok) return;
      const d = await r.json();
      for (const m of d.messages) { staffMessage(m.text); lastId = Math.max(lastId, m.id); }
      if (d.mode === "ai") { clearInterval(poll); poll = null; show(el("div", "note", "The assistant is back in this chat")); }
    } catch { /* offline: try again on the next tick */ }
  }

  async function send(text) {
    if (!text || busy) return;
    busy = sendBtn.disabled = true;
    chips.replaceChildren();
    show(el("div", "msg me", text));
    const typing = show(el("div", "note", "Typing…"));
    try {
      const r = await fetch(API + "/api/chat", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: session, message: text }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Something went wrong. Please try again.");
      session = d.session_id; memory.set(session);
      lastId = Math.max(lastId, d.last_id);
      show(el("div", "msg bot", d.reply));
      if (d.booking) booking(d.booking);
      if (d.handoff && !poll) poll = setInterval(checkStaff, 4000);
    } catch (e) {
      show(el("div", "msg bot", e instanceof TypeError
        ? "I can't reach the front desk right now. Please check your connection and try again." : e.message));
    } finally {
      typing.remove();
      busy = sendBtn.disabled = false;
    }
  }

  async function talk() {
    const button = $(".call");
    if (call) { call.stopCall(); return; }
    button.disabled = true;
    const status = show(el("div", "note", "Connecting the call. Please allow the microphone."));
    let timer;
    const ended = (why) => {
      clearTimeout(timer); call = null; button.disabled = false; button.textContent = "Talk"; status.textContent = why;
    };
    try {
      const r = await fetch(API + "/api/voice/call", { method: "POST" });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail);
      const { RetellWebClient } = await import("https://esm.sh/retell-client-js-sdk@3");
      call = new RetellWebClient();
      call.on("call_started", () => { status.textContent = "You are on a call with the assistant"; });
      call.on("call_ended", () => ended("Call ended"));
      call.on("error", () => { call?.stopCall(); ended("The call was interrupted"); });
      await call.startCall({ callId: d.call_id, accessToken: d.access_token, transport: d.transport, iceServers: d.ice_servers });
      button.disabled = false; button.textContent = "End call";
      timer = setTimeout(() => call?.stopCall(), (d.max_seconds + 20) * 1000);
    } catch (e) {
      ended(e.message || "The call could not start");
    }
  }

  async function open() {
    panel.classList.add("open");
    $(".launch").style.display = "none";
    if (!target) input.focus();
    if (info) return;
    info = {};
    show(el("div", "msg bot", "Hi! I can answer questions and book, move or cancel a visit. What can I do for you?"));
    for (const q of ["I'd like to book a cleaning", "Do you take my insurance?", "How much is whitening?"]) {
      const b = el("button", "", q);
      b.type = "button";
      b.onclick = () => send(q);
      chips.append(b);
    }
    try {
      info = await (await fetch(API + "/api/config")).json();
      $("header b").textContent = info.name;
      $(".call").hidden = !info.voice;
    } catch { info = null; }
  }

  $(".launch").onclick = open;
  $(".close").onclick = () => { panel.classList.remove("open"); $(".launch").style.display = ""; $(".launch").focus(); };
  $(".call").onclick = talk;
  panel.addEventListener("keydown", (e) => { if (e.key === "Escape" && !target) $(".close").click(); });
  $("form").onsubmit = (e) => { e.preventDefault(); const t = input.value.trim(); if (!busy) { input.value = ""; send(t); } };
  if (target || script.dataset.open === "true") open();
})();
