"""The Stats page of the workout editor: its CSS and its JavaScript.

:mod:`.editor_page` puts both into the one page it serves, so the JavaScript
here uses that script's helpers (``h``, ``readBody``, ``logNoteLine``) and state. The
numbers come from ``GET /api/stats`` (:mod:`.stats`), read again each time the
page is shown. The page only shows: it has no field, no disk and nothing to save.
"""

STATS_CSS = r"""
  /* ---- Stats: behind the round graph button, left of «?» ---- */
  button.stats { border-radius: 50%; width: 2rem; height: 2rem; padding: 0; color: var(--dim); background: none; }
  button.stats:hover { color: var(--text); }
  button.stats.on { color: var(--text); border-color: var(--accent); }
  .bars { display: inline-flex; align-items: flex-end; gap: 2px; height: 0.85rem; vertical-align: middle; }
  .bars i { width: 3px; background: currentColor; }
  .bars i:nth-child(1) { height: 45%; }
  .bars i:nth-child(2) { height: 100%; }
  .bars i:nth-child(3) { height: 70%; }
  .card.stats-page { max-width: 44rem; }
  .stats-page h2 { margin: 0 0 0.8rem; font-size: 1.25rem; }
  .stats-page #per-week { font-size: 1.15rem; margin: 0 0 0.3rem; }
  .stats-page p { line-height: 1.45; }
  .stats-page a { color: #ff9a90; text-decoration: none; }
  .stats-page a:hover { text-decoration: underline; }
  #stats-body { overflow-x: auto; }  /* a narrow window scrolls the table, not the page */
  .stats-page .small, .stats-page .per-week { font-size: 0.85rem; color: var(--dim); }
  table.days { border-collapse: separate; border-spacing: 0.25rem; margin: 1.1rem 0; }
  table.days th { font-weight: normal; font-size: 0.8rem; color: var(--dim); padding: 0.2rem 0.5rem; white-space: nowrap; }
  table.days tbody th { text-align: left; padding-left: 0; }
  table.days td { text-align: center; padding: 0.35rem 0; min-width: 3.2rem; border: 1px solid var(--line); border-radius: 4px; color: var(--dim); white-space: nowrap; }
  table.days td.outside { border-color: transparent; }
  /* A trained day has a mark too, so it never rests on the colour alone. */
  table.days td.trained { color: var(--own); background: var(--own-bg); border-color: var(--own-border); font-weight: bold; }
  table.days td.today { outline: 2px solid var(--dim); outline-offset: 1px; }
  table.days td.sum { border-color: transparent; color: var(--text); }
  .for-reader { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
"""

STATS_JS = r"""
// =====================================================================
// Stats: the days you trained in the last 28, the sessions of each week, and
// how often you train. Read from the training log, and nothing is changed.
// =====================================================================
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const times = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
function statsButton() {
  return h("button", { id: "stats", class: "stats" + (editPage === "stats" ? " on" : ""), "aria-label": "Stats", "aria-pressed": editPage === "stats" ? "true" : "false",
    title: "Stats: the days you trained, and how often you train",
    onclick: () => { editPage = editPage === "stats" ? "workout" : "stats"; render(); $("#stats").focus(); } },
    h("span", { class: "bars", "aria-hidden": "true" }, h("i"), h("i"), h("i")));
}
function renderStats(main) {
  main._class = "stats-page";
  main._disk = true;  // nothing here is saved
  const box = h("div", { id: "stats-body" }, h("p", { class: "small" }, "Reading the training log…"));
  // For a screen reader: empty until the numbers are there, then the first
  // sentence only.
  const status = h("div", { id: "stats-status", class: "for-reader", role: "status" });
  main.append(h("h2", {}, "Stats"), status, box);
  loadStats(box, status);
}
async function loadStats(box, status) {
  const show = (kids) => { box.replaceChildren(...kids); status.textContent = kids[0].textContent; };
  let res, body;
  try {
    res = await fetch("/api/stats", { cache: "no-store" });
    body = await readBody(res);
  } catch {
    show([h("p", {}, "The stats could not be read. The editor does not answer. It may have been closed: start it again.")]);
    return;
  }
  if (!res.ok || !body.json) {
    show([h("p", {}, `The stats could not be read. The editor answered ${res.status}.`)]);
    return;
  }
  // The Frequency column counts with the same number as this page.
  perWeek = body.json.sessions_per_week;
  sessionsCounted = body.json.sessions_counted;
  show(statsContent(body.json).filter(Boolean));
}
function statsContent(stats) {
  // Per session, a stretch's chance does not use how often you train.
  const weekly = stretchUnit() === "week";
  const assumed = weekly ? ", so 1 session a week is assumed" : "";
  const note = logNoteLine();
  const says = (text, more) => [h("p", { id: "per-week" }, text), more ? h("p", { class: "small" }, more) : null, note];
  if (stats.state === "none") return says(`There is no training log yet${assumed}.`, "Your first session makes it.");
  if (stats.state === "unreadable") return says(`The training log could not be read${assumed}.`, `Nothing in it was changed. The reason: ${stats.problem}`);
  if (stats.state === "empty") return says(`There are no sessions in the training log yet${assumed}.`);
  if (stats.sessions_counted === 0) return [...says(`No sessions in the last 28 days${assumed}.`), historyLink()];
  // The program never counts with less than 1 a week.
  const n = Number(stats.sessions_per_week.toFixed(1)), least = stats.sessions_per_week <= 1;
  const often = least ? "once a week or less" : n === 1 ? "about once a week" : `about ${n} times a week`;
  const when = stats.log_from ? `since ${dayName(stats.log_from)}` : "last 28 days";
  return [
    h("p", { id: "per-week" }, `You train ${often} (${when}).`),
    weekly ? h("p", { class: "small" }, "How often each stretch comes is worked out from this number", least ? ", and never from less than 1 a week." : ".") : null,
    note,
    h("p", { id: "days-trained" }, `${times(stats.sessions_counted, "session")} on ${times(stats.days_trained, "day")}:`),
    daysTable(stats.weeks, when),
    h("p", { class: "small" }, "A session counts when you finished at least one exercise in it. Sessions that start less than 3 hours apart count as one. In a new log, the days since your first session are counted, and at least 7."),
    historyLink(),
  ];
}
// Every session in the log, also those before the 28 days (history_page.py).
const historyLink = () => h("p", {}, h("a", { id: "history-link", href: "/history" }, "Training history"));
function daysTable(weeks, when) {
  const head = (text) => h("th", { scope: "col" }, text);
  return h("table", { class: "days", "aria-label": `The days you trained (${when})` },
    h("thead", {}, h("tr", {}, ["Week of", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Sessions"].map(head))),
    h("tbody", {}, weeks.map((week) => h("tr", {},
      h("th", { scope: "row" }, dayName(week.days[0].date)),
      week.days.map(dayCell),
      h("td", { class: "sum" }, week.sessions)))));
}
// The date as the server wrote it: no Date object, so no time zone.
function dayName(date) {
  const [, month, day] = date.split("-").map(Number);
  return `${day} ${MONTHS[month - 1]}`;
}
function dayCell(day) {
  if (!day.inside) return h("td", { class: "outside" });
  const trained = day.sessions > 0;
  return h("td", { class: [trained ? "trained" : "", day.today ? "today" : ""].join(" ").trim() || null, title: day.today ? "Today" : null },
    Number(day.date.slice(8)),
    trained ? h("span", { "aria-hidden": "true" }, day.sessions === 1 ? " ✓" : ` ✓${day.sessions}`) : null,
    trained || day.today ? h("span", { class: "for-reader" }, trained ? `, ${times(day.sessions, "session")}` : "", day.today ? ", today" : "") : null);
}
"""
