/* The owner's panel. On demo.html it is read-only and shows fictional sample data. */
(() => {
  "use strict";
  const demo = document.body.dataset.demo === "true";
  const snapshot = document.body.dataset.snapshot;          // a JSON file, for a page with no server
  const base = demo ? "demo/api/" : "/admin/api/";
  const app = document.getElementById("app");
  const CHANNEL = { web: "Website", whatsapp: "WhatsApp", telegram: "Telegram", voice: "Phone call" };
  let token = demo ? "" : sessionStorage.getItem("panel-token") || "";
  let data = null, tab = "chats", current = null, saved = null;

  // Text from customers is only ever added as text, never as HTML.
  const h = (tag, props = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) k in e && k !== "list" ? (e[k] = v) : e.setAttribute(k, v);
    e.append(...kids.filter((x) => x != null));
    return e;
  };
  const when = (ts) => new Date(ts * 1000).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

  async function api(path, body) {
    if (snapshot) {
      saved = saved || await (await fetch(snapshot)).json();
      return path.startsWith("messages") ? saved.messages[current] || [] : saved.overview;
    }
    const r = await fetch(base + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { ...(token && { Authorization: "Bearer " + token }), ...(body && { "Content-Type": "application/json" }) },
      body: body ? JSON.stringify(body) : undefined,
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(d.detail || "The server did not answer"), { status: r.status });
    return d;
  }

  function numbers(s) {
    const items = [[s.conversations, "conversations"], [s.booked, "led to a booking"],
      [Math.round(s.conversion * 100) + "%", "chat to booking"], [s.handoffs, "passed to the team"]];
    if (s.avg_reply_ms) items.push([(s.avg_reply_ms / 1000).toFixed(1) + " s", "average answer time"]);
    return h("section", { className: "numbers" }, ...items.map(([n, label]) => h("div", {}, h("b", {}, String(n)), label)));
  }

  function charts(s) {
    const days = [...Array(s.days)].map((_, i) => new Date(Date.now() - (s.days - 1 - i) * 864e5).toISOString().slice(0, 10));
    const max = Math.max(1, ...Object.values(s.per_day));
    const bars = days.map((d) => {
      const n = s.per_day[d] || 0;
      const bar = h("i", { title: `${d}: ${n}`, className: n ? "" : "zero" });
      bar.style.height = (n / max) * 100 + "%";
      return bar;
    });
    const most = Math.max(1, ...s.topics.map((t) => t.n));
    const label = (d) => new Date(d + "T12:00").toLocaleDateString("en-US", { month: "short", day: "numeric" });
    return h("section", { className: "charts" },
      h("div", {}, h("h2", {}, "Conversations per day"),
        h("div", { className: "days", role: "img", ariaLabel: `${s.conversations} conversations in ${s.days} days` }, ...bars),
        h("div", { className: "axis" }, h("span", {}, label(days[0])), h("span", {}, label(days.at(-1))))),
      h("div", {}, h("h2", {}, "What people ask about"), ...s.topics.map((t) => {
        const bar = h("u"); bar.style.width = (t.n / most) * 100 + "%";
        return h("div", { className: "topic" + (t.answered < t.n ? " gap" : "") }, h("span", { title: t.topic }, t.topic), bar, h("span", {}, String(t.n)));
      }), s.topics.some((t) => t.answered < t.n) && h("p", { className: "soft" }, "Orange: the assistant had no answer. Add one to the knowledge base.") || null));
  }

  function list() {
    if (tab === "visits") {
      return data.appointments.filter((a) => a.status === "booked").map((a) => h("div", { className: "row" },
        h("span", { className: "tag" }, a.ref), h("b", {}, a.when), h("span", {}, `${a.service} with ${a.provider}`),
        h("span", {}, `${a.name}, ${a.phone}`)));
    }
    return data.conversations.map((c) => {
      const row = h("button", { className: "row", type: "button", onclick: () => openChat(c.id) },
        c.mode === "human" ? h("span", { className: "tag wait" }, "Waiting for team") : c.booked ? h("span", { className: "tag" }, "Booked") : null,
        h("b", {}, c.name || "New visitor"), h("span", {}, `${CHANNEL[c.channel] || c.channel}, ${when(c.last_at)}`),
        c.interest ? h("span", {}, c.interest) : null);
      row.setAttribute("aria-current", c.id === current);
      return row;
    });
  }

  async function openChat(id) {
    current = id;
    const box = app.querySelector(".chat"), conv = data.conversations.find((c) => c.id === id);
    const msgs = await api("messages?conversation=" + encodeURIComponent(id));
    if (current !== id) return;
    const who = { customer: conv.name || "Visitor", assistant: "Assistant", staff: "Team" };
    box.replaceChildren(...msgs.map((m) => h("div", { className: "msg " + m.role }, h("small", {}, who[m.role]), m.text)));
    if (!demo) {
      const text = h("textarea", { placeholder: "Reply to the customer", ariaLabel: "Reply to the customer" });
      const act = (fn) => async () => { try { await fn(); await refresh(); } catch (e) { alert(e.message); } };
      const q = "?conversation=" + encodeURIComponent(id);
      box.append(h("div", { className: "answer" }, text,
        h("button", { className: "button", type: "button", onclick: act(() => text.value.trim() && api("reply" + q, { text: text.value.trim() })) }, "Send"),
        conv.mode === "human" ? h("button", { className: "button plain", type: "button", onclick: act(() => api("release" + q, {})) }, "Hand back to AI") : null));
    }
    box.scrollTop = box.scrollHeight;
    app.querySelector(".list").replaceChildren(...list());
  }

  function render() {
    const tabs = [["chats", "Conversations"], ["visits", "Upcoming visits"]].map(([id, label]) => {
      const b = h("button", { type: "button", role: "tab", onclick: () => { tab = id; render(); } }, label);
      b.setAttribute("aria-selected", tab === id);
      return b;
    });
    app.replaceChildren(...[
      demo && h("p", { className: "sample" }, "Sample data. Every person, number and chat on this page is fictional."),
      data.undelivered_events ? h("p", { className: "alarm" }, `${data.undelivered_events} events could not be delivered to n8n or Google Calendar. Check that both are connected.`) : null,
      h("div", { className: "top" }, h("h1", {}, data.business), h("p", { className: "soft" }, `Last ${data.stats.days} days` +
        (data.ai_cost_today_usd != null ? `. AI cost today $${data.ai_cost_today_usd.toFixed(3)} of $${data.daily_budget_usd}` : ""))),
      numbers(data.stats), charts(data.stats),
      h("section", { className: "work" }, h("div", { className: "side" }, h("div", { className: "tabs", role: "tablist" }, ...tabs),
        h("div", { className: "list" }, ...list())), h("div", { className: "chat" }, h("p", { className: "soft" }, "Choose a conversation to read it."))),
    ].filter(Boolean));
    const pick = current || (data.conversations.find((c) => c.booked) || data.conversations[0])?.id;
    if (pick && tab === "chats") openChat(pick);
  }

  async function refresh() {
    const login = document.getElementById("login");
    try {
      data = await api("overview");
      if (login) login.hidden = true;
      render();
    } catch (e) {
      if (!login || (e.status !== 401 && e.status !== 404)) { app.replaceChildren(h("p", { className: "alarm" }, e.message)); return; }
      login.hidden = false;
      login.querySelector("[role=alert]").textContent = token || e.status === 404 ? e.message : "";
      login.onsubmit = (ev) => {
        ev.preventDefault();
        token = login.querySelector("input").value;
        sessionStorage.setItem("panel-token", token);
        refresh();
      };
    }
  }
  refresh();
})();
