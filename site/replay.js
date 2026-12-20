/* Replays one real test chat ("book-tomorrow" in evals/results/latest.json), step by step. */
(() => {
  const steps = [
    ["chat", "me", "can i come tomorrow at 2pm for a checkup with dr hale? been there before"],
    ["act", "Checks the calendar", "Free times for a check-up with Dr. Hale on January 12"],
    ["chat", "", "Yes, 2:00 PM tomorrow (Tuesday, January 12) with Dr. Nora Hale is free for a check-up. Would you like me to book it? If so, please send your full name and phone number."],
    ["chat", "me", "Sam Pike, 512 555 0112"],
    ["chat", "", "Thanks, Sam. Here are the details: check-up (30 min, $75), Dr. Nora Hale, Tuesday, January 12 at 2:00 PM. Shall I book this? Please reply yes to confirm."],
    ["chat", "me", "Yes, please go ahead."],
    ["act", "Books the visit", "The time is locked, so nobody else can take it"],
    ["chat", "", "You're booked, Sam. Your check-up with Dr. Nora Hale is on Tuesday, January 12 at 2:00 PM. Your booking code is JCBCVT."],
    ["act", "Saves it in Google Calendar", "If Google is down, it tries again until it works"],
    ["act", "Sends it to n8n", "n8n adds a row to the Google Sheet"],
    ["own", "New booking JCBCVT", "Check-up for existing patients\nTuesday, January 12 at 2:00 pm with Dr. Nora Hale\nSam Pike, 512 555 0112"],
    ["act", "Sets a reminder", "24 hours before the visit, on the customer's own channel"],
  ];
  const root = document.querySelector("#replay"), bar = root.querySelector("input"), play = root.querySelector("button");
  const nodes = steps.map(([kind, a, b]) => {
    const e = document.createElement("div");
    if (kind === "chat") { e.className = "say " + a; e.textContent = b; }
    else { e.className = kind; const t = document.createElement("b"); t.textContent = a; e.append(t, b); e.style.whiteSpace = "pre-line"; }
    root.querySelector(`[data-pane=${kind}]`).append(e);
    return e;
  });
  bar.max = steps.length;
  let timer = null;
  const show = (n) => { bar.value = n; nodes.forEach((e, i) => e.classList.toggle("gone", i >= n)); };
  const stop = () => { clearInterval(timer); timer = null; play.textContent = +bar.value >= steps.length ? "Play again" : "Play"; };
  const start = () => {
    if (+bar.value >= steps.length) show(0);
    play.textContent = "Pause";
    timer = setInterval(() => { show(+bar.value + 1); if (+bar.value >= steps.length) stop(); }, 1700);
  };
  play.onclick = () => (timer ? stop() : start());
  bar.oninput = () => { stop(); show(+bar.value); };
  window.showStep = show;                       // used to record the video
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { show(steps.length); stop(); return; }
  show(1);
  new IntersectionObserver((seen, o) => { if (seen[0].isIntersecting) { o.disconnect(); if (!window.noAutoplay) start(); } }, { threshold: .4 }).observe(root.querySelector(".panes"));
})();
