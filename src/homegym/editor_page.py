"""The workout editor page: one HTML document with its CSS and JS inline.

The editor server (``edit.py``) serves this page at ``GET /`` and the workout
file behind it at ``/api/doc``. The page reads the whole schema 4 document
(``store.py``), lets you change it in the browser, and sends the whole
document back with ``PUT /api/doc`` when you press Save. The server checks it
and writes it; the page never writes anything itself.

Like the session view (``webview.py``) the page is plain HTML, CSS and
JavaScript, with no framework and nothing fetched from outside: the only
requests it makes are to its own server, under ``/api/``. It makes no sound
itself (the voice check is spoken by the server, on a press of «Hear it») and
keeps nothing in the browser's storage.

**What the page writes.** Exactly the shape ``store.py`` reads: the lists in
the order you put them in, a cleared field left out (never ``null``),
durations as ``m:ss``, a frequency as a number, an effort as a whole number,
and ``"no_stretch_after": true`` only on a ticked row, or ``false`` on a last
row you took the tick off (``lastRowTick``). A value you did not
touch goes back exactly as it came, type and all.

**Save is checked twice.** The page marks what it can see is wrong (an empty
name, a time that is not ``m:ss``) but never refuses to save: the server is the
judge. Its answer is shown as it is: a conflict when the file changed since it
was read (409), or the list of what is wrong (422). When the token is refused
(403), the page fetches the new one from an editor that was started again with
the same workout file, and tries once more.
"""

from __future__ import annotations

import html

from .page_look import LOOK_CSS
from .stats_page import STATS_CSS, STATS_JS

# The token the server puts in the page, so a PUT can prove it comes from it.
_TOKEN_PLACEHOLDER = "__EDIT_TOKEN__"


def render_editor_page(token: str) -> str:
    """The editor page as one HTML document, with ``token`` in its
    ``edit-token`` meta tag."""
    return _PAGE.replace(_TOKEN_PLACEHOLDER, html.escape(token, quote=True))


_CSS = (
    LOOK_CSS
    + r"""
  button, input, select { font: inherit; }
  button {
    padding: 0.25rem 0.8rem; border: 1px solid rgba(255, 255, 255, 0.28); border-radius: 4px;
    background: rgba(255, 255, 255, 0.06); color: var(--text); cursor: pointer;
  }
  button:hover { border-color: var(--accent); background: rgba(224, 72, 62, 0.12); }
  button:disabled { opacity: 0.35; cursor: default; }
  button:disabled:hover { border-color: rgba(255, 255, 255, 0.28); background: rgba(255, 255, 255, 0.06); }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: bold; }
  button.primary:hover { background: var(--accent-hover); border-color: var(--accent-hover); }
  button.primary:disabled:hover { background: var(--accent); border-color: var(--accent); }
  button.link { border: none; background: none; color: #ff9a90; padding: 0; }
  button.link:hover { text-decoration: underline; background: none; }
  button.icon { border-color: transparent; background: none; color: var(--dim); padding: 0 0.3rem; }
  button.icon:hover { color: var(--text); border-color: rgba(255, 255, 255, 0.25); background: none; }
  input, select { color: var(--text); background: rgba(255, 255, 255, 0.07); border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 4px; }
  select option { background: #1e2025; color: var(--text); }
  input::placeholder { color: var(--faint); }
  input:focus, select:focus { outline: none; border-color: var(--accent); }
  .muted { color: var(--dim); }

  /* ---- the bar: Workout now top left, the four edit tabs top right ---- */
  .bar {
    background: rgba(10, 11, 13, 0.72); border-bottom: 1px solid var(--line); padding: 0 1.2rem; min-height: 4.2rem;
    align-items: stretch; backdrop-filter: blur(4px);
    /* One row: Workout now to the left, the edit tabs in the middle, and the
       tools to the right. The side columns are equally wide, so the edit
       tabs stay in the middle. */
    display: grid; grid-template-columns: minmax(max-content, 1fr) auto minmax(max-content, 1fr); column-gap: 1rem;
  }
  .bar nav { display: flex; gap: 0.1rem; }
  .bar nav button {
    border: none; border-bottom: 3px solid transparent; border-radius: 0; background: none;
    padding: 1.3rem 1rem 1rem; font-size: 1.02rem; color: var(--dim);
  }
  .bar nav button:hover { color: var(--text); background: none; }
  .bar nav button.active { color: var(--text); font-weight: bold; border-bottom-color: var(--accent); }
  .bar nav.main button { font-size: 1.15rem; padding-left: 0.2rem; }
  .bar nav.edit::before { content: "Edit"; align-self: center; margin-right: 0.6rem; font-size: 0.72rem; color: var(--faint); text-transform: uppercase; letter-spacing: 0.1em; }
  .bar nav.edit button { padding-left: 0.75rem; padding-right: 0.75rem; }
  .bar .right { display: flex; justify-content: flex-end; align-items: center; gap: 0.8rem; }
  .bar .right #to-start { padding: 0.35rem 0.9rem; }
  .bar .right #to-start, .bar .right .details-toggle, .bar .right #status { white-space: nowrap; }
  /* A narrow window: the row breaks, and the tools keep to the right. */
  @media (max-width: 1195px) { .bar { display: flex; flex-wrap: wrap; column-gap: 0.4rem; } .bar .right { margin-left: auto; padding: 0.4rem 0; } }
  /* Shown only while a session runs: a thin line under the row. */
  .session-note { padding: 0.35rem 1.2rem; font-size: 0.88rem; color: #ffd68a; background: rgba(10, 11, 13, 0.5); border-bottom: 1px solid var(--line); }
  /* The gear, far right: the settings page. */
  button.gear { border-radius: 50%; width: 2rem; height: 2rem; padding: 0; font-size: 1.05rem; color: var(--dim); background: none; }
  button.gear:hover { color: var(--text); }
  button.gear.on { color: var(--text); border-color: var(--accent); }
  /* Stop HomeGym, last: small and quiet, and red only under the pointer. */
  button.quit { border-radius: 50%; width: 2rem; height: 2rem; padding: 0; font-size: 0.95rem; color: var(--dim); background: none; }
  button.quit:hover { color: var(--err); border-color: var(--err); }
  .stopped-page { max-width: 34rem; margin: 20vh auto 0; text-align: center; }
  .card.settings-page { max-width: 58rem; }
  .settings-page h2 { margin: 0 0 0.3rem; font-size: 1.25rem; }
  table.settings { border-collapse: collapse; width: 100%; }
  table.settings th { text-align: left; font-weight: normal; padding: 0.4rem 1rem 0.4rem 0; white-space: nowrap; width: 15rem; }
  table.settings td { padding: 0.4rem 1rem 0.4rem 0; vertical-align: middle; border-bottom: 1px solid rgba(255, 255, 255, 0.05); }
  table.settings td.muted { font-size: 0.85rem; }
  table.settings tr.group td { padding-top: 1rem; color: var(--faint); font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.1em; border-bottom: 1px solid var(--line); }
  table.settings .valbox input.wide { width: 14rem; text-align: left; }
  table.settings .valbox input.bad { border-color: var(--warn); }
  table.settings .hear { display: flex; flex-wrap: wrap; align-items: center; gap: 0.3rem 0.6rem; }
  /* The list starts narrow and grows to its longest name while there is room:
     sized by the name from the start, it would push the button down a line. */
  table.settings .hear { min-width: 22rem; }
  table.settings .hear select { flex: 1 1 10rem; min-width: 0; max-width: max-content; }
  table.settings .hear button[aria-disabled="true"] { opacity: 0.5; cursor: default; }
  #hear-note { flex-basis: 100%; font-size: 0.82rem; color: var(--dim); }
  #hear-note:empty { display: none; }
  #hear-note.bad { color: var(--warn); }
  table.settings .unit { color: var(--dim); font-size: 0.8rem; margin-left: 0.4rem; white-space: nowrap; }
  table.settings .locked { color: var(--warn); font-size: 0.82rem; display: block; }
  .settings-page .file-settings { margin-top: 1.4rem; padding-top: 1rem; border-top: 1px solid var(--line); }
  .settings-page .file-settings h3 { margin: 0 0 0.5rem; font-size: 0.72rem; font-weight: normal; color: var(--faint); text-transform: uppercase; letter-spacing: 0.1em; }
  .settings-page .download { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem 1rem; margin-top: 1.4rem; padding-top: 1rem; border-top: 1px solid var(--line); }
  .settings-page .download .muted { font-size: 0.85rem; }
  .session-note[hidden] { display: none; }
  #status { font-size: 0.85rem; color: var(--dim); }
  #status.dirty { color: var(--warn); }
  .details-toggle { font-size: 0.9rem; color: var(--dim); display: inline-flex; gap: 0.35rem; align-items: center; cursor: pointer; }
  .details-toggle input { accent-color: var(--accent); width: 1rem; height: 1rem; }

  #notice, #session-message {
    max-width: 60rem; margin: 0.8rem auto 0; padding: 0.65rem 0.9rem; background: rgba(60, 46, 12, 0.94);
    border: 1px solid rgba(242, 165, 65, 0.6); border-radius: 4px; display: flex; gap: 1rem; align-items: start;
  }
  #notice.error, #session-message.error { background: rgba(70, 20, 20, 0.94); border-color: rgba(255, 111, 111, 0.7); }
  #notice.ok, #session-message.ok { background: rgba(20, 50, 30, 0.94); border-color: rgba(120, 200, 140, 0.6); }
  #notice.info { background: rgba(22, 36, 56, 0.94); border-color: rgba(130, 170, 230, 0.6); }
  /* ---- The «?» demo: a short moving picture of the editor, in four steps. ---- */
  button.help { border-radius: 50%; width: 2rem; height: 2rem; padding: 0; font-size: 1.05rem; font-weight: bold; color: var(--dim); background: none; }
  button.help:hover { color: var(--text); }
  #demo { position: fixed; inset: 0; z-index: 20; background: rgba(0, 0, 0, 0.62); display: flex; align-items: center; justify-content: center; }
  #demo .panel { width: min(44rem, calc(100vw - 2rem)); background: #15171b; border: 1px solid var(--line); border-radius: 10px; box-shadow: 0 20px 60px rgba(0, 0, 0, 0.6); padding: 1rem 1.2rem 1.1rem; }
  #demo .head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.7rem; }
  #demo .head b { font-size: 1.05rem; }
  .mini { position: relative; height: 19rem; border: 1px solid var(--line); border-radius: 6px; overflow: hidden; font-size: 0.78rem; user-select: none;
    background: linear-gradient(rgba(0, 0, 0, 0.62), rgba(0, 0, 0, 0.74)), #1c1d21; }
  .mbar { display: flex; align-items: center; gap: 0.5rem; padding: 0 0.6rem; height: 2.3rem; background: rgba(10, 11, 13, 0.8); border-bottom: 1px solid var(--line); transition: opacity 0.45s; }
  .mbar .t { padding: 0.55rem 0.35rem; color: var(--dim); border-bottom: 2px solid transparent; white-space: nowrap; }
  .mbar .t.on { color: var(--text); font-weight: bold; border-bottom-color: var(--accent); }
  .mbar .mid { display: flex; gap: 0.2rem; margin: 0 auto; }
  .mbar .r { display: flex; align-items: center; gap: 0.4rem; }
  .mbtn { padding: 0.12rem 0.5rem; border: 1px solid rgba(255, 255, 255, 0.28); border-radius: 3px; white-space: nowrap; transition: background 0.2s, color 0.2s; }
  .mbtn.round { border-radius: 50%; padding: 0.05rem 0.4rem; }
  .mbtn.go { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: bold; }
  .mbtn.press, .msel.press, .mtime.press, .t.press, .mlink.press { background: rgba(224, 72, 62, 0.35); }
  .mstatus { color: #9fd6a8; min-width: 4.5rem; text-align: right; }
  .mpage { position: absolute; left: 0; right: 0; top: 2.3rem; bottom: 0; padding: 1rem 1.2rem; opacity: 0; transition: opacity 0.45s; }
  .mpage.on { opacity: 1; }
  .mini.insession .mbar { opacity: 0; }
  .mpick { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; margin-top: 1.4rem; }
  .mpick label { display: block; color: var(--faint); font-size: 0.68rem; text-transform: uppercase; letter-spacing: 0.08em; margin-bottom: 0.25rem; }
  .msel { padding: 0.35rem 0.5rem; border: 1px solid rgba(255, 255, 255, 0.2); border-radius: 4px; background: rgba(255, 255, 255, 0.07); font-size: 0.9rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; transition: background 0.2s; }
  .mbig { margin-top: 1.6rem; text-align: center; padding: 0.7rem; border-radius: 6px; background: var(--accent); color: #fff; font-weight: bold; font-size: 1.1rem; }
  .mset { display: grid; grid-template-columns: 8rem 1fr; gap: 0.9rem; }
  .mset .list div { padding: 0.25rem 0.5rem; color: #ddd7cf; border-left: 2px solid transparent; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-height: 1.1rem; }
  .mset .list div.on { background: rgba(224, 72, 62, 0.18); border-left-color: var(--accent); color: #fff; }
  .mrow { display: grid; grid-template-columns: 1fr 3.6rem; gap: 0.6rem; align-items: center; padding: 0.22rem 0; border-bottom: 1px solid rgba(255, 255, 255, 0.05); }
  .mrow span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .mtime { text-align: right; padding: 0.08rem 0.35rem; border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 3px; color: #8a847c; font-style: italic; transition: background 0.2s; }
  .mtime.own { color: var(--own); font-style: normal; font-weight: bold; border-color: var(--own-border); background: var(--own-bg); }
  .mlink { display: inline-block; margin-top: 0.4rem; color: var(--accent); padding: 0.1rem 0.2rem; border-radius: 3px; }
  .msethead { display: flex; align-items: center; gap: 0.6rem; margin-bottom: 0.3rem; }
  .msetname { flex: 1; font-weight: bold; font-size: 0.95rem; min-height: 1.3rem; border-bottom: 1px dashed rgba(255, 255, 255, 0.2); }
  /* The disk: faint while there is nothing to save, orange with a dot when there is. */
  .mdisk { position: relative; width: 1.15rem; height: 1.15rem; box-sizing: border-box; border: 1.5px solid currentColor; border-radius: 2px 5px 2px 2px; color: var(--dim); opacity: 0.4; transition: background 0.2s, color 0.2s, opacity 0.2s; }
  .mdisk::before { content: ""; position: absolute; left: 22%; right: 22%; top: 0; height: 30%; border: 1.5px solid currentColor; border-top: none; }
  .mdisk::after { content: ""; position: absolute; left: 18%; right: 18%; bottom: 0; height: 36%; background: currentColor; opacity: 0.7; }
  .mdisk.unsaved { color: var(--warn); opacity: 1; box-shadow: 0 0 0 3px rgba(242, 165, 65, 0.18); }
  .mdisk.press { background: rgba(224, 72, 62, 0.5); opacity: 1; }
  .msession { text-align: center; padding-top: 1.6rem; }
  .msession .name { font-size: 2.1rem; font-weight: bold; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-height: 2.6rem; }
  .msession .name.sub { color: #c9e7ff; }
  .msession .countrow { display: inline-block; font-size: 2.6rem; font-weight: bold; }
  .msession .mlist { margin-top: 0.9rem; display: inline-block; text-align: left; font-family: ui-monospace, monospace; }
  .msession .mline { display: flex; align-items: center; gap: 0.4rem; color: #ddd7cf; }
  .msession .mline .mk { width: 0.7rem; color: #fff; }
  .msession .mline.on .mk::before { content: "▶"; font-size: 0.6rem; }
  .msession .mline.on { color: #fff; font-weight: bold; }
  .msession .mline.done { opacity: 0.45; }
  .msession .mn { max-width: 16rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .msession .mn.sub { padding-left: 1.2rem; }
  .mcursor { position: absolute; width: 14px; height: 14px; border-radius: 50%; border: 2px solid #fff; background: rgba(255, 255, 255, 0.25); box-shadow: 0 0 0 3px rgba(0, 0, 0, 0.35);
    transform: translate(-50%, -50%); transition: left 0.85s ease-in-out, top 0.85s ease-in-out; pointer-events: none; z-index: 2; }
  .mcursor.click { animation: mclick 0.35s ease-out; }
  @keyframes mclick { 50% { transform: translate(-50%, -50%) scale(0.7); background: rgba(224, 72, 62, 0.8); } }
  #demo .caption { margin-top: 0.7rem; min-height: 2.6rem; line-height: 1.35; color: var(--text); }
  #demo .caption .n { color: var(--accent); font-weight: bold; margin-right: 0.3rem; }
  #demo .controls { display: flex; align-items: center; gap: 0.5rem; margin-top: 0.4rem; }
  #demo .dots { display: flex; gap: 0.35rem; margin-right: auto; }
  #demo .dots button { width: 0.7rem; height: 0.7rem; padding: 0; border-radius: 50%; background: rgba(255, 255, 255, 0.2); border: none; }
  #demo .dots button.on { background: var(--accent); }
  @media (prefers-reduced-motion: reduce) { .mcursor { transition: none; } .mcursor.click { animation: none; } .mpage, .mbar { transition: none; } }
  #notice[hidden], #session-message[hidden] { display: none; }
  #session-text { flex: 1; line-height: 1.4; }
  #session-text p { margin: 0.4rem 0 0; }
  #session-text ul { margin: 0.4rem 0 0; padding-left: 1.2rem; }
  #notice-text { flex: 1; line-height: 1.4; }
  #notice-text ul { margin: 0.4rem 0 0; padding-left: 1.2rem; }
  #notice-text li { margin: 0.15rem 0; }
  #notice-text .where { color: #ff9a90; }
  #notice-text .actions { margin-top: 0.6rem; display: flex; gap: 0.6rem; flex-wrap: wrap; }

  .intro { color: var(--dim); font-size: 0.92rem; margin: 0 0 1rem; }
  h2.page { font-size: 1.2rem; margin: 0 0 0.3rem; }
  .fatal h2 { margin-top: 0; }
  .fatal ul { padding-left: 1.2rem; }
  .fatal .where { color: #ff9a90; }

  /* ---- Workout now: the pick ---- */
  .card.pick { max-width: 50rem; margin-top: 8vh; padding: 1.8rem 2rem 2rem; }
  .pick label { display: block; font-size: 0.85rem; color: var(--dim); margin-bottom: 0.4rem; text-transform: uppercase; letter-spacing: 0.08em; }
  .pick select { font-size: 1.2rem; padding: 0.4rem; width: 100%; }
  .pick .summary { margin: 0.5rem 0 0; color: var(--dim); font-size: 0.92rem; line-height: 1.45; }
  .pick .go { width: 100%; margin-top: 1.6rem; font-size: 1.7rem; padding: 1.1rem; border-radius: 8px; letter-spacing: 0.02em; }
  .pick .finish { text-align: center; color: var(--dim); font-size: 0.9rem; margin-top: 0.7rem; }
  .pick .per-week { font-size: 0.8rem; opacity: 0.85; }
  .valbox .every { color: var(--dim); font-size: 0.7rem; white-space: nowrap; cursor: help; }
  th .qhelp { font-size: 0.75rem; margin-left: 0.3rem; color: var(--dim); }
  .freq-help { color: var(--dim); font-size: 0.85rem; margin: -0.5rem 0 1rem; }
  .presets { display: inline-flex; gap: 0.3rem; }
  .presets button { padding: 0.1rem 0.55rem; font-size: 0.85rem; }
  .presets button.on { border-color: var(--accent); background: rgba(224, 72, 62, 0.25); }
  .pair { display: grid; grid-template-columns: 1fr auto 1fr; gap: 0.8rem; align-items: start; }
  .pair .plus { font-size: 1.7rem; color: var(--faint); padding-top: 1.5rem; }
  /* Advanced mode: the scale is a third, narrow part of the same line. */
  .card.pick.with-scale { max-width: 60rem; }
  .with-scale .pair { grid-template-columns: 1fr auto 1fr auto 10.5rem; }
  .pick .scale input { font-size: 1.2rem; padding: 0.4rem; width: 100%; box-sizing: border-box; }
  .pick .scale input.bad { border-color: var(--err); background: var(--err-bg); }
  .pick .scale .presets { margin-top: 0.4rem; flex-wrap: wrap; }

  .menu {
    position: absolute; right: 0; top: calc(100% + 0.4rem); z-index: 5; background: #1c1e23; border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 6px; box-shadow: 0 8px 28px rgba(0, 0, 0, 0.55); min-width: 15rem; padding: 0.35rem 0;
  }
  .menu button { display: block; width: 100%; text-align: left; border: none; border-radius: 0; padding: 0.55rem 1.1rem; background: none; font-size: 1rem; }
  .menu button:hover { background: rgba(224, 72, 62, 0.2); }

  /* ---- a set list beside the page ---- */
  .card.wide { max-width: min(100rem, calc(100vw - 2rem)); padding: 0; overflow: hidden; }
  .split { display: grid; grid-template-columns: 13.5rem 1fr; }
  .split > div { padding: 1.3rem 1.6rem 1.6rem; min-width: 0; }
  aside { border-right: 1px solid var(--line); background: rgba(0, 0, 0, 0.28); padding: 0.9rem 0; }
  aside .aside-head { padding: 0 1rem 0.5rem; font-size: 0.78rem; color: var(--faint); text-transform: uppercase; letter-spacing: 0.08em; }
  aside ul { list-style: none; margin: 0; padding: 0; max-height: 70vh; overflow-y: auto; }
  aside li { position: relative; padding: 0.4rem 1rem 0.4rem 1.4rem; cursor: pointer; border-left: 3px solid transparent; line-height: 1.25; overflow-wrap: anywhere; font-size: 0.95rem; color: #ddd7cf; }
  aside li:hover { background: rgba(255, 255, 255, 0.06); }
  aside li .grip { position: absolute; left: 0.4rem; top: 0.4rem; color: #55514c; cursor: grab; visibility: hidden; }
  aside li:hover .grip, aside li:focus .grip { visibility: visible; }
  aside li:focus { outline: 1px solid var(--accent); outline-offset: -1px; }
  aside li.dragging { opacity: 0.4; }
  aside li.drop-before { box-shadow: inset 0 2px 0 var(--accent); }
  aside li.drop-after { box-shadow: inset 0 -2px 0 var(--accent); }
  aside li.moved { animation: flash 1.2s ease-out; }
  aside li.active { background: rgba(224, 72, 62, 0.18); border-left-color: var(--accent); color: #fff; }
  aside .aside-actions { padding: 0.7rem 1rem; }
  /* Saving per unit: a dot on each set with unsaved changes, and a disk top
     right of each set, each pool, Workout now and Settings. The disk is
     always there, grey when its unit has nothing to save. */
  aside li.unsaved::after { content: "●"; color: var(--warn); margin-left: 0.4rem; font-size: 0.7rem; vertical-align: middle; }
  aside .aside-head { display: flex; align-items: center; gap: 0.5rem; }
  .sheet-bar { display: flex; justify-content: flex-end; margin-bottom: 0.4rem; }
  button.sheet.shut { font-size: 1.05rem; line-height: 1; }
  button.discard-pool { font-size: 0.85rem; padding: 0.3rem 0.6rem; }
  aside li.deleted { cursor: default; color: var(--faint); }
  aside li.deleted:hover { background: none; }
  aside li.deleted .link, ul.deleted-sets .link { font-size: 0.82rem; padding: 0; margin-left: 0.4rem; }
  ul.deleted-sets { list-style: none; padding: 0; margin: 0 0 1rem; color: var(--faint); }
  .closed-sheet { padding: 3rem 1rem; text-align: center; color: var(--dim); }
  .closed-sheet b { display: block; color: var(--text); font-size: 1.1rem; margin-bottom: 0.4rem; }
  #ask-close { position: fixed; inset: 0; z-index: 30; background: rgba(0, 0, 0, 0.62); display: flex; align-items: center; justify-content: center; }
  #ask-close .box { background: #26231f; border: 1px solid rgba(255, 255, 255, 0.2); border-radius: 10px; padding: 1.4rem 1.6rem; max-width: 30rem; box-shadow: 0 12px 40px rgba(0, 0, 0, 0.6); }
  #ask-close h3 { margin: 0 0 0.5rem; font-size: 1.15rem; }
  #ask-close p { margin: 0 0 0.5rem; color: var(--dim); }
  #ask-close .choices { display: flex; gap: 0.6rem; justify-content: flex-end; margin-top: 1.1rem; }
  .savebar { margin-left: auto; display: inline-flex; align-items: center; gap: 0.6rem; font-size: 0.85rem; color: var(--dim); text-transform: none; letter-spacing: 0; }
  .savebar .others { text-align: right; }
  .savebar .pick-status { color: #9fd6a8; white-space: nowrap; }
  .savebar .others .link { font-size: 0.85rem; padding: 0; }
  button.sheet { display: inline-flex; align-items: center; justify-content: center; position: relative;
    width: 2.1rem; height: 2.1rem; padding: 0; border-radius: 6px; color: var(--dim); background: none; border-color: rgba(255, 255, 255, 0.18); }
  .savebar.small button.sheet { width: 1.7rem; height: 1.7rem; }
  button.sheet svg { width: 1.2rem; height: 1.2rem; display: block; }
  button.sheet:hover { color: var(--text); border-color: rgba(255, 255, 255, 0.45); }
  button.sheet.disk:disabled { opacity: 0.3; cursor: default; }
  button.sheet.disk:disabled:hover { color: var(--dim); border-color: rgba(255, 255, 255, 0.18); }
  button.sheet.disk.unsaved { color: var(--warn); border-color: rgba(242, 165, 65, 0.8); background: rgba(242, 165, 65, 0.12); }
  button.sheet.disk.unsaved::after { content: ""; position: absolute; top: -0.25rem; right: -0.25rem; width: 0.55rem; height: 0.55rem; border-radius: 50%; background: var(--warn); }
  .tag-picked { font-size: 0.68rem; color: #fff; background: var(--accent); border-radius: 3px; padding: 0.02rem 0.35rem; margin-left: 0.35rem; vertical-align: middle; }
  .picker { display: flex; flex-wrap: wrap; gap: 0.5rem 0.8rem; align-items: center; margin-bottom: 0.4rem; }

  /* ---- rows: one line each ---- */
  table.rows { border-collapse: collapse; width: 100%; }
  table.rows th { text-align: left; font-size: 0.78rem; color: var(--faint); font-weight: normal; padding: 0.25rem 0.3rem; border-bottom: 1px solid var(--line); text-transform: uppercase; letter-spacing: 0.06em; }
  table.rows td { padding: 0.06rem 0.3rem; border-bottom: 1px solid rgba(255, 255, 255, 0.05); vertical-align: top; font-size: 0.95rem; }
  table.rows th:nth-child(2) { width: 58%; }
  table.rows.long-names th:nth-child(2) { width: 76%; }
  table.rows th.flag { text-align: center; width: 6.5rem; white-space: normal; line-height: 1.15; }
  td.flag { text-align: center; padding-top: 0.28rem !important; }
  td.flag input { accent-color: var(--accent); width: 1.05rem; height: 1.05rem; margin: 0; cursor: pointer; }
  table.rows tbody tr:hover td { background: rgba(255, 255, 255, 0.03); }
  table.rows tr.dragging { opacity: 0.4; }
  table.rows tr.drop-before td { box-shadow: inset 0 2px 0 var(--accent); }
  table.rows tr.drop-after td { box-shadow: inset 0 -2px 0 var(--accent); }
  table.rows tr.moved td { animation: flash 1.2s ease-out; }
  table.rows tr.pointed td { animation: flash 2.5s ease-out; }
  @keyframes flash { from { background: rgba(242, 165, 65, 0.35); } to { background: transparent; } }
  td.handle { cursor: grab; color: #55514c; user-select: none; width: 1.3rem; padding-top: 0.22rem !important; }
  tr:hover td.handle { color: var(--text); }
  td.ops { white-space: nowrap; width: 1%; text-align: right; }
  td.ops button { visibility: hidden; padding: 0 0.15rem; }
  tr:hover td.ops button, tr:focus-within td.ops button { visibility: visible; }
  input.name { width: 100%; padding: 0.12rem 0.45rem; border: 1px solid transparent; background: none; }
  input.name:hover { border-color: rgba(255, 255, 255, 0.15); }
  input.name:focus { border-color: var(--accent); background: rgba(255, 255, 255, 0.06); }
  input.name.bad { border-color: var(--err); background: var(--err-bg); }
  .detail { font-size: 0.76rem; color: var(--dim); margin: 0.1rem 0 0 0.45rem; }
  .detail:empty { display: none; }
  .detail .err { color: var(--err); }

  /* A value from the pool is the faint placeholder; a value set on the row is bright and framed in red. */
  .valbox { display: flex; align-items: center; gap: 0.1rem; }
  .valbox input { width: 5.4rem; padding: 0.12rem 0.45rem; text-align: right; }
  .valbox input.narrow { width: 4.2rem; }
  .valbox input, .valbox select { height: 1.6rem; }
  .valbox input::placeholder { color: #8a847c; font-style: italic; }
  .valbox input.fallback::placeholder { color: var(--warn); font-style: normal; }
  .valbox input.override { font-weight: bold; color: var(--own); border-color: var(--own-border); background: var(--own-bg); }
  .valbox input.bad { border-color: var(--err); background: var(--err-bg); color: var(--err); }
  .valbox .clear { visibility: hidden; font-size: 0.8rem; }
  .valbox.has-value:hover .clear, .valbox.has-value:focus-within .clear { visibility: visible; }
  .valbox select { padding: 0 0.2rem; }
  .valbox select.inherit { color: #8a847c; font-style: italic; }
  .valbox select.override { font-weight: bold; color: var(--own); border-color: var(--own-border); background: var(--own-bg); }
  .warnline { font-size: 0.74rem; color: var(--warn); margin-top: 0.12rem; white-space: nowrap; }
  .warnline.err { color: var(--err); }
  .poolnote { font-size: 0.74rem; color: var(--dim); margin-top: 0.12rem; white-space: nowrap; }
  .poolnote button.link, .warnline button.link { color: #ff9a90; }
  td.note { white-space: nowrap; padding: 0.32rem 0.8rem 0 0.8rem !important; }
  td.note .warnline, td.note .poolnote { margin: 0; }
  td.note .warnline:empty { display: none; }

  .foot { margin-top: 0.9rem; display: flex; flex-wrap: wrap; gap: 0.5rem 1.5rem; align-items: center; }
  .total { color: var(--dim); }
  .total b { color: var(--text); }
  .legend { margin-top: 1.3rem; font-size: 0.8rem; color: var(--faint); display: flex; flex-wrap: wrap; gap: 0.4rem 1.2rem; align-items: center; }
  .legend .g { color: #8a847c; font-style: italic; }
  .legend .o { color: var(--own); font-weight: bold; background: var(--own-bg); border: 1px solid var(--own-border); border-radius: 3px; padding: 0 0.3rem; }

  .search { margin-bottom: 0.8rem; }
  .search input { width: 100%; padding: 0.45rem 0.6rem; }
  .used { font-size: 0.8rem; color: var(--faint); white-space: nowrap; padding-top: 0.32rem !important; }
  .card.pool { max-width: min(76rem, calc(100vw - 2rem)); }
  .oneline { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; width: 0; min-width: 100%; padding: 0.15rem 0.45rem; }
  .count { font-size: 0.85rem; color: var(--faint); margin: 0 0 0.4rem; }
"""
)

_JS = r"""
"use strict";
// The workout editor. It talks to the editor server only, under /api/
// (edit.py lists the calls). The page makes no sound: «Hear it» asks the
// server to speak. No storage, nothing external.
//
// Wording: every name for a kind of thing comes from WORDS, so a new word is
// one change here. The document is schema 4 as store.py reads it: pools
// (exercises, stretches), exercise_sets, stretch_sets and tonight.
const WORDS = {
  workout: ["workout", "workouts"],
  exerciseSet: ["exercise set", "exercise sets"],
  stretchSet: ["stretch set", "stretch sets"],
  exercise: ["exercise", "exercises"],
  stretch: ["stretch", "stretches"],
  exercisePool: ["exercise pool", "exercise pools"],
  stretchPool: ["stretch pool", "stretch pools"],
};
const w = (key, n = 1) => WORDS[key][n === 1 ? 0 : 1];
const W = (key, n = 1) => { const s = w(key, n); return s[0].toUpperCase() + s.slice(1); };
const count = (n, key) => `${n} ${w(key, n)}`;

// This run's token. An editor that is started again has a new one: see ask().
let token = document.querySelector('meta[name="edit-token"]').content;
// What a blank time gets: the program's defaults (settings.py) until the
// server sends this machine's values with the file (GET /api/doc).
let FALLBACK_INTERVAL = 300;
let DEFAULT_EXERCISE_TIME = 60;
// The five settings kept in settings.json beside the workout file. The
// server sends this PC's own value of each, and the ones the settings file
// of this PC (.env) sets, which win. Durations in seconds.
let SETTINGS_DEFAULTS = { fallback_interval: 300, default_exercise_time: 60, allow_stretches_after_last_exercise: true, voice: null, speech_rate: 250 };
let SETTINGS_LOCKED = {};
// settings.json as the page read it: what it holds, the version a save of
// it must name (null: there is no file yet), and why it cannot be read.
let settingsDoc = {}, settingsVersion = null, settingsPath = "", settingsError = null;
// The voices installed on this PC: undefined until asked for, null when the
// editor cannot read them (the field is then typed), else their names.
let voiceNames;
// Reserved words in tonight (content.py).
const RANDOM_SET = "random", NO_STRETCHES = "none";
const SCALE_PRESETS = [1, 1 / 3, 0.1];
const DURATION_KEYS = ["time", "exercise_time"];
const SESSION_NOTE = "A session is running. Changes apply from the next session.";

let doc = null, version = null, docPath = "", added = [];
// How often you train (N), as the editor read it from the session log; null
// when there is no log to read, and then a session counts 1 a week.
let perWeek = null;
// The sessions the log counts in its last 28 days; null with no log.
let sessionsCounted = null;
// Where the training history from before lies, as long as another log than
// this file's own is there and none is named; null otherwise.
let logNote = null;
const sessionsPerWeek = () => perWeek ?? 1;
// On Workout now and on Stats: history that is not read must not be missed.
function logNoteLine() {
  return logNote ? h("div", { class: "finish per-week", id: "log-note" }, `Note: ${logNote}`) : null;
}
let editPage = "workout", ei = 0, si = 0, details = false, saving = false, sessionRunning = false;
let dragFrom = null, flashRow = null, focusAfter = null, navDragFrom = null, flashSet = null, focusSet = null;
let pointedRow = null, search = { spool: "", epool: "" };
// The Frequency column's «?»: its short explanation is open or not.
let frequencyHelp = false;

// ---------- helpers ----------
const $ = (sel) => document.querySelector(sel);
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "value" || k === "checked") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c.nodeType ? c : String(c));
  }
  return el;
}
const norm = (s) => normName(String(s ?? ""));
const blank = (v) => v === undefined || v === null || String(v).trim() === "";
function parseTime(v) {
  if (blank(v)) return null;
  const s = String(v).trim();
  if (/^\d+$/.test(s)) return Number(s);
  let m = s.match(/^(\d+):([0-5]\d)$/);
  if (m) return Number(m[1]) * 60 + Number(m[2]);
  m = s.match(/^(\d+):([0-5]\d):([0-5]\d)$/);
  if (m) return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
  return NaN;
}
function fmt(total) {
  total = Math.max(0, Math.round(total));
  const hh = Math.floor(total / 3600), mm = Math.floor((total % 3600) / 60), ss = total % 60;
  const p = (n) => String(n).padStart(2, "0");
  return hh ? `${hh}:${p(mm)}:${p(ss)}` : `${mm}:${p(ss)}`;
}
function minutes(total) {
  const m = Math.round(total / 60);
  return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`;
}
const clockAt = (secondsFromNow) => new Date(Date.now() + secondsFromNow * 1000).toTimeString().slice(0, 5);
function parseNumber(v) {
  if (blank(v)) return null;
  if (typeof v === "number") return Number.isFinite(v) && v >= 0 ? v : NaN;
  const s = String(v).trim().replace(",", ".");
  const frac = s.match(/^(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)$/);
  const n = frac ? (Number(frac[2]) > 0 ? Number(frac[1]) / Number(frac[2]) : NaN)
    : /^\d*\.?\d+$/.test(s) ? Number(s) : NaN;
  // Too many digits read as Infinity, which JSON writes as null: no number.
  return Number.isFinite(n) ? n : NaN;
}
// Digits a number cannot hold: they read as Infinity.
const tooLarge = (v) => {
  const s = String(v).trim().replace(",", ".").replace(/^-\s*/, "");
  return /^\d*\.?\d+$/.test(s) && !Number.isFinite(Number(s));
};
const num = (n) => (Math.round(n * 1000) / 1000).toString();
const pct = (p) => `${Math.round(p * 100)} %`;
const range = (values, show) => {
  const lo = Math.min(...values), hi = Math.max(...values);
  return lo === hi ? show(lo) : `${show(lo)}–${show(hi)}`;
};
function scaleText(v) {
  for (const d of [2, 3, 4, 5, 10]) if (Math.abs(v * d - Math.round(v * d)) < 1e-6 && Math.round(v * d) < d) return `${Math.round(v * d)}/${d}`;
  return num(v);
}
// The unit of a stretch set row's number, as the file says (stretch_unit):
// "week", times a week, the default; or "session", a chance in each session
// with no history. The key on the row follows it.
const NUMBER_KEYS = ["frequency", "probability"];
const stretchUnit = () => (doc && doc.stretch_unit === "session" ? "session" : "week");
const numberKey = () => (stretchUnit() === "session" ? "probability" : "frequency");
// A frequency is shown short (0.0089775 → 0.009); the exact value is in the
// tooltip, and it stays as it is unless it is edited.
function shortNumber(v) {
  const n = parseNumber(v);
  if (n === null || Number.isNaN(n)) return String(v);
  return n >= 0.01 ? num(n) : String(Number(n.toPrecision(2)));
}

// What a typed value is stored as: the form store.py reads. A value that does
// not parse is kept as typed, so the server names it.
function stored(key, text) {
  if (DURATION_KEYS.includes(key)) { const t = parseTime(text); return Number.isNaN(t) ? text : fmt(t); }
  if (NUMBER_KEYS.includes(key)) {
    // A negative number is kept as a number, so the server and the row both
    // say it cannot be negative, rather than that it is no number.
    const neg = text.trim().match(/^-\s*(.+)$/);
    const n = parseNumber(neg ? neg[1] : text);
    return Number.isNaN(n) || n === null ? text : neg ? -n : n;
  }
  if (key === "effort") return /^[1-4]$/.test(text) ? Number(text) : text;
  return text;
}
// How a stored value is shown in its field.
function shown(key, v) {
  if (blank(v)) return "";
  if (DURATION_KEYS.includes(key) && typeof v === "number") return fmt(v);
  if (NUMBER_KEYS.includes(key)) return shortNumber(v);
  return String(v);
}

// ---------- the name grammar: _NAMECELL_JS, spliced in here ----------
__NAMECELL_JS__
function describeCell(cell) {
  if (!cell || cell.error || cell.plain) return "";
  return cell.alts.map((a) => a.parts.join(" + ") + (cell.alts.length > 1 ? ` ${pct(a.p)}` : "")).join("  ·  ");
}
function cellParts(name) {
  const cell = parseCell(name);
  return cell.error ? [] : [...new Set(cell.alts.flatMap((a) => a.parts))];
}

// ---------- the document ----------
const exerciseSets = () => doc.exercise_sets;
const stretchSets = () => doc.stretch_sets;
const exercisePool = () => doc.pools.exercises;
const stretchPool = () => doc.pools.stretches;
// store.py lets a list or the pools be left out. The page fills them in so it
// can edit them, and leaves out again on save what it filled in and is still
// empty, so an untouched file goes back as it came.
function fillIn(obj, key, empty, path) {
  if (!(key in obj)) { obj[key] = empty; added.push(path); }
}
function prepare(d) {
  added = [];
  fillIn(d, "pools", {}, ["pools"]);
  fillIn(d.pools, "exercises", [], ["pools", "exercises"]);
  fillIn(d.pools, "stretches", [], ["pools", "stretches"]);
  fillIn(d, "exercise_sets", [], ["exercise_sets"]);
  fillIn(d, "stretch_sets", [], ["stretch_sets"]);
  return d;
}
// A time a blank field gets: the settings file's when it sets one, else the
// workout file's own, else the program's.
// Where the five settings are kept: settings.json beside the workout file.
// They are read and changed through these two and written by
// saveOwnSettings(), and nowhere else.
function ownSettings() { return settingsDoc; }
function setOwnSetting(key, value) {
  if (value === undefined) delete settingsDoc[key]; else settingsDoc[key] = value;
  markDirty();
}
function settingSeconds(key) {
  if (key in SETTINGS_LOCKED) return SETTINGS_LOCKED[key];
  const own = parseTime(ownSettings()[key]);
  return own !== null && !Number.isNaN(own) && own > 0 ? own : SETTINGS_DEFAULTS[key];
}
// The setting «Stretches after the last exercise», as a session reads it.
function stretchesAtTheEnd() {
  const key = "allow_stretches_after_last_exercise";
  return SETTINGS_LOCKED[key] ?? ownSettings()[key] ?? SETTINGS_DEFAULTS[key];
}
function toSave() {
  const out = structuredClone(doc);
  for (const path of [...added].reverse()) {
    const parent = path.length === 1 ? out : out[path[0]];
    const key = path[path.length - 1];
    const v = parent && parent[key];
    if (v && (Array.isArray(v) ? !v.length : !Object.keys(v).length)) delete parent[key];
  }
  return out;
}

// ---------- the pools and what a row inherits ----------
function lookup(list) {
  const map = new Map();
  for (const d of list) if (!blank(d.name) && !map.has(norm(d.name))) map.set(norm(d.name), d);
  return map;
}
function exerciseInfo(row, defs) {
  const info = {};
  if (blank(row.name)) { info.error = "write a name, or remove the row"; return info; }
  const cell = parseCell(row.name);
  info.cell = cell;
  if (cell.error) { info.error = cell.error; return info; }
  info.own = parseTime(row.time);
  const parts = [...new Set(cell.alts.flatMap((a) => a.parts))];
  const times = new Map(parts.map((n) => {
    const d = defs.get(norm(n));
    const t = d ? parseTime(d.time) : null;
    return [n, t === null || Number.isNaN(t) ? null : t];
  }));
  info.noDefault = parts.filter((n) => !defs.has(norm(n)));
  const inherited = parts.map((n) => times.get(n) ?? FALLBACK_INTERVAL);
  info.noTime = parts.filter((n) => times.get(n) === null);
  info.inheritedText = range(inherited, fmt);
  info.sameAsDefault = !info.noTime.length && new Set(inherited).size === 1 && inherited[0] === info.own;
  const ownOk = info.own !== null && !Number.isNaN(info.own);
  // When stretches may begin after each part: its own in the pool, else the
  // default, never later than the part's interval (resolve.py caps it there).
  const waits = parts.map((n) => {
    const d = defs.get(norm(n));
    const t = d ? parseTime(d.exercise_time) : null;
    return t === null || Number.isNaN(t) ? null : t;
  });
  const asked = waits.map((t) => t ?? DEFAULT_EXERCISE_TIME);
  const intervals = parts.map((n) => (ownOk ? info.own : times.get(n) ?? FALLBACK_INTERVAL));
  const used = asked.map((t, k) => Math.min(t, intervals[k]));
  const says = waits.every((t) => t === null) ? "the default" : waits.some((t) => t === null) ? `the ${w("exercisePool")} or the default` : `the ${w("exercisePool")}`;
  info.stretchWaitText = used.some((t, k) => t < asked[k])
    ? `${range(used, fmt)} (capped at ${ownOk ? "this row's time" : `the ${w("exercise")}'s total duration`}; ${says} ${waits.every((t) => t === null) ? "is" : "says"} ${range(asked, fmt)})`
    : `${range(used, fmt)} (${says})`;
  info.expected = cell.alts.reduce((s, a) => s + a.p * a.parts.reduce((t, n) => t + (ownOk ? info.own : times.get(n) ?? FALLBACK_INTERVAL), 0), 0);
  info.variable = cell.alts.length > 1;
  return info;
}
function stretchInfo(row, defs, scale = 1) {
  const info = {};
  if (blank(row.name)) { info.error = "write a name, or remove the row"; return info; }
  const cell = parseCell(row.name);
  info.cell = cell;
  if (cell.error) { info.error = cell.error; return info; }
  const parts = [...new Set(cell.alts.flatMap((a) => a.parts))];
  const ds = parts.map((n) => defs.get(norm(n)));
  const field = (key, parse, fallback) => ({
    own: parse(row[key]),
    inherited: ds.map((d) => (d && !blank(d[key]) ? parse(d[key]) : fallback)),
  });
  info.time = field("time", parseTime, null);
  // A frequency has no default in the pool: a row without one comes every
  // session.
  info.frequency = { own: parseNumber(row[numberKey()]) };
  info.effort = field("effort", (v) => (blank(v) ? null : Number(v)), 2);
  const t = info.time.own ?? (info.time.inherited.includes(null) ? null : Math.max(...info.time.inherited));
  // The chance tonight, as the merge draws it: min(1, f / N × factor) per
  // week, min(1, p × factor) per session; a blank number is every session,
  // min(1, factor).
  const f = info.frequency.own;
  const perSession = stretchUnit() === "session" ? f : f / sessionsPerWeek();
  const p = f === null ? Math.min(1, scale) : Number.isNaN(f) ? 0 : Math.min(1, perSession * scale);
  const partsPerRun = cell.alts.reduce((s, a) => s + a.p * a.parts.length, 0);
  info.expected = t === null || Number.isNaN(t) ? 0 : p * t * partsPerRun;
  return info;
}
function exerciseSetTotal(set) {
  const defs = lookup(exercisePool());
  let sum = 0, approx = false;
  for (const r of set.rows) { const i = exerciseInfo(r, defs); if (!i.error) { sum += i.expected; approx ||= i.variable; } }
  return { sum, approx };
}
function stretchSetExpected(set, scale = 1) {
  const defs = lookup(stretchPool());
  let time = 0;
  for (const r of set.rows) { const i = stretchInfo(r, defs, scale); if (!i.error) time += i.expected; }
  return time;
}

// ---------- state ----------
function setStatus(text, cls) {
  const s = $("#status");
  if (s) { s.textContent = text; s.className = cls || ""; }
}
// ---------- what is saved, unit by unit ----------
// The page keeps a copy of each unit as the files last held it, and a unit
// has unsaved changes when it differs from that copy. The units: each
// exercise set and each stretch set, the order of each list of sets, the
// two pools, the pick on Workout now, and the settings (settings.json).
// Every disk still saves the whole workout file, and the settings with it:
// the file is one document, and the disk says what else goes along.
let saved = null;
// JSON with the keys of each object sorted, so a field cleared and typed
// again compares equal to what was saved.
const sameText = (v) => JSON.stringify(v ?? null, (k, x) => (x && typeof x === "object" && !Array.isArray(x)
  ? Object.fromEntries(Object.entries(x).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))) : x));
// The workout file but the parts that are units of their own.
function restText() {
  const out = toSave();
  for (const key of ["exercise_sets", "stretch_sets", "pools", "tonight"]) delete out[key];
  return sameText(out);
}
function docSnapshot() {
  const sets = new Map();
  // copy: the set as saved, which Discard and Restore put back.
  for (const s of [...exerciseSets(), ...stretchSets()]) sets.set(s, { text: sameText(s), name: s.name, copy: structuredClone(s) });
  return {
    sets, esets: [...exerciseSets()], ssets: [...stretchSets()],
    epool: sameText(exercisePool()), spool: sameText(stretchPool()), tonight: sameText(doc.tonight),
    // The pools as saved, which their «Discard changes» puts back.
    poolCopies: { epool: structuredClone(exercisePool()), spool: structuredClone(stretchPool()) },
    rest: restText(), whole: sameText(toSave()),
    // The file as it was read or last sent: the pick is saved into this copy.
    json: JSON.stringify(toSave()),
  };
}
const setIds = new WeakMap();
let setIdNext = 0;
function setId(s) { if (!setIds.has(s)) setIds.set(s, `set${++setIdNext}`); return setIds.get(s); }
// Kinds: eset, sset (one set), eorder, sorder (a list's order), epool,
// spool, tonight, settings, rest (the rest of the workout file).
const KIND_PAGE = { eset: "esets", sset: "ssets", eorder: "esets", sorder: "ssets", epool: "epool", spool: "spool", tonight: "workout", settings: "settings", rest: "workout" };
function setUnit(kind, s) { return { kind, id: setId(s), set: s, name: s.name }; }
function unitOf(kind) {
  const names = {
    eorder: `the order of the ${w("exerciseSet", 2)}`, sorder: `the order of the ${w("stretchSet", 2)}`,
    epool: W("exercise", 2), spool: W("stretch", 2), tonight: `${W("workout")} now`, settings: "Settings", stats: "Stats", rest: `the rest of the ${w("workout")} file`,
  };
  return { kind, id: kind, name: names[kind] };
}
// Whether the list changed as a list: a saved set was deleted from it, or
// the relative order of the sets in both changed. A deleted set has no page
// of its own, so the list's disk saves its deletion.
function orderChanged(before, now) {
  if (before.some((x) => !now.includes(x))) return true;
  const a = before.filter((x) => now.includes(x)), b = now.filter((x) => before.includes(x));
  return a.some((x, i) => x !== b[i]);
}
// Whether saving u also saves x by itself: x is u, or a set deleted from
// the list whose disk u is.
const covers = (u, x) => x.id === u.id || (!!x.deleted && u.kind === (x.kind === "eset" ? "eorder" : "sorder"));
function unitUnsaved(u) {
  if (!saved || !doc) return false;
  const s = saved.doc;
  switch (u.kind) {
    case "eset": case "sset": {
      if (u.deleted) return true;
      const was = s.sets.get(u.set);
      return !was || was.text !== sameText(u.set);
    }
    case "eorder": return orderChanged(s.esets, exerciseSets());
    case "sorder": return orderChanged(s.ssets, stretchSets());
    case "epool": return s.epool !== sameText(exercisePool());
    case "spool": return s.spool !== sameText(stretchPool());
    case "tonight": return s.tonight !== sameText(doc.tonight);
    case "settings": return saved.settings !== sameText(ownSettings());
    case "rest": return s.rest !== restText();
  }
  return false;
}
// Every unit with unsaved changes, in the order of the tabs; a deleted set
// is named as it was saved.
function unsavedUnits() {
  if (!saved || !doc) return [];
  const s = saved.doc;
  const gone = (kind, before, now) => before.filter((x) => !now.includes(x)).map((x) => ({ kind, id: setId(x), set: x, name: `${s.sets.get(x).name} (deleted)`, deleted: true }));
  return [
    unitOf("tonight"),
    ...exerciseSets().map((x) => setUnit("eset", x)), ...gone("eset", s.esets, exerciseSets()), unitOf("eorder"),
    ...stretchSets().map((x) => setUnit("sset", x)), ...gone("sset", s.ssets, stretchSets()), unitOf("sorder"),
    unitOf("epool"), unitOf("spool"), unitOf("settings"), unitOf("rest"),
  ].filter(unitUnsaved);
}
const isDirty = () => unsavedUnits().length > 0;
const docUnsaved = () => !!saved && !!doc && saved.doc.whole !== sameText(toSave());
const settingsUnsaved = () => !!saved && saved.settings !== sameText(ownSettings());
// The unit of the page that is open: what the disk at its top and Ctrl+S save.
function openUnit() {
  if (editPage === "esets") return exerciseSets().length && !closed.esets ? setUnit("eset", exerciseSets()[ei]) : unitOf("eorder");
  if (editPage === "ssets") return stretchSets().length && !closed.ssets ? setUnit("sset", stretchSets()[si]) : unitOf("sorder");
  return unitOf({ workout: "tonight", epool: "epool", spool: "spool", settings: "settings", stats: "stats" }[editPage]);
}
function goToUnit(u) {
  if (u.kind === "eset" && !u.deleted) { ei = exerciseSets().indexOf(u.set); closed.esets = false; }
  if (u.kind === "sset" && !u.deleted) { si = stretchSets().indexOf(u.set); closed.ssets = false; }
  editPage = KIND_PAGE[u.kind];
  render();
}
// After any change: the status, each disk and the dots in the lists.
function markDirty() {
  if (!saving) setStatus(isDirty() ? "● unsaved changes" : "", isDirty() ? "dirty" : "");
  updateSaveBars();
}
// The disk, as fixed markup with nothing from the data in it.
function diskIcon() {
  const box = document.createElement("span");
  box.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true">'
    + '<path d="M4 4h13l3 3v13H4z"/><path d="M8 4v5h7V4"/><path d="M7 20v-7h10v7"/></svg>';
  return box.firstChild;
}
// A disk and, beside it, the other units it saves along («also saves: …»),
// or, when this unit has nothing to save, the ones that do («unsaved
// elsewhere: …»). getUnit is asked again at each redraw.
let saveBars = [];
function saveBar(getUnit, small, closable) {
  const bar = h("span", { class: "savebar" + (small ? " small" : "") });
  const draw = () => {
    const u = getUnit();
    const mine = unitUnsaved(u);
    const others = unsavedUnits().filter((x) => !covers(u, x));
    const names = others.map((x) => x.name);
    const tip = !mine ? `Nothing to save in ${u.name}` : `Save ${u.name}` + (names.length ? ` (also saves: ${names.join(", ")})` : "") + " (Ctrl+S)";
    // Workout now has no disk while its pick is saved: the pick saves itself.
    // The disk is there only when that could not be done.
    const itself = u.kind === "tonight" && (!mine || !!pickSaving);
    const pickStatus = () => h("span", { id: "pick-status", class: "pick-status" },
      pickSaving ? "saving…" : pickSavedAt ? `✓ saved ${pickSavedAt.toTimeString().slice(0, 5)}` : "");
    bar.replaceChildren(...[
      others.length && !small ? h("span", { class: "others", title: mine && !itself ? "The file is one document: the disk saves these too" : "Save them on their own page" },
        mine && !itself ? "also saves: " : "unsaved elsewhere: ",
        others.slice(0, 3).map((x, k) => [k ? ", " : "", x.deleted
          ? [h("span", {}, `${x.name} `), h("button", { class: "link", title: "Put it back in the list as it was last saved", disabled: saving, onclick: () => restoreDeleted(x) }, "restore")]
          : h("button", { class: "link", onclick: () => goToUnit(x) }, x.name)]),
        others.length > 3 ? ` and ${others.length - 3} more` : "") : null,
      itself ? pickStatus()
        : h("button", { class: "sheet disk" + (mine ? " unsaved" : ""), disabled: !mine || saving, title: tip, "aria-label": tip, onclick: () => save(undefined, u) }, diskIcon()),
      mine && (u.kind === "epool" || u.kind === "spool")
        ? h("button", { class: "discard-pool", disabled: saving, title: `Put ${u.name} back as it was last saved`, onclick: () => discardPool(u) }, "Discard changes")
        : null,
      closable ? (() => {
        const shutTip = mine ? `Close ${u.name}: asks whether to save or discard its changes` : `Close ${u.name}: open it again from the list`;
        return h("button", { class: "sheet shut", disabled: saving, title: shutTip, "aria-label": shutTip, onclick: () => closeUnit(u) }, "✕");
      })() : null,
    ].filter(Boolean));
  };
  saveBars.push(draw);
  draw();
  return bar;
}
function updateSaveBars() {
  for (const d of saveBars) d();
  const unsaved = new Set(unsavedUnits().map((x) => x.id));
  for (const li of document.querySelectorAll("aside li")) if (li._set) li.classList.toggle("unsaved", unsaved.has(setId(li._set)));
  // A deleted set is gone from the list once a save has written it.
  for (const li of document.querySelectorAll("li.deleted")) if (!unsaved.has(li._deletedId)) li.remove();
  // Restore waits while a save is on its way, as Discard does.
  for (const b of document.querySelectorAll("li.deleted button")) b.disabled = saving;
}
// ---------- the X on a set: close it, and Discard and Restore ----------
// A set is like a sheet: the X top right of it closes it from view, and the
// list beside it opens it again. A set with unsaved changes asks first:
// Save, Discard changes or Cancel. A pool cannot be closed. A deleted set
// stays in the list, struck through, with «Restore», until the next save.
const closed = { esets: false, ssets: false };
const SET_PICK = { eset: "exercise_set", sset: "stretch_set" };
const setList = (kind) => (kind === "eset" ? exerciseSets() : stretchSets());
function clampIndexes() {
  ei = Math.max(0, Math.min(ei, exerciseSets().length - 1));
  si = Math.max(0, Math.min(si, stretchSets().length - 1));
}
// Another set in the list already has this name: say so, and change nothing.
function nameTaken(list, set, name) {
  if (!list.some((x) => x !== set && norm(x.name) === norm(name))) return false;
  notice("error", `There is already one called '${name}'. Rename that one first.`);
  return true;
}
// The pick on Workout now as it was last saved.
const savedPick = (pick) => JSON.parse(saved.doc.tonight)?.[pick];
// The set the saved pick named, found by the set and not by its name, so a
// rename since or another set with that name now does not mislead it.
function savedPickSet(kind) {
  const name = savedPick(SET_PICK[kind]);
  return (kind === "eset" ? saved.doc.esets : saved.doc.ssets).find((x) => norm(saved.doc.sets.get(x).name) === norm(name));
}
// Whether the pick names a set in the list, or a reserved word.
function pickHolds(kind) {
  const value = norm(doc.tonight[SET_PICK[kind]]);
  return value === (kind === "eset" ? RANDOM_SET : NO_STRETCHES) || setList(kind).some((x) => norm(x.name) === value);
}
// The picked sets that were deleted, in order, each having passed the pick
// on to the next: per list, since the user's last own pick there. Restore
// picks a set again while it is in the chain, and cuts the chain there, so
// restoring in any order ends on the first; a rename or another delete
// meanwhile changes nothing. The user's own pick empties the chain.
const pickChain = { eset: [], sset: [] };
// The sets deleted from a list since the last save: struck through, each
// with «Restore».
function deletedItems(kind) {
  return unsavedUnits().filter((x) => x.deleted && x.kind === kind).map((d) => {
    const li = h("li", { class: "deleted", title: "Deleted. It is gone from the file at the next save." },
      h("s", {}, saved.doc.sets.get(d.set).name),
      h("button", { class: "link", title: "Put it back in the list as it was last saved", disabled: saving, onclick: () => restoreDeleted(d) }, "Restore"));
    li._deletedId = d.id;
    return li;
  });
}
// Discard: the set as it was last saved, and a set never saved is removed.
// The pick on Workout now follows the set's name, and goes back to the
// saved pick when the set it named is removed.
// After Discard, Restore or a new set has moved the pick, it goes the way
// the user's own pick goes: one that names sets the file holds is saved at
// once, alone, and savePick sees then whether it differs from the saved one
// (a save on its way may still change that); one that names a set never
// saved stays unsaved with the disk (sent alone, it would be refused).
function pickMoved(before) {
  if (before === sameText(doc.tonight)) return;
  const file = JSON.parse(saved.doc.json);
  const holds = (list, name, reserved) => norm(name) === reserved || (list || []).some((x) => norm(x.name) === norm(name));
  if (holds(file.exercise_sets, doc.tonight.exercise_set, RANDOM_SET) && holds(file.stretch_sets, doc.tonight.stretch_set, NO_STRETCHES)) savePickSoon();
}
function revertUnit(u) {
  // During a save the saved copy is not yet what the save sends.
  if (saving) return false;
  const list = setList(u.kind), pick = SET_PICK[u.kind];
  const pickBefore = sameText(doc.tonight);
  const was = saved.doc.sets.get(u.set);
  const picked = norm(doc.tonight[pick]) === norm(u.set.name);
  if (!was) {
    list.splice(list.indexOf(u.set), 1);
    if (picked && list.length) {
      const back = savedPickSet(u.kind);
      doc.tonight[pick] = (back && list.includes(back) ? back : list[0]).name;
    }
  } else {
    if (nameTaken(list, u.set, was.copy.name)) return false;
    if (picked) doc.tonight[pick] = was.copy.name;
    // In place, so the set stays the same unit.
    for (const k of Object.keys(u.set)) delete u.set[k];
    Object.assign(u.set, structuredClone(was.copy));
  }
  clampIndexes();
  markDirty();
  pickMoved(pickBefore);
  return true;
}
// Restore: a deleted set goes back as it was last saved, at its place among
// the sets it was saved with.
function restoreDeleted(d) {
  if (saving) return;  // as revertUnit
  const list = setList(d.kind);
  const was = saved.doc.sets.get(d.set);
  // A save since has written the deletion: there is nothing to restore.
  if (!was || list.includes(d.set) || !(d.kind === "eset" ? saved.doc.esets : saved.doc.ssets).includes(d.set)) { render(); return; }
  if (nameTaken(list, d.set, was.copy.name)) return;
  const pickBefore = sameText(doc.tonight);
  // It is picked again when the pick still holds what its Delete put there,
  // or names no set at all; a set the user picked since is kept.
  const pick = SET_PICK[d.kind];
  const at = pickChain[d.kind].indexOf(d.set);
  const repick = !pickHolds(d.kind) || at >= 0;
  if (at >= 0) pickChain[d.kind].splice(at);
  const before = d.kind === "eset" ? saved.doc.esets : saved.doc.ssets;
  const next = before.slice(before.indexOf(d.set) + 1).find((x) => list.includes(x));
  for (const k of Object.keys(d.set)) delete d.set[k];
  Object.assign(d.set, structuredClone(was.copy));
  list.splice(next ? list.indexOf(next) : list.length, 0, d.set);
  if (repick) doc.tonight[pick] = d.set.name;
  if (d.kind === "eset") ei = list.indexOf(d.set); else si = list.indexOf(d.set);
  markDirty();
  render();
  pickMoved(pickBefore);
}
function closeUnit(u) {
  if (saving) return;  // as revertUnit
  const page = KIND_PAGE[u.kind];
  const shut = () => { closed[page] = true; render(); };
  if (!unitUnsaved(u)) { shut(); return; }
  const isNew = !saved.doc.sets.has(u.set);
  const also = unsavedUnits().filter((x) => !covers(u, x)).map((x) => x.name);
  // A modal box: the page behind it takes no clicks or keys until it is
  // gone, and the focus goes back where it was when it is cancelled.
  const back = document.activeElement;
  const done = () => { const box = $("#ask-close"); if (box) box.remove(); $("#app").inert = false; };
  const cancel = () => { done(); if (back && back.isConnected) back.focus(); };
  // A save on its way (the pick saving itself) has its answer first, so
  // the saved copy is what the file holds: then the choice is made. With
  // no save on its way, the choice is made at once.
  const afterSaves = async () => { while (saving) await saveEnded(); };
  const saveButton = h("button", { class: "primary", title: also.length ? `Also saves: ${also.join(", ")}` : `Save ${u.name}`,
    onclick: async () => { done(); if (saving) await afterSaves(); if (!unitUnsaved(u) || await save(undefined, u)) shut(); } }, "Save");
  const box = h("div", { id: "ask-close", onclick: (e) => { if (e.target.id === "ask-close") cancel(); } },
    h("div", { class: "box", role: "dialog", "aria-modal": "true", "aria-label": `Close ${u.name}` },
      h("h3", {}, `Close '${u.name}'?`),
      h("p", {}, isNew ? "It is new and was never saved. Discard removes it." : "It has unsaved changes."),
      also.length ? h("p", {}, `Save also saves: ${also.join(", ")}. The file is one document.`) : null,
      h("div", { class: "choices" },
        h("button", { onclick: cancel, title: "Leave it open, as it is" }, "Cancel"),
        h("button", { title: isNew ? `Remove ${u.name}` : `Put ${u.name} back as it was last saved, and close it`,
          onclick: async () => { done(); if (saving) await afterSaves(); if (!unitUnsaved(u) || revertUnit(u)) shut(); } }, "Discard changes"),
        saveButton)));
  box._cancel = cancel;
  // Tab stays among the box's own buttons.
  box.addEventListener("keydown", (e) => {
    if (e.key !== "Tab") return;
    const buttons = [...box.querySelectorAll("button")];
    const i = buttons.indexOf(document.activeElement);
    e.preventDefault();
    buttons[(i + (e.shiftKey ? buttons.length - 1 : 1)) % buttons.length].focus();
  });
  $("#app").inert = true;
  document.body.append(box);
  saveButton.focus();
}
// A pool cannot be closed, so its changes are discarded by a button of its
// own beside its disk, after a question.
function discardPool(u) {
  // During a save the saved copy is not yet what the save sends.
  if (saving || !unitUnsaved(u) || !confirm(`Discard your changes to ${u.name}? It goes back to how it was last saved.`)) return;
  const pool = u.kind === "epool" ? exercisePool() : stretchPool();
  pool.splice(0, pool.length, ...structuredClone(saved.doc.poolCopies[u.kind]));
  markDirty();
  render();
}
function closedSheet(what) {
  return h("div", { class: "closed-sheet" }, h("b", {}, what), "← Open one from the list.");
}
// Ctrl+S: the disk of the open page; on a page of sets whose open set has
// nothing to save, the disk of the list.
function saveOpenUnit() {
  const u = openUnit();
  if (unitUnsaved(u)) { save(undefined, u); return; }
  const list = { esets: "eorder", ssets: "sorder" }[editPage];
  if (list && unitUnsaved(unitOf(list))) { save(undefined, unitOf(list)); return; }
  const others = unsavedUnits().map((x) => x.name);
  notice("ok", `Nothing to save in ${u.name}.`, others.length ? ` Unsaved elsewhere: ${others.join(", ")}.` : "");
}
// A message under the bar. Built from nodes, never from HTML, so a name or a
// server message is shown as text.
function notice(kind, ...kids) {
  const n = $("#notice");
  if (!n) return;
  $("#notice-text").replaceChildren(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  n.className = kind || "";
  n.hidden = false;
}
function hideNotice() { const n = $("#notice"); if (n) n.hidden = true; }
// ---------- «No stretch after» on the last row ----------
// The last row of an exercise set has the tick by itself, and you can take it
// off. The tick belongs to the last place: when another row becomes last, it
// moves there. Taken off, the file says false, and it stays off; with nothing
// said (a set from before), the new last row gets it. This runs only when
// another row becomes last, so a set that is only opened never changes.
//
// placedTicks: the rows ticked here and not by the user. ownTicks: the rows
// that had a tick of their own before they became last, which they keep, each
// with whether the last place had its tick taken off then.
const placedTicks = new WeakSet(), ownTicks = new WeakMap();
// The rows a tick the user knew has moved from: they say so until a save.
const tickMovedFrom = new Set();
function tickAsLast(row) { row.no_stretch_after = true; placedTicks.add(row); return row; }
function lastRowTick(rows, was) {
  const now = rows[rows.length - 1];
  if (!now || now === was || !exerciseSets().some((s) => s.rows === rows)) return;
  const off = !!was && (ownTicks.has(was) ? ownTicks.get(was) : was.no_stretch_after === false);
  if (was && !ownTicks.has(was)) {
    if (was.no_stretch_after === true && !placedTicks.has(was) && rows.includes(was)) tickMovedFrom.add(was);
    delete was.no_stretch_after;
  }
  const back = tickMovedFrom.delete(now);  // last again: the tick the user knew
  if (now.no_stretch_after === true) ownTicks.set(now, off);
  else if (off) now.no_stretch_after = false;
  else if (back) now.no_stretch_after = true;
  else tickAsLast(now);
}
function setTick(row, on, last) {
  placedTicks.delete(row); ownTicks.delete(row);
  tickMovedFrom.delete(row);
  if (on) row.no_stretch_after = true;
  else if (last) row.no_stretch_after = false;
  else delete row.no_stretch_after;
}
// What the box alone does not say, beside the row.
function tickNote(row, last) {
  if (tickMovedFrom.has(row)) return "the tick moved to the last row";
  return last && row.no_stretch_after !== true && !stretchesAtTheEnd() ? "no stretching here: turned off in Settings" : "";
}
function moveItem(list, from, to) {
  const last = list[list.length - 1];
  if (to > from) to--;
  const [item] = list.splice(from, 1);
  list.splice(to, 0, item);
  lastRowTick(list, last);
  markDirty();
  return item;
}
function uniqueName(base, list) {
  const taken = new Set(list.map((b) => norm(b.name)));
  let name = base, n = 2;
  while (taken.has(norm(name))) name = `${base} ${n++}`;
  return name;
}

// =====================================================================
// Workout now: the pick. One exercise set, one stretch set and, in Advanced
// mode, a factor on every stretch's chance. Saved into tonight.
// =====================================================================
const tonightScale = () => {
  const v = doc.tonight.stretch_scale;
  return typeof v === "number" && Number.isFinite(v) ? v : 1;
};
function findSet(list, name) { return list.find((x) => norm(x.name) === norm(name)); }
// The user's own pick on Workout now (see pickChain): it saves itself.
function setPick(key, value) { doc.tonight[key] = value; pickChain[key === "exercise_set" ? "eset" : "sset"] = []; markDirty(); render(); savePickSoon(); }
// ---------- the pick saves itself ----------
// A change of the pick (a set, the scale) is saved at once, and alone: what
// is sent is the file as last saved with the new pick in it, so nothing else
// that is unsaved here goes along. It never writes over a file that changed
// (409), and a saved copy the pick does not fit (422) is not saved either:
// the pick then stays unsaved, with the disk and its dot, and a notice says why.
let pickSaving = null, pickQueued = false, pickSavedAt = null, pickNotice = null;
// A save that gets no answer gives up after this long, so nothing waits on
// it for ever.
let saveTimeoutMs = 15000;
const saveSignal = () => AbortSignal.timeout(saveTimeoutMs);
// Why a save got no answer: the editor is gone, or it took too long.
const timedOut = (e) => !!e && (e.name === "TimeoutError" || e.name === "AbortError");
function noAnswer(e) {
  if (timedOut(e)) {
    return `The editor did not answer within ${Math.round(saveTimeoutMs / 1000)} seconds, so the page stopped waiting. It may still have been saved: when the next save says the file changed, read the file again. Keep this page open, so your changes are not lost.`;
  }
  return "The editor does not answer. It may have been closed: start it again. Keep this page open, so your changes are not lost.";
}
// ---------- a request that carries the token ----------
// The editor refuses (403) a request with an old token before it does
// anything. Then it has as a rule been started again under this page, and the
// new token stands in its own page, which only a page from the same address
// can read. ask() fetches it and sends the request once more, once only. A
// save still names the version of the file this page read, so a file that has
// changed meanwhile is refused as always (409). An answer that is still 403
// has the reason, for the user, in its refusal.
async function ask(url, options = {}) {
  const send = () => fetch(url, {
    ...options,
    ...(options.limited ? { signal: saveSignal() } : {}),
    headers: { ...options.headers, "X-Edit-Token": token },
  });
  const used = token;
  let res = await send();
  if (res.status !== 403) return res;
  let refusal = await renewToken(used);
  if (!refusal) {
    res = await send();
    if (res.status !== 403) return res;
    refusal = "The editor refuses this page with its new token too. Try again, or start the editor again.";
  }
  res.refusal = refusal + stillHere();
  return res;
}
// Takes over the token of the editor that answers now. Null when it did, else
// why not. used is the token that was refused: another request may have taken
// over the new one meanwhile, and then it is new for this one too. Never from
// an editor with another workout file than the one this page shows: two
// HomeGym folders use the same address, and two new files can be alike to the
// byte, so the version alone does not tell them apart.
async function renewToken(used) {
  let page;
  try {
    const res = await fetch("/", { cache: "no-store", signal: saveSignal() });
    if (!res.ok) throw new Error(`the editor answered ${res.status}`);
    page = new DOMParser().parseFromString(await res.text(), "text/html");
  } catch {
    return "The editor has probably been started again, and its page could not be read. Try again in a moment.";
  }
  const meta = (name) => (page.querySelector(`meta[name="${name}"]`) || {}).content || "";
  const file = meta("edit-file");
  if (!file || file !== docPath) return otherFile(file);
  const now = meta("edit-token");
  if (!now || now === used) return "The editor refuses this page, and has no new token for it. Try again, or start the editor again.";
  token = now;
  return null;
}
const otherFile = (file) => (file ? `The editor that answers now has another workout file, ${file}.` : "The editor that answers now does not tell which workout file it has.")
  + ` This page shows ${docPath}. Stop that editor, start the one for this file, and try again.`;
const stillHere = () => isDirty() ? " Your unsaved changes are still on this page: keep it open, and do not reload it." : "";
function savePickSoon() {
  // Another save is on its way: the pick goes when its answer is in.
  if (saving) { pickQueued = true; return; }
  // A pick that waited starts inside the one before it, before that one's
  // finally: only the newest clears the mark.
  const p = savePick().finally(() => { if (pickSaving === p) pickSaving = null; updateSaveBars(); });
  pickSaving = p;
  updateSaveBars();
}
async function savePick() {
  if (!doc || !saved || !unitUnsaved(unitOf("tonight"))) return true;
  saving = true;
  // Whatever happens below, the save ends: saving never stays on.
  let ended = false;
  const finish = (ok) => { ended = true; finishSave(ok); };
  try {
  setStatus("Saving…");
  const out = JSON.parse(saved.doc.json);
  out.tonight = toSave().tonight;
  const sentTonight = sameText(doc.tonight);
  const failed = (...kids) => {
    notice("error", ...kids, h("p", { id: "pick-unsaved" }, `Your pick is still here, unsaved. The disk on ${W("workout")} now saves it with the rest.`));
    pickNotice = $("#notice-text").firstChild;
  };
  let res, body;
  try {
    res = await ask("/api/doc", {
      method: "PUT", limited: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version, doc: out }),
    });
    body = await readBody(res);
  } catch (e) {
    finish();
    failed(h("b", {}, "The pick was not saved. "), noAnswer(e));
    return false;
  }
  const j = body.json || {};
  if (res.status === 200) {
    version = j.version ?? version;
    saved.doc.json = JSON.stringify(out);
    saved.doc.tonight = sentTonight;
    saved.doc.whole = sameText(out);
    pickSavedAt = new Date();
    // A notice about a pick that was not saved has had its day.
    if (pickNotice && $("#notice-text") && $("#notice-text").firstChild === pickNotice) hideNotice();
    pickNotice = null;
    finish(true);
    if (!isDirty()) setStatus(`Saved ${pickSavedAt.toTimeString().slice(0, 5)}`);
    return true;
  }
  if (res.status === 409 && j.version) {
    // Said at once; what changed the file is asked for before the save ends,
    // so nothing else is saved meanwhile.
    failed(h("b", {}, "The pick was not saved: the workout file changed after this page read it. "), "Looking for what changed it…");
    await checkSession();
  }
  finish();
  if (res.status === 409 && (j.version === null || j.version === undefined)) {
    failed(h("b", {}, "The pick was not saved. "), "The workout file was removed after this page read it.");
  } else if (res.status === 409) {
    // Never written over: the file on disk is someone else's newer one.
    const times = missedTimes();
    failed(h("b", {}, `The pick was not saved: ${times.length ? changedBySession(j.version) : "the workout file changed after this page read it"}. `),
      times.length ? [h("div", { class: "session-times" }, someTimes(times)), "Nothing was written."]
        : "A session that ended, or another window or program, has saved it since. Nothing was written.",
      h("div", { class: "actions" },
        h("button", { onclick: () => { if (confirm("Reload the file? This discards your changes here.")) { hideNotice(); load(); } } }, "Reload the file (discards your changes here)")));
  } else if (res.status === 422 && Array.isArray(j.errors)) {
    failed(h("b", {}, "The pick was not saved. "), "It is saved alone, into the file as last saved, and does not fit there:", errorList(j.errors));
  } else if (res.status === 403) {
    failed(h("b", {}, "The pick was not saved: the editor refused this page. "), res.refusal);
  } else {
    failed(h("b", {}, "The pick was not saved. "), `The editor answered ${res.status}: ${j.error || body.text.slice(0, 300)}`);
  }
  return false;
  } catch (e) {
    if (!ended) finish();
    notice("error", h("b", {}, "The pick was not saved. "), `The page failed: ${e}`);
    return false;
  } finally {
    if (!ended) finish();
  }
}
// What the scale in the field means, in a few words under it.
function scaleMeans(v) {
  if (v === 1) return "1 = as the set says";
  if (v === 0) return `0 = no ${w("stretch", 2)}`;
  // Too small to show rounded: written out, never as 1e-7.
  if (v < 0.0005) return `${v.toLocaleString("en-US", { maximumSignificantDigits: 3, useGrouping: false })} = almost never`;
  if (v < 1) return `${scaleText(v)} = ${scaleText(v)} as often as the set says`;
  return `${scaleText(v)} = ${scaleText(v)} times as often (at most every time)`;
}
function setScale(v) {
  if (v === 1 && !("stretch_scale" in doc.tonight)) return;
  if (v === 1) delete doc.tonight.stretch_scale; else doc.tonight.stretch_scale = v;
  markDirty(); render(); savePickSoon();
}
function pickSelect(list, current, reserved, reservedLabel) {
  const names = list.map((s) => s.name);
  const known = names.some((n) => norm(n) === norm(current)) || norm(current) === reserved;
  const sel = h("select", { title: "The pick is saved when you change it; your other changes are not saved with it" },
    known ? null : h("option", { value: current }, `${current} (not found)`),
    names.map((n) => h("option", { value: n }, n)),
    h("option", { value: reserved }, reservedLabel));
  const match = names.find((n) => norm(n) === norm(current));
  sel.value = match ?? (norm(current) === reserved ? reserved : current);
  return sel;
}
function renderWorkoutPage(main) {
  const t = doc.tonight;
  const es = pickSelect(exerciseSets(), t.exercise_set, RANDOM_SET, "random: pick one for me");
  es.addEventListener("change", () => setPick("exercise_set", es.value));
  const ss = pickSelect(stretchSets(), t.stretch_set, NO_STRETCHES, "none: no stretching");
  ss.addEventListener("change", () => setPick("stretch_set", ss.value));
  const set = findSet(exerciseSets(), t.exercise_set);
  const sset = norm(t.stretch_set) === NO_STRETCHES ? null : findSet(stretchSets(), t.stretch_set);
  const total = set ? exerciseSetTotal(set).sum : null;
  const eText = set ? `${count(set.rows.length, "exercise")}, about ${minutes(total)}.`
    : norm(t.exercise_set) === RANDOM_SET ? `One of the ${w("exerciseSet", 2)} is picked when the session starts.`
    : `There is no ${w("exerciseSet")} with this name.`;
  const sText = sset ? `About ${minutes(stretchSetExpected(sset, tonightScale()))} of stretching, fitted into the rests.`
    : norm(t.stretch_set) === NO_STRETCHES ? "Rest without stretching." : `There is no ${w("stretchSet")} with this name.`;
  const editLink = (list, s, page, setIndex) => s
    ? h("button", { class: "link", onclick: () => { setIndex(list.indexOf(s)); closed[page] = false; editPage = page; render(); } }, "Edit it →") : null;
  const scale = h("input", { value: scaleText(tonightScale()), title: "A number from 0, or a fraction such as 1/3" });
  scale.addEventListener("change", () => {
    const v = parseNumber(scale.value);
    if (v === null || Number.isNaN(v)) { scale.classList.add("bad"); return; }
    setScale(v);
  });
  const presets = h("span", { class: "presets" }, SCALE_PRESETS.map((v) => h("button", {
    class: Math.abs(tonightScale() - v) < 1e-9 ? "on" : "", onclick: () => setScale(v),
  }, `× ${scaleText(v)}`)));
  // Advanced mode: the scale reads as part of the pick, «exercise set +
  // stretch set × 1/3», not as a line of its own. It is called «Scale», so
  // it is not mixed up with the Frequency column of a stretch set.
  main._class = details ? "pick with-scale" : "pick";
  main.append(
    h("div", { class: "pair" },
      h("div", {}, h("label", {}, W("exerciseSet")), es, h("div", { class: "summary" }, eText, " ", editLink(exerciseSets(), set, "esets", (i) => { ei = i; }))),
      h("div", { class: "plus" }, "+"),
      h("div", {}, h("label", {}, W("stretchSet")), ss, h("div", { class: "summary" }, sText, " ", editLink(stretchSets(), sset, "ssets", (i) => { si = i; }))),
      details ? h("div", { class: "plus" }, "×") : null,
      details
        ? h("div", { class: "scale" }, h("label", { title: `Multiplies how often every ${w("stretch")} in the set comes` }, "Scale"), scale, presets,
            h("div", { class: "summary", id: "scale-means", title: "1 = as the set says · 1/3 = a third as often · 1/10 = seldom · above 1 = more often (a chance stops at always)" }, scaleMeans(tonightScale())))
        : null),
    startButton(),
    h("div", { class: "finish", id: "start-note" }, sessionRunning ? `${SESSION_RUNNING}. Start the next one when it is over.` : `Saves first, then starts the ${w("workout")}.`),
    total !== null ? h("div", { class: "finish" }, `It would finish about ${clockAt(total)} if it started now.`) : null,
    logNoteLine());
}

// =====================================================================
// One screen with tabs: Workout now top left, the four edit tabs top right.
// =====================================================================
const EDIT_PAGES = [
  { key: "workout", label: () => `${W("workout")} now`, render: renderWorkoutPage },
  { key: "esets", label: () => W("exerciseSet", 2), render: renderExerciseSets },
  { key: "ssets", label: () => W("stretchSet", 2), render: renderStretchSets },
  { key: "epool", label: () => W("exercise", 2), render: renderExercisePool },
  { key: "spool", label: () => W("stretch", 2), render: renderStretchPool },
  // Not a tab: it opens from the gear.
  { key: "settings", label: () => "Settings", render: renderSettings, gear: true },
  // Not a tab: it opens from the graph button (stats_page.py).
  { key: "stats", label: () => "Stats", render: renderStats, gear: true },
];
function renderApp(app) {
  const main = h("div", {});
  // The native append writes a null child as the text "null"; skip empty
  // children the way h() does.
  main.append = (...kids) => Element.prototype.append.apply(main, kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
  const card = h("div", { class: "card" }, main);
  const tab = (p) => h("button", { class: p.key === editPage ? "active" : "", onclick: () => { editPage = p.key; render(); } }, p.label());
  app.append(
    // The one place that shows which file is open: on the row itself, which is
    // always there to point at (the status is empty at rest).
    h("div", { class: "bar", title: docPath ? `This page edits ${docPath}` : null },
      h("nav", { class: "main" }, tab(EDIT_PAGES[0])),
      h("nav", { class: "edit" }, EDIT_PAGES.slice(1).filter((p) => !p.gear).map(tab)),
      h("div", { class: "right" },
        h("span", { id: "status", class: isDirty() ? "dirty" : "" }, saving ? "Saving…" : isDirty() ? "● unsaved changes" : ""),
        advancedToggle(),
        editPage === "workout" ? null : toStartButton(),
        statsButton(),
        h("button", { id: "help", class: "help", "aria-label": "How it works", title: "How it works: a short demo", onclick: openDemo }, "?"),
        h("button", { id: "gear", class: "gear" + (editPage === "settings" ? " on" : ""), "aria-label": "Settings",
          title: "Settings: the voice and the defaults",
          onclick: () => { editPage = editPage === "settings" ? "workout" : "settings"; render(); } }, "⚙"),
        h("button", { id: "quit", class: "quit", "aria-label": "Stop HomeGym",
          title: `Stop HomeGym. A ${w("workout")} that runs is cancelled too.`, disabled: quitting, onclick: quitHomeGym }, "✕"))),
    h("div", { class: "session-note", id: "session-note", hidden: !sessionRunning }, SESSION_NOTE),
    sessionBox(),
    h("div", { id: "notice", hidden: true }, h("div", { id: "notice-text" }), h("button", { class: "icon", title: "Close", onclick: hideNotice }, "✕")),
    card);
  EDIT_PAGES.find((p) => p.key === editPage).render(main);
  // The disk of the open page, top right. A set page has it beside the
  // set's name instead.
  if (!main._disk) main.prepend(h("div", { class: "sheet-bar" }, saveBar(openUnit)));
  if (main._class) card.classList.add(...main._class.split(" "));
  // A page about one set out of many gets the list of sets beside it.
  if (main._aside) { card.classList.add("wide"); card.replaceChildren(h("div", { class: "split" }, main._aside, main)); }
}

// =====================================================================
// «?» far right opens «How it works»: a small moving picture of the editor
// with a pointer, in four calm steps that loop. It is a picture only: plain
// DOM and CSS, it reads a few names from the file to look familiar, and it
// changes nothing, saves nothing and asks the server for nothing.
// =====================================================================
const DEMO_STEPS = [
  () => `${W("exerciseSet", 2)}: make a new set and give it a name.`,
  () => `Add ${w("exercise", 2)}. Each takes its usual time from ${W("exercise", 2)} (faint); type a time to give this set its own (bright). Then save: the disk.`,
  () => `${W("workout")} now: pick your new set and a ${w("stretchSet")}, and press Start. Your pick is remembered by itself.`,
  () => `You train while the session runs: the PC says each name and counts down, and ${w("stretch", 2)} fill the rests.`,
];
const DEMO_SET = "My new set";
const DEMO_STOP = {};
let demoRun = 0, demoPaused = false, demo = null;
function openDemo() {
  closeDemo();
  // Where the keyboard was, so it gets back there when the demo closes.
  const back = document.activeElement;
  const named = (list) => (list || []).filter((x) => x && !blank(x.name));
  const sets = named(exerciseSets()).slice(0, 3).map((x) => x.name);
  if (!sets.length) sets.push("Monday");
  // Three exercises with a usual time, so the faint times are the file's own.
  const pool = named(exercisePool()).filter((d) => !blank(d.time) && String(d.name).length < 26);
  const shown = (t) => { const secs = parseTime(t); return secs === null || Number.isNaN(secs) ? String(t) : fmt(secs); };
  const exercises = [...pool.map((d) => ({ name: d.name, time: shown(d.time) })),
    { name: "push-ups", time: "1:00" }, { name: "squats", time: "1:30" }, { name: "plank", time: "0:45" }].slice(0, 3);
  const ssets = named(stretchSets());
  const sset = ssets.find((x) => norm(x.name) === norm(doc.tonight.stretch_set)) || ssets[0] || { name: "Stretches", rows: [] };
  const plain = named(sset.rows).find((r) => !/\/\/|&&|\[/.test(r.name) && String(r.name).length < 24);
  const stretchRow = plain ? plain.name : "stretch your back";
  const el = (cls, ...kids) => h("div", { class: cls }, ...kids);
  const tabs = [W("exerciseSet", 2), W("stretchSet", 2), W("exercise", 2), W("stretch", 2)].map((t) => h("span", { class: "t" }, t));
  const nodes = {
    workoutTab: h("span", { class: "t" }, `${W("workout")} now`), tabs,
    status: h("span", { class: "mstatus" }), disk: h("span", { class: "mdisk", title: "Save" }),
    eSel: el("msel", sets[0]), sSel: el("msel", "none: no stretching"), big: el("mbig", `▶  Start ${w("workout")}`),
    setList: el("list", sets.map((n) => h("div", {}, n))), newSet: h("span", { class: "mlink" }, "+ new set"),
    setName: el("msetname"), rowsBox: el("mrows"), addRow: h("span", { class: "mlink" }, `+ Add ${w("exercise")}`),
    name: el("name"), count: h("span", {}, "0:00"), list: el("mlist"), cursor: el("mcursor"),
  };
  const pages = {
    workout: el("mpage", el("mpick", h("div", {}, h("label", {}, W("exerciseSet")), nodes.eSel), h("div", {}, h("label", {}, W("stretchSet")), nodes.sSel)), nodes.big),
    set: el("mpage", el("mset", h("div", {}, nodes.setList, nodes.newSet), h("div", {}, el("msethead", nodes.setName, nodes.disk), nodes.rowsBox, nodes.addRow))),
    session: el("mpage msession", nodes.name, h("div", {}, h("span", { class: "countrow" }, nodes.count)), nodes.list),
  };
  const mini = el("mini",
    el("mbar", nodes.workoutTab, h("span", { class: "mid" }, tabs),
      h("span", { class: "r" }, nodes.status, h("span", { class: "mbtn round" }, "?"), h("span", { class: "mbtn round" }, "⚙"))),
    pages.workout, pages.set, pages.session, nodes.cursor);
  const caption = el("caption");
  const dots = el("dots", DEMO_STEPS.map((_, i) => h("button", { title: `Step ${i + 1}`, "aria-label": `Step ${i + 1}`, onclick: () => runDemo(i) })));
  // With reduced motion asked for, nothing moves until Play is pressed.
  demoPaused = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const pauseText = () => (demoPaused ? "▶ Play" : "❚❚ Pause");
  const pause = h("button", { id: "demo-pause", onclick: () => { demoPaused = !demoPaused; pause.textContent = pauseText(); } }, pauseText());
  const box = h("div", { id: "demo", onclick: (e) => { if (e.target === box) closeDemo(); } },
    h("div", { class: "panel", role: "dialog", "aria-modal": "true", "aria-label": "How it works" },
      el("head", h("b", {}, "How it works"), h("button", { class: "icon", id: "demo-close", title: "Close (Esc)", onclick: closeDemo }, "✕")),
      mini, caption, el("controls", dots, pause)));
  document.body.append(box);
  // The page behind is out of reach while the demo is open: no Tab into it,
  // and no key there that edits or saves.
  $("#app").inert = true;
  box.querySelector("#demo-close").focus();
  demo = { nodes, pages, mini, caption, dots, exercises, stretchSet: sset.name, stretchRow, sets, back };
  runDemo(0);
}
function closeDemo() {
  demoRun++;
  if (!demo) return;
  const { back } = demo;
  demo = null;
  document.getElementById("demo")?.remove();
  $("#app").inert = false;
  // Back to where the keyboard was; after a re-render that button is gone,
  // and «?» is its place.
  const to = back && back.isConnected && back !== document.body ? back : $("#help");
  if (to) to.focus();
}
async function runDemo(from) {
  const run = ++demoRun;
  const { nodes, pages, mini, caption, dots, exercises, stretchSet, stretchRow, sets } = demo;
  const el = (cls, ...kids) => h("div", { class: cls }, ...kids);
  const wait = async (ms) => {
    for (let t = 0; t < ms; t += 50) {
      if (run !== demoRun) throw DEMO_STOP;
      await new Promise((r) => setTimeout(r, 50));
      if (demoPaused) t -= 50;
    }
    if (run !== demoRun) throw DEMO_STOP;
  };
  const show = (page) => { for (const [k, p] of Object.entries(pages)) p.classList.toggle("on", k === page); mini.classList.toggle("insession", page === "session"); };
  const tabOn = (t) => { nodes.workoutTab.classList.toggle("on", t === nodes.workoutTab); nodes.tabs.forEach((x) => x.classList.toggle("on", x === t)); };
  const point = async (target) => {
    const m = mini.getBoundingClientRect(), r = target.getBoundingClientRect();
    nodes.cursor.style.left = `${r.left - m.left + r.width / 2}px`;
    nodes.cursor.style.top = `${r.top - m.top + r.height / 2}px`;
    await wait(900);
  };
  const click = async (target) => {
    await point(target);
    nodes.cursor.classList.remove("click"); void nodes.cursor.offsetWidth; nodes.cursor.classList.add("click");
    target.classList.add("press");
    await wait(300);
    target.classList.remove("press");
  };
  const type = async (node, text) => { for (let i = 1; i <= text.length; i += 2) { node.textContent = text.slice(0, i); await wait(70); } node.textContent = text; };
  const unsaved = (on) => { nodes.disk.classList.toggle("unsaved", on); };
  const newSetEntry = () => {
    const there = nodes.setList.querySelector(".newone");
    if (there) return there;
    nodes.setList.querySelectorAll("div").forEach((d) => d.classList.remove("on"));
    const d = h("div", { class: "on newone" }); nodes.setList.append(d); return d;
  };
  const addExerciseRow = (ex, own) => {
    const t = h("span", { class: "mtime" + (own ? " own" : "") }, own || ex.time);
    const name = h("span", {}, ex.name);
    nodes.rowsBox.append(el("mrow", name, t)); return { name, t };
  };
  const reset = () => {
    show("set"); tabOn(nodes.tabs[0]);
    nodes.setList.querySelector(".newone")?.remove();
    nodes.setList.querySelectorAll("div").forEach((d, i) => d.classList.toggle("on", i === 0));
    nodes.setName.textContent = sets[0]; nodes.rowsBox.replaceChildren(); nodes.addRow.style.visibility = "hidden";
    nodes.eSel.textContent = sets[0]; nodes.sSel.textContent = "none: no stretching";
    nodes.status.textContent = ""; unsaved(false);
    nodes.cursor.style.left = "50%"; nodes.cursor.style.top = "75%";
  };
  // What the session shows: two exercises, and a stretch in the rest between.
  const timeline = () => [
    { label: exercises[0].name, secs: 6 },
    { label: stretchRow, secs: 4, sub: true },
    { label: exercises[1].name, secs: 5 },
  ];
  // Jumping to a later step: put the picture where that step starts, at once.
  const prepare = (i) => {
    reset();
    if (i >= 1) {
      newSetEntry().textContent = DEMO_SET; nodes.setName.textContent = DEMO_SET; nodes.addRow.style.visibility = "visible";
      unsaved(true);
    }
    if (i >= 2) {
      exercises.forEach((ex, k) => addExerciseRow(ex, k === exercises.length - 1 ? "1:30" : null));
      unsaved(false);
    }
    if (i >= 3) { tabOn(nodes.workoutTab); show("workout"); nodes.eSel.textContent = DEMO_SET; nodes.sSel.textContent = stretchSet; }
  };
  const steps = [
    async () => {
      reset(); await wait(600);
      await click(nodes.newSet);
      const entry = newSetEntry();
      nodes.setName.textContent = ""; nodes.addRow.style.visibility = "visible";
      await wait(300);
      await type(nodes.setName, DEMO_SET); entry.textContent = DEMO_SET;
      unsaved(true);
      await wait(1400);
    },
    async () => {
      for (const ex of exercises) {
        await click(nodes.addRow);
        const { name, t } = addExerciseRow({ name: "", time: "" });
        await type(name, ex.name);
        t.textContent = ex.time; await wait(500);
      }
      // The last one gets its own time in this set.
      const last = nodes.rowsBox.lastChild.querySelector(".mtime");
      await click(last); await wait(200);
      for (const typed of ["1:", "1:3", "1:30"]) { last.textContent = typed; await wait(200); }
      last.classList.add("own");
      await wait(700);
      await click(nodes.disk); await wait(200);
      unsaved(false); nodes.status.textContent = "✓ saved";
      await wait(1500);
    },
    async () => {
      await click(nodes.workoutTab);
      tabOn(nodes.workoutTab); nodes.status.textContent = ""; show("workout"); await wait(600);
      await click(nodes.eSel); await wait(250); nodes.eSel.textContent = DEMO_SET;
      nodes.status.textContent = "✓ saved"; await wait(600);
      await click(nodes.sSel); await wait(250); nodes.sSel.textContent = stretchSet;
      nodes.status.textContent = "✓ saved"; await wait(900);
      await click(nodes.big); await wait(300);
    },
    async () => {
      nodes.status.textContent = ""; show("session");
      nodes.cursor.style.left = "110%";  // nothing to click while you train
      const items = timeline();
      const lines = items.map((x) => el("mline", h("span", { class: "mk" }), h("span", { class: "mn" + (x.sub ? " sub" : "") }, x.sub ? `(${w("stretch")}) ${x.label}` : x.label)));
      nodes.list.replaceChildren(...lines);
      for (let i = 0; i < items.length; i++) {
        lines.forEach((l, k) => { l.classList.toggle("on", k === i); l.classList.toggle("done", k < i); });
        nodes.name.textContent = items[i].label;
        nodes.name.classList.toggle("sub", !!items[i].sub);
        for (let left = items[i].secs; left >= 1; left--) { nodes.count.textContent = fmt(left); await wait(700); }
      }
      await wait(700);
    },
  ];
  try {
    for (let i = from, first = true; ; i = (i + 1) % steps.length, first = false) {
      if (first) prepare(i);
      mini.dataset.step = String(i + 1);
      caption.replaceChildren(h("span", { class: "n" }, `${i + 1}/${steps.length}`), DEMO_STEPS[i]());
      [...dots.children].forEach((d, k) => d.classList.toggle("on", k === i));
      await steps[i]();
    }
  } catch (e) { if (e !== DEMO_STOP) throw e; }
}
// Esc closes the demo and nothing else: it is taken before any other key
// handler of the page sees it.
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !demo) return;
  e.stopPropagation(); e.preventDefault();
  closeDemo();
}, true);

// ---------- right-click menu ----------
function contextMenu(e, items) {
  e.preventDefault();
  hideMenu();
  const m = h("div", { id: "ctx", class: "menu", style: `position:fixed;left:${e.clientX}px;top:${e.clientY}px` },
    items.filter(Boolean).map(([label, fn]) => h("button", { onclick: () => { hideMenu(); fn(); } }, label)));
  document.body.append(m);
}
function hideMenu() { document.getElementById("ctx")?.remove(); }
document.addEventListener("click", hideMenu);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { hideMenu(); const box = $("#ask-close"); if (box) box._cancel(); }
  if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "S")) { e.preventDefault(); if (doc && !$("#ask-close")) saveOpenUnit(); }
});

// Only an error gets a line under the name. What a name with variants
// expands to is in the name's tooltip, so every row stays one line high.
function detailLine(info) {
  return info.error ? [h("span", { class: "err" }, "⚠ " + info.error)] : [];
}
function nameTip(input, row, info) {
  const variants = info.cell && !info.error ? describeCell(info.cell) : "";
  input.title = [row.name ?? "", variants && `Variants: ${variants}`].filter(Boolean).join("\n");
}

function rowShell(rows, i, cells) {
  const tr = h("tr", {});
  const handle = h("td", { class: "handle", title: "Drag to move (or Alt+↑ / Alt+↓)" }, "≡");
  handle.addEventListener("pointerdown", () => { tr.draggable = true; });
  handle.addEventListener("pointerup", () => { tr.draggable = false; });
  tr.addEventListener("dragstart", (e) => { dragFrom = i; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", String(i)); tr.classList.add("dragging"); });
  tr.addEventListener("dragend", () => {
    tr.draggable = false; tr.classList.remove("dragging"); dragFrom = null;
    document.querySelectorAll("tr.drop-before, tr.drop-after").forEach((x) => x.classList.remove("drop-before", "drop-after"));
  });
  const below = (e) => { const r = tr.getBoundingClientRect(); return e.clientY > r.top + r.height / 2; };
  tr.addEventListener("dragover", (e) => {
    if (dragFrom === null) return;
    e.preventDefault();
    tr.classList.toggle("drop-after", below(e)); tr.classList.toggle("drop-before", !below(e));
  });
  tr.addEventListener("dragleave", () => tr.classList.remove("drop-before", "drop-after"));
  tr.addEventListener("drop", (e) => {
    e.preventDefault();
    if (dragFrom === null) return;
    flashRow = moveItem(rows, dragFrom, below(e) ? i + 1 : i);
    dragFrom = null; render();
  });
  tr.addEventListener("keydown", (e) => {
    if (!e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    e.preventDefault();
    const to = e.key === "ArrowUp" ? i - 1 : i + 2;
    if (to < 0 || to > rows.length) return;
    const field = e.target.classList.contains("val") ? "val" : "name";
    flashRow = moveItem(rows, i, to);
    focusAfter = { row: flashRow, field }; render();
  });
  if (rows[i] === flashRow) tr.classList.add("moved");
  if (rows[i] === pointedRow) tr.classList.add("pointed");
  const ops = h("td", { class: "ops" },
    h("button", { class: "icon", title: "Move up", disabled: i === 0, onclick: () => { flashRow = moveItem(rows, i, i - 1); render(); } }, "↑"),
    h("button", { class: "icon", title: "Move down", disabled: i === rows.length - 1, onclick: () => { flashRow = moveItem(rows, i, i + 2); render(); } }, "↓"),
    h("button", { class: "icon", title: "Remove", onclick: () => { const last = rows[rows.length - 1]; rows.splice(i, 1); lastRowTick(rows, last); markDirty(); render(); } }, "✕"));
  tr.append(handle, ...cells, ops);
  tr._row = rows[i];
  return tr;
}
// The Frequency column's «?», and the Chance column's when the unit is per
// session.
const FREQUENCY_HELP = "Frequency: times per week, never more than this in 7 days. If you train more often than f a week, the chance per session is f / N. Blank: no limit, chance 1 (× tonight's scale).";
const CHANCE_HELP = "Chance is per session: 0.3 means about one session in three. Earlier sessions are not counted, so a stretch can come two sessions in a row, or not for a while. Above 1 it comes every session. Blank: every session (× tonight's scale).";
const CHANCE_TITLE = "The chance this stretch comes in a session: 0.3 = 30 % (about one session in three), 1 = every session, 0 = never, blank = every session";
const FREQUENCY_TITLE = "About how many times a week: 2 = twice a week, 0.25 = once a month, 0 = never, blank = no limit";
function frequencyHelpText() {
  if (stretchUnit() === "session") return CHANCE_HELP;
  const n = Number(sessionsPerWeek().toFixed(1));
  const known = perWeek === null ? "no training log could be read, so N is 1"
    : sessionsCounted === 0 ? "no sessions in the last 28 days, so N is 1"
    : `you train about ${n} ${n === 1 ? "time" : "times"} a week`;
  return `Frequency is times per week; 0.25 is about once a month. Never more than this in 7 days (0.25: once in 28 days). If you train more often than f a week, the chance per session is f / N, where N is how often you train (${known}); otherwise it is 1. Blank: no limit, chance 1 (× tonight's scale).`;
}
// A frequency whose chance is 1 tonight (f / N × factor ≥ 1, as the merge
// draws it) gets a quiet «every session» beside it; the number stays as
// written, so 32.5 or 325 from an old «always» row reads plainly. The
// tooltip says what still limits it: the cap, and room in the rests.
function everyMark(mark, row, f, factor) {
  const session = stretchUnit() === "session";
  const on = !blank(row[numberKey()]) && f !== null && Number.isFinite(f) && f > 0
    && (session ? f : f / sessionsPerWeek()) * factor >= 1;
  mark.hidden = !on;
  if (!on) return;
  if (session) {
    mark.title = `A chance of ${shortNumber(row.probability)}`
      + (factor !== 1 ? ` with the scale ${scaleText(factor)}` : "")
      + ": every session, when it fits in the rests. The number is kept as written.";
    return;
  }
  const n = Number(sessionsPerWeek().toFixed(1));
  const cap = Math.ceil(f);
  const assumed = perWeek === null ? " (no training log could be read)" : sessionsCounted === 0 ? " (no sessions in the last 28 days)" : null;
  mark.title = `${shortNumber(row.frequency)} a week with `
    + (assumed ? `1 session a week assumed${assumed}` : `about ${n} ${n === 1 ? "session" : "sessions"} a week`)
    + (factor !== 1 ? ` and the scale ${scaleText(factor)}` : "")
    + `: chance 1 each session, still at most ${cap} ${cap === 1 ? "time" : "times"} in ${num((7 * cap) / f)} days, and only when it fits in the rests. The number is kept as written.`;
}
function valueField(row, key, refresh, narrow) {
  const exact = blank(row[key]) ? "" : String(row[key]);
  const input = h("input", { class: "val" + (narrow ? " narrow" : ""), value: shown(key, row[key]), spellcheck: "false" });
  if (NUMBER_KEYS.includes(key) && exact && shortNumber(exact) !== exact) input.title = `Exactly ${exact}`;
  const box = h("div", { class: "valbox" }, input,
    h("button", { class: "icon clear", title: "Remove, and use the default again", onclick: () => { delete row[key]; input.value = ""; markDirty(); refresh(); input.focus(); } }, "✕"));
  input.addEventListener("input", () => {
    const text = input.value.trim();
    if (!text) delete row[key]; else row[key] = stored(key, text);
    markDirty(); refresh();
  });
  return { input, box };
}
// One switch for what is not needed day to day: effort and the stretch
// factor. Off by default.
function advancedToggle() {
  const cb = h("input", { type: "checkbox", checked: details });
  cb.addEventListener("change", () => { details = cb.checked; render(); });
  return h("label", { class: "details-toggle", title: "Effort and the stretch scale" }, cb, "Advanced mode");
}
// ---------- Settings: five values kept in settings.json ----------
// A blank field is left out of the file, and the program's own value holds.
// A value the settings file of this PC (.env) also sets is shown as it is
// there, and cannot be changed here: that file wins.
const SETTINGS_FIELDS = [
  { group: "Speech" },
  { key: "voice", env: "VOICE", label: "Voice", kind: "text", blank: "the PC's own voice",
    note: "Which voice says the names. Blank is the PC's own default voice; so is a name that is not found on the PC that runs the session. Add more in Windows: Settings, Time & language, Language & region. A new voice does not show? Stop HomeGym with the ✕ and open the editor again. If that does not help, see «Choosing a voice» in docs/manual.md." },
  { key: "speech_rate", env: "SPEECH_RATE", label: "Speech rate", kind: "count", unit: "words a minute",
    note: "How fast names are spoken." },
  { group: "Defaults" },
  { key: "fallback_interval", env: "FALLBACK_INTERVAL_SECONDS", label: "Total duration", kind: "time",
    note: () => `For an ${w("exercise")} with no time in its set and none in ${W("exercise", 2)}.` },
  { key: "default_exercise_time", env: "DEFAULT_EXERCISE_TIME_SECONDS", label: "Wait before stretches", kind: "time",
    note: () => `For an ${w("exercise")} whose «Wait before stretches» is blank in ${W("exercise", 2)}.` },
  { key: "allow_stretches_after_last_exercise", env: "ALLOW_STRETCHES_AFTER_LAST_EXERCISE", label: "Stretches after the last exercise", kind: "check",
    note: () => `${W("stretch", 2)} may also come after the last ${w("exercise")} of a set, when its last row is not ticked «No stretch after». A new set has that tick.` },
];
function settingBad(item, value) {
  if (blank(value)) return false;
  if (item.kind === "time") { const t = parseTime(value); return Number.isNaN(t) || t <= 0; }
  if (item.kind === "count") return !(Number.isInteger(value) && value > 0);
  return false;
}
// The installed voice a written name means, as a session matches it: the
// whole name, or the part before « - », letter case aside. Last, with or
// without «Desktop», which Windows' own pages leave out.
const plainVoice = (name) => {
  const [voice, ...rest] = name.trim().toLowerCase().split(/\s+/).join(" ").split(" - ");
  return [voice.replace(/ desktop$/, ""), ...rest].join(" - ");
};
function voiceMatch(written) {
  const target = String(written).trim().toLowerCase();
  const names = voiceNames || [];
  const plain = plainVoice(target);
  return names.find((n) => n.trim().toLowerCase() === target) ?? names.find((n) => n.trim().toLowerCase().startsWith(target + " - "))
    ?? names.find((n) => (plainVoice(n) + " - ").startsWith(plain + " - ")) ?? null;
}
async function loadVoices() {
  if (voiceNames !== undefined) return;
  voiceNames = null;
  try {
    const res = await fetch("/api/voices", { cache: "no-store" });
    const body = await readBody(res);
    if (res.ok && body.json && Array.isArray(body.json.voices) && body.json.voices.length) voiceNames = body.json.voices.filter((n) => typeof n === "string");
  } catch { /* no list: the field stays a typed name */ }
  if (voiceNames && editPage === "settings") render();
}
// The voice as a list of the PC's voices. A name that is not among them is
// still shown, and kept until another is picked.
const NOT_INSTALLED = "::written::";
function voiceSelect(item, locked) {
  const written = locked ? SETTINGS_LOCKED[item.key] : ownSettings()[item.key];
  const match = blank(written) ? null : voiceMatch(written);
  const sel = h("select", { id: `set-${item.key}`, disabled: locked || !!settingsError },
    h("option", { value: "" }, "The PC's own voice"),
    !blank(written) && match === null ? h("option", { value: NOT_INSTALLED }, `${written} (not on this PC)`) : null,
    voiceNames.map((n) => h("option", { value: n }, n)));
  sel.value = blank(written) ? "" : match === null ? NOT_INSTALLED : match;
  sel.addEventListener("change", () => {
    if (sel.value === NOT_INSTALLED) return;
    setOwnSetting(item.key, sel.value === "" ? undefined : sel.value);
    hearNote = null;
    render();
    // The list was drawn again: the keyboard stays on it, so the arrow keys
    // go on to the next voice, and Tab to «Hear it».
    $(`#set-${item.key}`).focus();
  });
  return sel;
}
// ---------- «Hear it»: one sentence in the voice as it stands here ----------
// The voice and the speech rate on the page are played before they are saved.
// The program speaks, not the page. The button is never disabled while it
// speaks, only marked so: a disabled button would lose the keyboard.
let hearing = false, hearNote = null;
function hearControl(field) {
  const box = h("div", { class: "hear" }, field,
    h("button", { id: "hear-voice", title: "Say one sentence with this voice and speech rate, before you save them", disabled: !!settingsError, onclick: hearVoice }),
    h("span", { id: "hear-note", role: "status" }));
  showHear(box);
  return box;
}
function showHear(box) {
  const b = box.querySelector("#hear-voice"), note = box.querySelector("#hear-note");
  b.textContent = hearing ? "Speaking…" : "Hear it";
  b.setAttribute("aria-disabled", String(hearing));
  note.textContent = hearNote ? hearNote.text : "";
  note.classList.toggle("bad", !!hearNote && hearNote.bad);
}
async function hearVoice() {
  if (hearing) return;
  const say = (text, bad) => { hearNote = { text, bad }; };
  const show = () => { const box = $(".hear"); if (box) showHear(box); };
  const wanted = {};
  for (const key of ["voice", "speech_rate"]) if (!blank(ownSettings()[key])) wanted[key] = ownSettings()[key];
  hearing = true; hearNote = null; show();
  try {
    const res = await ask("/api/voice-check", { method: "POST", limited: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify(wanted) });
    const body = await readBody(res), j = body.json || {};
    if (res.status === 200) {
      if (!j.installed) say(`The voice '${j.voice}' was not found on this PC. ${j.spoke} spoke instead.`, true);
      else say(`That was ${j.spoke}. Heard nothing? Check the volume of the PC.`, false);
    } else if (res.status === 403) say(`Not played. ${res.refusal}`, true);
    else if (res.status === 422) say(`Not played. ${j.error}.`, true);
    else say(j.error || `Not played. The editor answered ${res.status}.`, true);
  } catch (e) {
    say(timedOut(e) ? `The voice was not done within ${Math.round(saveTimeoutMs / 1000)} seconds, so the page stopped waiting.`
      : "Not played: the editor does not answer. It may have been closed: start it again.", true);
  } finally { hearing = false; show(); }
}
// ---------- Settings of this workout file ----------
// Apart from the five above: what is kept in the workout file itself, and
// changed through an endpoint of its own. Each entry of FILE_SETTINGS_PARTS
// is a function (box) => … that renders its rows into the box; after a
// change on the server, it calls reloadDoc() to read the files again and
// stay on this page. None of it touches ownSettings() or settings.json.
const FILE_SETTINGS_PARTS = [];
function fileSettings() {
  const box = h("div", { id: "file-settings", class: "file-settings", hidden: !FILE_SETTINGS_PARTS.length },
    h("h3", {}, "This workout file"));
  for (const part of FILE_SETTINGS_PARTS) part(box);
  return box;
}
// Reads the workout file and settings.json again and shows the same page.
// Unsaved changes on the page are dropped: ask first when isDirty().
async function reloadDoc() {
  const page = editPage;
  await load();
  if (doc && editPage !== page) { editPage = page; render(); }
}
// The stretch unit: times a week or a chance each session.
// Switching converts every stretch set's number on the server with N, keeps
// a backup and says what each number became; the file is then read again.
let switchingUnit = false;
FILE_SETTINGS_PARTS.push((box) => {
  const unit = stretchUnit();
  const choice = (to, text) => h("label", { class: "unit-choice" },
    h("input", { type: "radio", name: "stretch-unit", id: `unit-${to}`, value: to, checked: unit === to,
      onchange: () => switchUnit(to) }), ` ${text}`);
  box.append(h("div", { id: "stretch-unit" },
    h("div", {}, h("b", {}, `${W("stretch")} numbers: `),
      choice("week", "times a week (Frequency)"), "  ", choice("session", "a chance each session (Chance)")),
    h("p", { class: "muted" }, "Switching converts the number of every row in every stretch set with how often you train, read from the training log; the file is backed up first.")));
});
async function switchUnit(to) {
  if (switchingUnit || !doc || stretchUnit() === to) return;
  // The page is locked from the save first until the file is read again:
  // an edit typed meanwhile would be dropped when the page reads the file.
  switchingUnit = true;
  const app = $("#app");
  app.inert = true;
  try { await switchUnitLocked(to); }
  finally { switchingUnit = false; app.inert = false; }
}
async function switchUnitLocked(to) {
  if (isDirty()) {
    // The server converts the file as it is saved: save the whole file
    // first, as Start does, or switch nothing.
    const unsaved = unsavedUnits().map((x) => x.name);
    if (!confirm(`Save first, then switch?\n\nUnsaved: ${unsaved.join(", ")}.\n\nThe switch converts the saved file.`)) { render(); setStatus("● unsaved changes", "dirty"); return; }
    if (!(await save())) { render(); return; }
  }
  let given;
  for (;;) {
    setStatus("Switching…");
    const sent = { version, unit: to };
    if (given !== undefined) sent.per_week = given;
    let res, body;
    try {
      res = await ask("/api/stretch-unit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(sent),
      });
      body = await readBody(res);
    } catch {
      render(); setStatus("not switched");
      notice("error", h("b", {}, "Not switched. "), "The editor does not answer. It may have been closed: start it again.");
      return;
    }
    const j = body.json || {};
    if (res.status === 200) {
      // The switched file, from the answer: should reading it again fail,
      // the page never holds the numbers from before to save back.
      version = j.version; doc = prepare(j.doc);
      doc.tonight = doc.tonight || {};
      saved = { doc: docSnapshot(), settings: sameText(ownSettings()) };
      await reloadDoc();
      notice("ok", h("b", {}, to === "session" ? "The stretch numbers are now a chance each session. " : "The stretch numbers are now times a week. "),
        h("ul", { id: "unit-report" }, (j.report || []).map((line) => h("li", {}, line))));
      return;
    }
    render(); setStatus("not switched");
    if (res.status === 422 && j.needs === "per_week" && given === undefined) {
      const text = prompt(`${j.error}.\n\nHow many times a week do you train? A number from 1 to 50:`, "");
      if (text === null || !text.trim()) return;
      const n = parseNumber(text);
      if (n === null || Number.isNaN(n) || n < 1 || n > 50) {
        notice("error", h("b", {}, "Not switched. "), `How many times a week you train is a number from 1 to 50, not '${text}'.`);
        return;
      }
      given = n;
      continue;
    }
    if (res.status === 409) {
      notice("error", h("b", {}, "Not switched: the workout file changed after this page read it. "), "Read it again, then switch.",
        h("div", { class: "actions" }, h("button", { onclick: () => { hideNotice(); reloadDoc(); } }, "Reload the file")));
      return;
    }
    if (res.status === 422 && Array.isArray(j.errors)) {
      notice("error", h("b", {}, "Not switched. "), j.errors.length === 1 ? "One thing must be fixed first:" : `${j.errors.length} things must be fixed first:`, errorList(j.errors));
      return;
    }
    if (res.status === 403) {
      notice("error", h("b", {}, "Not switched: the editor refused this page. "), res.refusal);
      return;
    }
    notice("error", h("b", {}, "Not switched. "), `The editor answered ${res.status}: ${j.error || body.text.slice(0, 300)}`);
    return;
  }
}
function renderSettings(main) {
  loadVoices();
  const own = ownSettings();
  const shownDefault = (item) => item.kind === "time" ? fmt(SETTINGS_DEFAULTS[item.key]) : item.kind === "text" ? item.blank : String(SETTINGS_DEFAULTS[item.key] ?? "");
  const rows = SETTINGS_FIELDS.map((item) => {
    if (item.group) return h("tr", { class: "group" }, h("td", { colspan: "3" }, item.group));
    const locked = item.key in SETTINGS_LOCKED;
    const set = (value) => setOwnSetting(item.key, value);
    let field;
    if (item.key === "voice" && voiceNames) {
      field = voiceSelect(item, locked);
    } else if (item.kind === "check") {
      const cb = h("input", { type: "checkbox", id: `set-${item.key}`, disabled: locked || !!settingsError,
        checked: locked ? SETTINGS_LOCKED[item.key] : own[item.key] ?? SETTINGS_DEFAULTS[item.key] });
      // Only a tick that differs from the program's own is written.
      cb.addEventListener("change", () => set(cb.checked === SETTINGS_DEFAULTS[item.key] ? undefined : cb.checked));
      field = cb;
    } else {
      const lockedText = locked ? (item.kind === "time" ? fmt(SETTINGS_LOCKED[item.key]) : String(SETTINGS_LOCKED[item.key])) : null;
      const inp = h("input", { id: `set-${item.key}`, class: "val" + (item.kind === "text" ? " wide" : "") + (!locked && settingBad(item, own[item.key]) ? " bad" : ""),
        value: locked ? lockedText : own[item.key] ?? "", placeholder: shownDefault(item), disabled: locked || !!settingsError, spellcheck: "false" });
      inp.addEventListener("input", () => {
        const text = inp.value.trim();
        // A whole number is written as a number; anything else as typed, so
        // the save says what is wrong with it.
        const value = text === "" ? undefined : item.kind === "count" && /^\d+$/.test(text) ? Number(text) : text;
        set(value);
        inp.classList.toggle("bad", settingBad(item, value));
      });
      field = h("span", { class: "valbox" }, inp, item.unit ? h("span", { class: "unit" }, item.unit) : null);
    }
    if (item.key === "voice") field = hearControl(field);
    return h("tr", {}, h("th", {}, h("label", { for: `set-${item.key}` }, item.label)), h("td", {}, field),
      h("td", { class: "muted" }, typeof item.note === "function" ? item.note() : item.note,
        locked ? h("span", { class: "locked" }, `Set on this PC in the settings file (${item.env}), which wins. Change it there.`) : null));
  });
  main._class = "settings-page";
  main.append(
    h("h2", {}, "Settings"),
    h("p", { class: "intro" }, "How the program behaves, for every set: the voice, and what holds unless an exercise or a set says something else. They are kept in a file of their own, settings.json beside the workout file, and Save writes them. A faint value is the program's own, used while the field is blank."),
    settingsError ? h("p", { id: "settings-error", class: "locked" }, h("b", {}, "The settings cannot be changed here. "), settingsError, ". The editor does not write over a settings file it cannot read: fix it by hand or move it away, then reload this page.") : null,
    h("table", { class: "settings" }, h("tbody", {}, rows)),
    fileSettings(),
    h("div", { class: "download" },
      h("button", { id: "download-file", title: "Download a copy of the workout file as it was last saved", onclick: downloadFile }, "⭳ Download workout file"),
      h("span", { class: "muted" }, "A copy of your sets and pools in one file, e.g. to give to a friend. These settings and your training log are not in it.")));
}
// The file as it stands on disk, fetched with the token and handed to the
// browser, which writes the copy on this PC. Nothing is sent anywhere.
async function downloadFile() {
  let res;
  try { res = await ask("/api/download", { cache: "no-store" }); }
  catch { notice("error", h("b", {}, "Not downloaded. "), "The editor does not answer. It may have been closed: start it again."); return; }
  if (!res.ok) {
    const body = await readBody(res);
    notice("error", h("b", {}, "Not downloaded. "), res.refusal || (body.json && body.json.error) || `The editor answered ${res.status}.`);
    return;
  }
  const url = URL.createObjectURL(await res.blob());
  const name = docPath.split(/[\\/]/).pop() || "workouts.json";
  const link = h("a", { href: url, download: name, hidden: true });
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  notice("ok", h("b", {}, `Downloaded ${name}. `), docUnsaved() ? "It is the file as last saved: your unsaved changes are not in it." : "It is in the folder your browser downloads to.");
}
function legend(extra) {
  return h("div", { class: "legend" },
    h("span", {}, h("span", { class: "g" }, "2:00"), " = from the pool"),
    h("span", {}, h("span", { class: "o" }, "1:30"), " = set here"),
    extra);
}
// The quiet mark on a set's row whose name is not in the pool, shown in both
// modes. A name need not be in the pool: the row still runs, on its own
// values. "Add to pool" puts each missing name into the pool
// in the page, with the row's time as its usual time (none when the row has
// no valid time), its inner spaces collapsed. Only name and time: nothing is
// written until Save.
function notInPool(warn, poolKey, list, names, row) {
  if (!warn.textContent) { warn.className = "poolnote"; warn.textContent = "not in pool"; }
  warn.title = `${names.map((n) => `'${n}'`).join(", ")} ${names.length > 1 ? "are" : "is"} not in the ${w(poolKey)}`;
  warn.append(addToPoolLink(poolKey, list, names, row));
}
function addToPoolLink(poolKey, list, names, row) {
  const time = poolTime(row);
  const what = names.map((n) => `'${n}'`).join(", ");
  return h("button", { class: "link add-to-pool", style: "font-size:0.74rem;margin-left:0.4rem",
    title: `Add ${what} to the ${w(poolKey)}` + (time === null ? ", with no usual time yet" : `, with the usual time ${shown("time", time)}`),
    onclick: () => addToPool(list, names.map((n) => [n, time])) }, "Add to pool");
}
// The usual time a row gives the pool: its own time when valid, else none.
function poolTime(row) {
  const t = parseTime(row.time);
  return t === null || Number.isNaN(t) ? null : row.time;
}
// Put names into the pool in the page, as [name, time] pairs in row order.
// A name the pool has is left alone; a name met twice goes in once, with the
// time of the first row from the top that gives one.
function addToPool(list, named) {
  const have = lookup(list);
  const added = new Map();
  for (const [part, time] of named) {
    const key = norm(part);
    const earlier = added.get(key);
    if (earlier) { if (!("time" in earlier) && time !== null) earlier.time = time; continue; }
    if (have.has(key)) continue;
    const name = pyWords(part).join(" ");
    const entry = time === null ? { name } : { name, time };
    list.push(entry); added.set(key, entry);
  }
  markDirty(); render();
}
// «Add all to pool» under a set: every name of the set not in the pool, in
// one click, as each row's «Add to pool» would add it. Shown only while the
// set has such a name; the rows tell it what they miss as they refresh.
function addAllToPool(poolKey, list, rows) {
  const missing = new Map();
  const button = h("button", { class: "link add-all-to-pool", style: "font-size:0.8rem",
    onclick: () => addToPool(list, rows.flatMap((r) => (missing.get(r) || []).map((n) => [n, poolTime(r)]))) }, "Add all to pool");
  const update = () => {
    const names = new Set(rows.flatMap((r) => (missing.get(r) || []).map(norm)));
    button.hidden = names.size === 0;
    button.title = `Add the ${names.size} ${names.size === 1 ? "name" : "names"} of this set that are not in the ${w(poolKey)}, each with the time of the first row that gives one`;
  };
  update();
  return { button, note: (row, names) => { if (names.length) missing.set(row, names); else missing.delete(row); update(); } };
}
function addRow(rows, label) {
  return h("button", { onclick: () => { const r = { name: "" }, last = rows[rows.length - 1]; rows.push(r); lastRowTick(rows, last); markDirty(); focusAfter = { row: r, field: "name" }; render(); } }, label);
}

// The list of sets beside the page: click to open one, drag or Alt+↑/↓ to
// change the order, right-click for Duplicate, Rename, Move to top, Delete.
function setNav(main, kindKey, list, index, moveIndex, pickKey, newSet) {
  // Opening a set from the list also opens a closed sheet; a move or a
  // delete in the list leaves it closed.
  const page = kindKey === "exerciseSet" ? "esets" : "ssets";
  const shut = closed[page];
  const setIndex = (i) => { closed[page] = false; moveIndex(i); };
  const pointsHere = (b) => norm(doc.tonight[pickKey]) === norm(b.name);
  const rename = (b) => {
    const name = prompt(`New name for '${b.name}':`, b.name);
    if (name === null || blank(name) || norm(name) === norm(b.name)) return;
    if (list.some((x) => x !== b && norm(x.name) === norm(name))) { notice("error", `There is already one called '${name.trim()}'.`); return; }
    if (pointsHere(b)) doc.tonight[pickKey] = name.trim();
    b.name = name.trim(); markDirty(); render();
  };
  const duplicate = (b, i) => {
    const copy = structuredClone(b); copy.name = uniqueName(`${b.name} (copy)`, list);
    list.splice(i + 1, 0, copy); setIndex(i + 1); markDirty(); render();
  };
  const remove = (b, i) => {
    if (list.length === 1) { notice("error", `The last ${w(kindKey)} cannot be deleted.`); return; }
    const picked = pointsHere(b);
    if (!confirm(`Delete '${b.name}'?` + (picked ? `\n\nIt is picked on the ${W("workout")} now tab; the first one in the list takes its place there.` : ""))) return;
    list.splice(i, 1);
    if (picked) { doc.tonight[pickKey] = list[0].name; pickChain[setKind].push(b); }
    moveIndex(Math.max(0, i - 1)); markDirty(); render();
  };
  const current = list[index];
  const moveSet = (from, to, keepFocus) => {
    const item = moveItem(list, from, to);
    moveIndex(list.indexOf(current));
    flashSet = item; if (keepFocus) focusSet = item;
    render();
  };
  const items = (b, i) => [["Duplicate", () => duplicate(b, i)], ["Rename…", () => rename(b)],
    i > 0 ? ["Move to top", () => moveSet(i, 0)] : null, ["Delete", () => remove(b, i)]];
  const navItem = (b, i) => {
    const li = h("li", {
      class: (i === index && !shut ? "active" : "") + (b === flashSet ? " moved" : "") + (unitUnsaved(setUnit(setKind, b)) ? " unsaved" : ""), tabindex: "0", draggable: "true",
      title: "Drag to change the order (or Alt+↑ / Alt+↓). Right-click for more.",
      onclick: () => { setIndex(i); render(); },
      oncontextmenu: (e) => contextMenu(e, items(b, i)),
    }, h("span", { class: "grip" }, "≡"), b.name,
      pointsHere(b) ? h("span", { class: "tag-picked", title: `Picked on the ${W("workout")} now tab` }, "picked") : null);
    li._set = b;
    const below = (e) => { const r = li.getBoundingClientRect(); return e.clientY > r.top + r.height / 2; };
    li.addEventListener("dragstart", (e) => { navDragFrom = i; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", b.name); li.classList.add("dragging"); });
    li.addEventListener("dragend", () => {
      navDragFrom = null; li.classList.remove("dragging");
      document.querySelectorAll("aside li.drop-before, aside li.drop-after").forEach((x) => x.classList.remove("drop-before", "drop-after"));
    });
    li.addEventListener("dragover", (e) => {
      if (navDragFrom === null) return;
      e.preventDefault();
      li.classList.toggle("drop-after", below(e)); li.classList.toggle("drop-before", !below(e));
    });
    li.addEventListener("dragleave", () => li.classList.remove("drop-before", "drop-after"));
    li.addEventListener("drop", (e) => {
      e.preventDefault();
      if (navDragFrom === null) return;
      const from = navDragFrom; navDragFrom = null;
      moveSet(from, below(e) ? i + 1 : i);
    });
    li.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { setIndex(i); render(); return; }
      if (!e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
      e.preventDefault();
      const to = e.key === "ArrowUp" ? i - 1 : i + 2;
      if (to < 0 || to > list.length) return;
      moveSet(i, to, true);
    });
    return li;
  };
  // The order of the sets is a unit of its own: its disk is here, and the
  // set's own disk is beside its name.
  const setKind = kindKey === "exerciseSet" ? "eset" : "sset";
  const orderKind = kindKey === "exerciseSet" ? "eorder" : "sorder";
  main._aside = h("aside", {},
    h("div", { class: "aside-head" }, W(kindKey, 2), saveBar(() => unitOf(orderKind), true)),
    h("ul", {}, list.map(navItem),
      deletedItems(setKind)),
    h("div", { class: "aside-actions" },
      h("button", { class: "link", onclick: () => { const nb = newSet(); list.push(nb); setIndex(list.length - 1); markDirty(); focusAfter = { row: nb.rows[0], field: "name" }; render(); } }, `+ new ${w(kindKey)}`)));
  const b = list[index];
  main._disk = true;
  // A closed set shows the list and nothing else.
  if (shut) return closedSheet(`No ${w(kindKey)} is open.`);
  return h("div", { class: "picker" }, h("h2", { class: "page", style: "margin:0" }, b.name),
    h("button", { class: "icon", title: "Duplicate, rename, move, delete", onclick: (e) => { e.stopPropagation(); contextMenu(e, items(b, index)); } }, "⋯"),
    saveBar(() => setUnit(setKind, b), false, true));
}
function emptyList(main, kindKey, list, setIndex, newSet) {
  const gone = deletedItems(kindKey === "exerciseSet" ? "eset" : "sset");
  main.append(h("p", { class: "intro" }, `There is no ${w(kindKey)} yet.`),
    gone.length ? h("ul", { class: "deleted-sets" }, gone) : null,
    h("button", { onclick: () => {
      const nb = newSet(); list.push(nb); setIndex(0);
      // A pick left naming a set no longer there takes the new one.
      const kind = kindKey === "exerciseSet" ? "eset" : "sset";
      const pickBefore = sameText(doc.tonight);
      if (!pickHolds(kind)) doc.tonight[SET_PICK[kind]] = nb.name;
      markDirty(); render(); pickMoved(pickBefore);
    } }, `+ new ${w(kindKey)}`));
}

// ---------- Exercise sets ----------
// The first row of a new exercise set: the first exercise of the open set,
// name only, when that is one name of the exercise pool, which then gives its
// time. Else a blank row.
function firstExerciseRow(open) {
  const name = open?.rows?.[0]?.name;
  return { name: !blank(name) && lookup(exercisePool()).has(norm(name)) ? name : "" };
}
function renderExerciseSets(main) {
  const list = exerciseSets();
  const newSet = () => ({ name: uniqueName(`New ${w("exerciseSet")}`, list), rows: [tickAsLast(firstExerciseRow(list[ei]))] });
  if (!list.length) return emptyList(main, "exerciseSet", list, (i) => { ei = i; }, newSet);
  if (closed.esets) { main.append(setNav(main, "exerciseSet", list, ei, (i) => { ei = i; }, "exercise_set", newSet)); return; }
  const set = list[ei];
  const defs = lookup(exercisePool());
  const total = h("span", { class: "total" });
  const updateTotal = () => { const t = exerciseSetTotal(set); total.replaceChildren("Total ", h("b", {}, (t.approx ? "about " : "") + fmt(t.sum))); };
  const all = addAllToPool("exercisePool", exercisePool(), set.rows);
  const tbody = h("tbody", {}, set.rows.map((row, i) => {
    const detail = h("div", { class: "detail" });
    const warn = h("div", { class: "warnline" });
    const nameInput = h("input", { class: "name", value: row.name ?? "", list: "exercise-names", spellcheck: "false" });
    let time;
    const refresh = () => {
      const info = exerciseInfo(row, defs);
      detail.replaceChildren(...detailLine(info)); nameTip(nameInput, row, info);
      nameInput.classList.toggle("bad", !!info.error);
      const inp = time.input;
      inp.classList.remove("override", "fallback", "bad");
      time.box.classList.toggle("has-value", !blank(row.time));
      warn.textContent = ""; warn.className = "warnline"; warn.title = "";
      all.note(row, info.error ? [] : info.noDefault);
      if (info.error) { inp.placeholder = ""; updateTotal(); return; }
      inp.placeholder = info.noTime.length ? `${fmt(FALLBACK_INTERVAL)}?` : info.inheritedText;
      if (info.noTime.length) inp.classList.add("fallback");
      inp.title = info.noTime.length ? `'${info.noTime[0]}' has no time in the ${w("exercisePool")}: ${fmt(FALLBACK_INTERVAL)} is used` : `From the ${w("exercisePool")}`;
      if (!blank(row.time)) {
        if (Number.isNaN(info.own)) { inp.classList.add("bad"); warn.className = "warnline err"; warn.textContent = "write m:ss, e.g. 1:30"; }
        else {
          inp.classList.add("override");
          inp.title = info.noTime.length ? "Set here" : `Set here; the ${w("exercisePool")} says ${info.inheritedText}`;
          if (info.sameAsDefault) warn.textContent = `same as the ${w("exercisePool")}`;
        }
      }
      if (info.noDefault.length) notInPool(warn, "exercisePool", exercisePool(), info.noDefault, row);
      inp.title += `\nWait before ${w("stretch", 2)}: ${info.stretchWaitText}`;
      updateTotal();
    };
    time = valueField(row, "time", refresh);
    nameInput.addEventListener("input", () => { row.name = nameInput.value; markDirty(); refresh(); });
    refresh();
    const last = i === set.rows.length - 1;
    const tick = h("input", { type: "checkbox", checked: row.no_stretch_after === true,
      title: last ? "No stretching after the last exercise. The last row has this tick by itself; take it off to let stretches come at the end." : "No stretching in the pause after this exercise" });
    const tickSays = h("div", { class: "warnline" }, tickNote(row, last));
    tick.addEventListener("change", () => { setTick(row, tick.checked, last); tickSays.textContent = tickNote(row, last); markDirty(); });
    return rowShell(set.rows, i, [h("td", {}, nameInput, detail), h("td", { style: "width:6.2rem" }, time.box), h("td", { class: "note" }, warn, tickSays), h("td", { class: "flag" }, tick)]);
  }));
  updateTotal();
  main.append(
    setNav(main, "exerciseSet", list, ei, (i) => { ei = i; }, "exercise_set", newSet),
    h("p", { class: "intro" }, `Run top to bottom. Each ${w("exercise")} is picked from the ${w("exercisePool")} and takes its usual time from there.`),
    h("table", { class: "rows" }, h("thead", {}, h("tr", {}, h("th", {}), h("th", {}, W("exercise")), h("th", {}, "Time"), h("th", {}),
      h("th", { class: "flag", title: "No stretching in the pause after this exercise" }, "No stretch after"), h("th", {}))), tbody),
    h("div", { class: "foot" }, addRow(set.rows, `+ Add ${w("exercise")}`), total, all.button),
    legend([h("span", {}, h("span", { style: "color:var(--warn)" }, `${fmt(FALLBACK_INTERVAL)}?`), ` = no time in the ${w("exercisePool")}`),
      h("span", {}, "☑ No stretch after = no stretching in the pause after this exercise. On the last row: no stretching when the exercises are done.")]));
}

// ---------- Stretch sets ----------
function renderStretchSets(main) {
  const list = stretchSets();
  const newSet = () => ({ name: uniqueName(`New ${w("stretchSet")}`, list), rows: [{ name: "" }] });
  if (!list.length) return emptyList(main, "stretchSet", list, (i) => { si = i; }, newSet);
  if (closed.ssets) { main.append(setNav(main, "stretchSet", list, si, (i) => { si = i; }, "stretch_set", newSet)); return; }
  const p = list[si];
  main.append(setNav(main, "stretchSet", list, si, (i) => { si = i; }, "stretch_set", newSet));
  const defs = lookup(stretchPool());
  const total = h("span", { class: "total" });
  // Tonight's factor counts only for the set picked tonight: in its total
  // and in the «every session» mark.
  const factor = norm(doc.tonight.stretch_set) === norm(p.name) ? tonightScale() : 1;
  const updateTotal = () => total.replaceChildren("About ", h("b", {}, minutes(stretchSetExpected(p, factor))), " of stretching per session");
  const all = addAllToPool("stretchPool", stretchPool(), p.rows);
  const tbody = h("tbody", {}, p.rows.map((row, i) => {
    const detail = h("div", { class: "detail" });
    const warn = h("div", { class: "warnline" });
    const nameInput = h("input", { class: "name", value: row.name ?? "", list: "stretch-names", spellcheck: "false" });
    let time, prob, effort;
    const refresh = () => {
      const info = stretchInfo(row, defs);
      detail.replaceChildren(...detailLine(info)); nameTip(nameInput, row, info);
      nameInput.classList.toggle("bad", !!info.error);
      time.input.classList.remove("override", "bad");
      time.box.classList.toggle("has-value", !blank(row.time));
      warn.textContent = ""; warn.className = "warnline"; warn.title = "";
      if (info.error) { all.note(row, []); every.hidden = true; updateTotal(); return; }
      const inh = info.time.inherited;
      time.input.placeholder = inh.includes(null) ? "" : range(inh, fmt);
      if (!blank(row.time)) {
        if (Number.isNaN(info.time.own)) { time.input.classList.add("bad"); warn.className = "warnline err"; warn.textContent = "write m:ss"; }
        else time.input.classList.add("override");
      } else if (inh.includes(null)) { warn.className = "warnline err"; warn.textContent = "needs a time"; }
      const missing = cellParts(row.name).filter((n) => !defs.has(norm(n)));
      all.note(row, missing);
      if (missing.length) notInPool(warn, "stretchPool", stretchPool(), missing, row);
      prob.input.classList.remove("override", "bad");
      const key = numberKey();
      prob.box.classList.toggle("has-value", !blank(row[key]));
      prob.input.placeholder = "every";
      if (!blank(row[key])) prob.input.classList.add(Number.isNaN(info.frequency.own) || info.frequency.own < 0 ? "bad" : "override");
      everyMark(every, row, info.frequency.own, factor);
      if (!blank(row[key]) && !warn.textContent) {
        warn.className = "warnline err";
        if (typeof row[key] === "number" && row[key] < 0) warn.textContent = "cannot be negative";
        else if (tooLarge(row[key])) warn.textContent = "too large";
        else if (Number.isNaN(info.frequency.own)) warn.textContent = stretchUnit() === "session" ? "write a chance" : "write times a week";
        else warn.className = "warnline";
      }
      if (effort) {
        effort.options[0].textContent = range(info.effort.inherited, String);
        effort.className = blank(row.effort) ? "inherit" : "override";
      }
      updateTotal();
    };
    time = valueField(row, "time", refresh);
    // Time and Frequency show on every row; Effort only in Advanced mode.
    prob = valueField(row, numberKey(), refresh, true);
    const every = h("span", { class: "every", hidden: true }, "every session");
    prob.box.insertBefore(every, prob.box.lastChild);
    const cells = [h("td", {}, nameInput, detail), h("td", { style: "width:6.2rem" }, time.box), h("td", { style: "width:6.5rem" }, prob.box)];
    if (details) {
      effort = h("select", {}, h("option", { value: "" }, "2"), [1, 2, 3, 4].map((n) => h("option", { value: String(n) }, String(n))));
      const known = [1, 2, 3, 4].includes(row.effort);
      if (!blank(row.effort) && !known) effort.append(h("option", { value: String(row.effort) }, String(row.effort)));
      effort.value = blank(row.effort) ? "" : String(row.effort);
      effort.addEventListener("change", () => { if (effort.value === "") delete row.effort; else row.effort = stored("effort", effort.value); markDirty(); refresh(); });
      cells.push(h("td", { style: "width:4.5rem" }, h("div", { class: "valbox" }, effort)));
    }
    cells.push(h("td", { class: "note" }, warn));
    nameInput.addEventListener("input", () => { row.name = nameInput.value; markDirty(); refresh(); });
    refresh();
    return rowShell(p.rows, i, cells);
  }));
  updateTotal();
  main.append(
    h("p", { class: "intro" }, stretchUnit() === "session"
      ? `The ${w("stretch", 2)} this set can draw from. Each session picks some of them by their chance, and fits them into the rests.`
      : `The ${w("stretch", 2)} this set can draw from. Each session picks some of them, about as often a week as their frequency says, and fits them into the rests.`),
    frequencyHelp ? h("p", { class: "freq-help", id: "frequency-help" }, frequencyHelpText()) : null,
    h("table", { class: "rows long-names" }, h("thead", {}, h("tr", {}, h("th", {}), h("th", {}, W("stretch")), h("th", {}, "Duration"),
      h("th", { id: "number-head", title: stretchUnit() === "session" ? CHANCE_TITLE : FREQUENCY_TITLE }, stretchUnit() === "session" ? "Chance" : "Frequency",
        h("button", { class: "link qhelp", title: stretchUnit() === "session" ? CHANCE_HELP : FREQUENCY_HELP, onclick: () => { frequencyHelp = !frequencyHelp; render(); } }, "?")),
      details ? h("th", { title: "1 light … 4 hard" }, "Effort") : null, h("th", {}), h("th", {}))), tbody),
    h("div", { class: "foot" }, addRow(p.rows, `+ Add ${w("stretch")}`), total, all.button),
    legend());
}

// ---------- the pools: every name with its usual values ----------
// A name used in a set but missing from the pool is listed too, as a row with
// no time yet; giving it a time adds it to the pool.
function usage(sets) {
  const map = new Map();
  for (const b of sets) for (const r of b.rows || []) {
    for (const n of cellParts(r.name)) {
      const k = norm(n);
      if (!map.has(k)) map.set(k, { name: n, blocks: new Set(), times: new Set() });
      const u = map.get(k);
      u.blocks.add(b.name);
      const t = parseTime(r.time);
      if (t !== null && !Number.isNaN(t)) u.times.add(fmt(t));
    }
  }
  return map;
}
function renderPool(main, opts) {
  const { list, use, key, itemKey, setKey, cols } = opts;
  const q = norm(search[key]);
  const seen = new Set(list.map((d) => norm(d.name)));
  const extra = [...use.entries()].filter(([k]) => !seen.has(k)).map(([, u]) => u).sort((a, b) => a.name.localeCompare(b.name));
  const visibleCols = cols.filter((c) => details || !c.detail);
  const searchBox = h("input", { placeholder: `Search the ${w(opts.poolKey)}…`, value: search[key] });
  searchBox.addEventListener("input", () => { search[key] = searchBox.value; render(); const s = $(".search input"); s.focus(); s.setSelectionRange(s.value.length, s.value.length); });
  const usedCell = (u) => h("td", { class: "used", title: u ? [...u.blocks].join("\n") : "" }, u ? `in ${count(u.blocks.size, setKey)}` : "not used");

  const rows = list.map((row, idx) => {
    if (q && !norm(row.name).includes(q)) return null;
    const nameInput = h("input", { class: "name", value: row.name ?? "", spellcheck: "false", title: row.name ?? "" });
    nameInput.addEventListener("input", () => { row.name = nameInput.value; nameInput.title = row.name; nameInput.classList.toggle("bad", blank(row.name)); markDirty(); });
    nameInput.addEventListener("change", () => render());
    nameInput.classList.toggle("bad", blank(row.name));
    const note = h("div", { class: "warnline" });
    const updateNote = () => { note.textContent = opts.note ? opts.note(row) : ""; };
    const fields = visibleCols.map((c) => {
      let f;
      const refresh = () => {
        updateNote();
        const v = row[c.key];
        f.input.classList.remove("override", "bad");
        f.box.classList.toggle("has-value", !blank(v));
        const bad = !blank(v) && (c.time ? Number.isNaN(parseTime(v)) : c.key === "effort" ? ![1, 2, 3, 4].includes(v) : Number.isNaN(parseNumber(v)));
        if (bad) f.input.classList.add("bad");
        else if (!blank(v) && c.fallback && !c.usual) f.input.classList.add("override");
      };
      f = valueField(row, c.key, refresh, c.narrow);
      if (c.fallback) f.input.placeholder = c.fallback;
      refresh();
      return h("td", { style: `width:${c.width}` }, f.box);
    });
    updateNote();
    return rowShell(list, idx, [h("td", {}, nameInput), ...fields, usedCell(use.get(norm(row.name))), h("td", { class: "note" }, note)]);
  });
  const missing = extra.filter((u) => !q || norm(u.name).includes(q)).map((u) => {
    const tIn = h("input", { class: "val", placeholder: "—", spellcheck: "false", title: "Give it a usual time, and it joins the pool" });
    tIn.addEventListener("change", () => {
      if (blank(tIn.value)) return;
      list.push({ name: u.name, time: stored("time", tIn.value.trim()) }); markDirty(); render();
    });
    const times = [...u.times];
    return h("tr", {}, h("td", {}),
      h("td", {}, h("div", { class: "oneline", title: u.name }, u.name)),
      h("td", {}, h("div", { class: "valbox" }, tIn)), visibleCols.slice(1).map(() => h("td", {})), usedCell(u),
      h("td", { class: "note" }, h("div", { class: "warnline" }, times.length ? `not in the pool; each set gives its own time (${times.slice(0, 3).join(", ")}${times.length > 3 ? ", …" : ""})` : `not in the pool; ${opts.missingNote}`)),
      h("td", {}));
  });
  main._class = "pool";
  main.append(
    h("h2", { class: "page" }, W(opts.poolKey)),
    h("p", { class: "intro" }, opts.intro),
    h("div", { class: "search" }, searchBox),
    h("p", { class: "count" }, `${count(list.length, itemKey)} in the pool`, extra.length ? ` · ${extra.length} more used in a set, listed last` : ""),
    h("table", { class: "rows" },
      h("thead", {}, h("tr", {}, h("th", {}), h("th", {}, W(itemKey)), visibleCols.map((c) => h("th", { title: c.title || "" }, c.label)), h("th", {}, "Used"), h("th", {}), h("th", {}))),
      h("tbody", {}, rows, missing)),
    h("div", { class: "foot" }, addRow(list, `+ Add ${w(itemKey)}`)));
}
function renderExercisePool(main) {
  renderPool(main, {
    key: "epool", poolKey: "exercisePool", itemKey: "exercise", setKey: "exerciseSet",
    list: exercisePool(), use: usage(exerciseSets()), missingNote: `${fmt(FALLBACK_INTERVAL)} is used`,
    intro: `Every ${w("exercise")} you know: how long until the next ${w("exercise")} begins, and how long before ${w("stretch", 2)} may begin. A row in an ${w("exerciseSet")} can give the first another time.`,
    cols: [
      { key: "time", label: "Total duration", width: "8.5rem", time: true, fallback: fmt(FALLBACK_INTERVAL), usual: true,
        title: `How long from this ${w("exercise")} being announced until the next one begins. A row in an ${w("exerciseSet")} can set its own. Blank: ${fmt(FALLBACK_INTERVAL)}.` },
      { key: "exercise_time", label: "Wait before stretches", width: "8.5rem", time: true, fallback: fmt(DEFAULT_EXERCISE_TIME),
        title: `How long from this ${w("exercise")} being announced until ${w("stretch", 2)} may begin: the movement itself and a breath. ${W("stretch", 2)} only fill the time after it, before the next ${w("exercise")}. Blank: ${fmt(DEFAULT_EXERCISE_TIME)}.` },
    ],
    // A session caps the wait before stretches at the interval (resolve.py):
    // say so quietly when a written one is longer. A blank one under a short
    // interval is the default doing its job.
    note: (row) => {
      if (blank(row.exercise_time)) return "";
      const time = blank(row.time) ? FALLBACK_INTERVAL : parseTime(row.time);
      const wait = parseTime(row.exercise_time);
      return !Number.isNaN(time) && !Number.isNaN(wait) && wait > time
        ? `longer than the ${w("exercise")}'s total duration: no ${w("stretch", 2)} after it`
        : "";
    },
  });
}
function renderStretchPool(main) {
  renderPool(main, {
    key: "spool", poolKey: "stretchPool", itemKey: "stretch", setKey: "stretchSet",
    list: stretchPool(), use: usage(stretchSets()), missingNote: "each set must give it a time",
    intro: `Every ${w("stretch")} you know, and how long it usually takes. A ${w("stretchSet")} picks from these, and can give one another time.`,
    cols: [
      { key: "time", label: "Usual duration", width: "7.5rem", time: true },
      { key: "effort", label: "Effort", width: "6.5rem", narrow: true, detail: true, fallback: "2", title: "1 light … 4 hard" },
    ],
  });
}

// =====================================================================
// Loading and saving.
// =====================================================================
function renderDatalists() {
  const names = (list) => [...new Set(list.map((d) => d.name).filter((n) => !blank(n)))].sort();
  $("#exercise-names").replaceChildren(...names(exercisePool()).map((n) => h("option", { value: n })));
  $("#stretch-names").replaceChildren(...names(stretchPool()).map((n) => h("option", { value: n })));
}
function render() {
  if (!doc) return;
  const y = window.scrollY;
  const keep = $("#notice") && !$("#notice").hidden ? [$("#notice").className, [...$("#notice-text").childNodes]] : null;
  ei = Math.max(0, Math.min(ei, exerciseSets().length - 1));
  si = Math.max(0, Math.min(si, stretchSets().length - 1));
  FALLBACK_INTERVAL = settingSeconds("fallback_interval");
  DEFAULT_EXERCISE_TIME = settingSeconds("default_exercise_time");
  const app = $("#app");
  app.replaceChildren();
  saveBars = [];
  renderApp(app);
  if (keep) notice(keep[0], keep[1]);
  renderDatalists();
  window.scrollTo(0, y);
  if (focusSet) {
    const li = [...document.querySelectorAll("aside li")].find((x) => x._set === focusSet);
    if (li) { li.focus(); li.scrollIntoView({ block: "nearest" }); }
    focusSet = null;
  }
  if (focusAfter) {
    const tr = [...document.querySelectorAll("tbody tr")].find((t) => t._row === focusAfter.row);
    const el = tr && (tr.querySelector("input." + focusAfter.field) || tr.querySelector("input"));
    if (el) { el.focus(); el.scrollIntoView({ block: "center" }); }
    focusAfter = null;
  }
  flashRow = null; flashSet = null; pointedRow = null;
}

async function readBody(res) {
  const text = await res.text();
  try { return { json: JSON.parse(text), text }; } catch { return { json: null, text }; }
}
function showFatal(title, items, detail) {
  const app = $("#app");
  app.replaceChildren(h("div", { class: "card fatal" },
    h("h2", {}, title),
    items && items.length ? h("ul", {}, items.map((e) => h("li", {}, e.where ? [h("span", { class: "where" }, e.where), ": "] : null, e.message))) : null,
    detail ? h("p", { class: "muted" }, detail) : null,
    h("button", { onclick: load }, "Try again")));
}
async function load() {
  const readAt = Date.now() / 1000;
  $("#app").replaceChildren(h("div", { class: "card" }, h("p", { class: "muted" }, "Loading the workout file…")));
  let res;
  try { res = await fetch("/api/doc", { cache: "no-store" }); }
  catch { showFatal("The editor does not answer.", null, "It may have been closed. Start it again, then try again."); return; }
  const body = await readBody(res);
  if (!res.ok || !body.json || !body.json.doc) {
    const errors = body.json && body.json.errors;
    showFatal(res.status === 404 ? "The workout file is missing." : "The workout file cannot be opened in the editor.",
      errors, errors ? null : `The editor answered ${res.status}: ${body.text.slice(0, 300)}`);
    return;
  }
  if (docPath && body.json.path !== docPath) {
    // The editor of another HomeGym folder: its file never takes the place of
    // this one without a word. A page opened anew is the user's own choice.
    showFatal("This is another workout file.", null, `${otherFile(body.json.path)} To open the other file, reload the page.`);
    return;
  }
  doc = prepare(body.json.doc); version = body.json.version; docPath = body.json.path || "";
  docReadAt = readAt; missed = [];
  perWeek = typeof body.json.sessions_per_week === "number" ? body.json.sessions_per_week : null;
  sessionsCounted = typeof body.json.sessions_counted === "number" ? body.json.sessions_counted : null;
  logNote = body.json.log_note || null;
  if (body.json.settings_defaults) SETTINGS_DEFAULTS = { ...SETTINGS_DEFAULTS, ...body.json.settings_defaults };
  SETTINGS_LOCKED = body.json.settings_locked || {};
  settingsDoc = body.json.settings || {}; settingsVersion = body.json.settings_version ?? null;
  settingsPath = body.json.settings_path || ""; settingsError = body.json.settings_error || null;
  doc.tonight = doc.tonight || {};
  saved = { doc: docSnapshot(), settings: sameText(ownSettings()) };
  ei = Math.max(0, exerciseSets().findIndex((x) => norm(x.name) === norm(doc.tonight.exercise_set)));
  si = Math.max(0, stretchSets().findIndex((x) => norm(x.name) === norm(doc.tonight.stretch_set)));
  render();
  checkSession();
}
async function checkSession() {
  try {
    const res = await fetch("/api/session", { cache: "no-store", signal: saveSignal() });
    const body = await res.json();
    sessionRunning = !!body.running;
    takeSessionMessage(body.message);
  } catch { return; }
  const n = $("#session-note");
  if (n) n.hidden = !sessionRunning;
  const b = $("#start");
  if (b) b.replaceWith(startButton());
  const s = $("#start-note");
  if (s) s.textContent = sessionRunning ? `${SESSION_RUNNING}. Start the next one when it is over.` : `Saves first, then starts the ${w("workout")}.`;
}

// ---------- What the last session changed ----------
// A session writes its times for next time when it is over, and leaves a
// message about it with the editor. It is shown in a box of its own, from the
// load or the poll that finds it, until the user clicks OK.
let sessionMessage = null, sessionMessageRead = null;
// The messages about times that are in the file but not on this page, which
// read the file before the session wrote it (docReadAt, in seconds). Kept also
// after OK, until the page reads the file again or saves over it.
let missed = [], docReadAt = 0, readingNewTimes = false;
function takeSessionMessage(m) {
  if (!m) {
    // Read in another tab, or never there.
    if (sessionMessage) { sessionMessage = null; drawSessionBox(); }
  } else if (m.id !== sessionMessageRead && (!sessionMessage || m.id !== sessionMessage.id)) {
    sessionMessage = m;
    // Once each: a poll that could not read the message is followed by the same.
    if (m.after && m.after !== version && m.at > docReadAt && !missed.some((x) => x.id === m.id)) missed.push(m);
    drawSessionBox();
  }
  // With nothing unsaved here, the page reads the new times by itself.
  if (missed.length && nothingGoesOn()) readNewTimes();
  else if ($("#session-behind")) $("#session-behind").textContent = behindText();
}
// Some fields count as a change only when they are left, and a scale that is
// no number is not taken in at all: reading the file would drop what is typed.
function typing() {
  const el = document.activeElement;
  return !!(el && el.matches("input:not([type=checkbox], [type=radio]), select, textarea")) || !!$(".scale input.bad");
}
const behindText = () => isDirty()
  ? "You have unsaved changes, so this page still shows the old times. When you save, you choose which to keep."
  : "This page still shows the old times. It reads the new ones by itself soon after you leave the field you are in.";
const nothingGoesOn = () => !isDirty() && !typing() && !saving && !pickSaving && !starting && !switchingUnit && !readingNewTimes && !$("#ask-close") && !$("#demo");
async function readNewTimes() {
  const at = [exerciseSets()[ei], stretchSets()[si]].map((x) => x && norm(x.name));
  const y = window.scrollY, n = $("#notice");
  const keep = n && !n.hidden ? [n.className, [...$("#notice-text").childNodes]] : null;
  readingNewTimes = true;
  try { await reloadDoc(); } finally { readingNewTimes = false; }
  if (!$("#notice")) return;  // the file could not be read, and the page says so
  // The same sets stay open.
  const e = exerciseSets().findIndex((x) => norm(x.name) === at[0]), s = stretchSets().findIndex((x) => norm(x.name) === at[1]);
  if (e >= 0) ei = e;
  if (s >= 0) si = s;
  render();
  if (keep) notice(keep[0], keep[1]);
  window.scrollTo(0, y);
}
const timeChange = (c) => h("span", { title: c.where }, `${c.name} ${fmt(c.from)} → ${fmt(c.to)}`);
const dotted = (nodes) => nodes.flatMap((n, i) => i ? [" · ", n] : [n]);
// A few of the times, and how many more there are; those are in the tooltip.
const FEW_TIMES = 3;
function someTimes(changes) {
  const rest = changes.slice(FEW_TIMES);
  return [...dotted(changes.slice(0, FEW_TIMES).map(timeChange)),
    rest.length ? h("span", { class: "more-times", title: rest.map((c) => timeChange(c).textContent).join("\n") }, ` and ${rest.length} more`) : null];
}
// The times this page does not have, each once: two sessions may have moved
// the same one.
function missedTimes() {
  const byPlace = new Map();
  for (const m of missed) for (const c of m.changed) {
    const key = JSON.stringify([c.name, c.where]), before = byPlace.get(key);
    byPlace.set(key, before ? { ...before, to: c.to } : c);
  }
  return [...byPlace.values()];
}
// Why the file is not as this page read it: by sessions alone, or perhaps by
// another program too. ``now`` is the version on disk.
function changedBySession(now) {
  let v = version;
  for (const m of missed) v = m.before === v ? m.after : null;
  return v === now ? "a session has ended and saved new times for next time"
    : "the workout file changed after this page read it. A session saved new times, and another window or program may have saved too";
}
function sessionBox() {
  const m = sessionMessage;
  if (!m) return h("div", { id: "session-message", hidden: true });
  const wrong = m.failure !== null || m.not_saved.length > 0 || !!m.log;
  const kids = [];
  if (m.log) kids.push(h("p", { id: "session-log" }, m.log));
  if (m.failure !== null) {
    kids.push(h("b", {}, "The new times for next time were not saved: "), `${m.failure}. Nothing was written.`,
      h("p", {}, "You had set: ", dotted(m.not_saved.map(timeChange))));
  } else {
    if (m.changed.length) kids.push(h("b", {}, "Changed in the session, for next time: "), someTimes(m.changed));
    if (m.remarks.length) kids.push(h("ul", {}, m.remarks.map((r) => h("li", {}, `${r.name}: ${r.remark}`))));
    if (missed.length && (isDirty() || typing())) kids.push(h("p", { id: "session-behind" }, behindText()));
    if (m.not_saved.length) kids.push(h(m.changed.length ? "p" : "div", {}, h("b", {}, "Not saved for next time:")),
      h("ul", {}, m.not_saved.map((c) => h("li", {}, timeChange(c), c.reason ? `: ${c.reason}` : ""))));
  }
  return h("div", { id: "session-message", class: wrong ? "error" : "ok" },
    h("div", { id: "session-text" }, kids),
    h("button", { id: "session-ok", title: "Close this message", onclick: closeSessionMessage }, "OK"));
}
function drawSessionBox() { const box = $("#session-message"); if (box) box.replaceWith(sessionBox()); }
async function closeSessionMessage() {
  if (!sessionMessage) return;
  const id = sessionMessage.id;
  sessionMessageRead = id; sessionMessage = null;
  drawSessionBox();
  // With no answer the message is still there for the next page to show.
  try {
    await ask("/api/message-read", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
  } catch { /* the editor is gone */ }
}

// «Start workout»: save first, with the same checks as Save, and start a
// session only when the save went through. Off while a session runs: the
// start never stops one.
const SESSION_RUNNING = "A session is running";
let starting = false;
function startButton() {
  const off = sessionRunning || starting;
  return h("button", {
    id: "start", class: "primary go", disabled: off, onclick: startWorkout,
    title: sessionRunning ? SESSION_RUNNING : `Save, then start the ${w("workout")}`,
  }, sessionRunning ? SESSION_RUNNING : starting ? "Starting…" : `▶  Start ${w("workout")}`);
}
// On an edit tab the same words lead to Workout now and start nothing: you
// see what is picked first, and start there. The Start there gets the focus,
// so Enter starts.
function toStartButton() {
  return h("button", {
    id: "to-start", class: "go",
    title: `Show ${W("workout")} now, where you see the pick and start`,
    onclick: () => {
      editPage = "workout";
      render();
      const start = $("#start");
      if (start) start.focus();
    },
  }, `▶  Start ${w("workout")}`);
}
async function startWorkout() {
  if (starting || sessionRunning || !doc) return;
  // A save is on its way (a pick changed a moment ago, or a disk): its
  // answer first. Every save ends, with an answer or by its timeout.
  // A save that was not saved has said why: Start stops there, and its
  // notice stays.
  while (saving || pickSaving) {
    if (!(await (saving ? saveEnded() : pickSaving))) return;
  }
  if (starting || sessionRunning || !doc) return;
  // Start saves the whole file first, as every disk does: it names what has
  // unsaved changes and asks, and starts nothing when the answer is no.
  const unsaved = unsavedUnits().map((x) => x.name);
  if (unsaved.length && !confirm(`Save first, then start?\n\nUnsaved: ${unsaved.join(", ")}.`)) {
    notice("ok", h("b", {}, "Not started. "), `Nothing was saved. Unsaved: ${unsaved.join(", ")}.`);
    return;
  }
  starting = true;
  const b = $("#start");
  if (b) b.replaceWith(startButton());
  try {
    if (!(await save())) return;
    // Never sent again by itself: the user presses once more.
    let res, body, refusal = null;
    const used = token;
    try {
      res = await fetch("/api/start", { method: "POST", signal: saveSignal(), headers: { "X-Edit-Token": token } });
      body = await readBody(res);
      if (res.status === 403) refusal = await renewToken(used);
    } catch (e) {
      notice("error", h("b", {}, "Not started. "), timedOut(e)
        ? `The editor did not answer within ${Math.round(saveTimeoutMs / 1000)} seconds, so the page stopped waiting. The ${w("workout")} may still start: wait a moment before you try again.`
        : "The editor does not answer. It may have been closed: start it again.");
      return;
    }
    const j = body.json || {};
    if (res.status === 200) {
      notice("ok", h("b", {}, "Started. "), `Saved, and the ${w("workout")} starts in a moment.`);
      setTimeout(checkSession, 4000);
    } else if (res.status === 422 && Array.isArray(j.errors)) {
      notice("error", h("b", {}, "Not started. "), "The workout file must be fixed first:", errorList(j.errors));
    } else if (res.status === 403) {
      notice("error", h("b", {}, "Not started: the editor refused this page. "), (refusal || "It has been started again since this page was opened. Press the button once more.") + stillHere());
    } else {
      notice("error", h("b", {}, "Not started. "), j.error || `The editor answered ${res.status}: ${body.text.slice(0, 300)}`);
    }
  } finally {
    starting = false;
    const again = $("#start");
    if (again) again.replaceWith(startButton());
  }
}

// The X, «Stop HomeGym»: ends the editor, and a session that runs. The only
// question is about changes that would be lost.
let quitting = false, stoppedAll = false;
async function quitHomeGym() {
  if (quitting) return;
  quitting = true;
  const button = () => $("#quit");
  if (button()) button().disabled = true;
  try {
    // A save on its way is let through first; one that fails leaves its
    // change unsaved, and the question names it.
    while (saving || pickSaving) await (saving ? saveEnded() : pickSaving);
    const unsaved = unsavedUnits().map((x) => x.name);
    if (isDirty() && !confirm(`Stop without saving?${unsaved.length ? `\n\nUnsaved: ${unsaved.join(", ")}.` : ""}`)) return;
    // Never sent again by itself: the user presses once more.
    let res, body, refusal = null;
    const used = token;
    try {
      res = await fetch("/api/quit", { method: "POST", signal: saveSignal(), headers: { "X-Edit-Token": token } });
      body = await readBody(res);
      if (res.status === 403) refusal = await renewToken(used);
    } catch (e) {
      notice("error", h("b", {}, "Not stopped from here. "), timedOut(e)
        ? "The editor did not answer in time. Try again in a moment."
        : "The editor does not answer. It may be stopped already.");
      return;
    }
    const j = body.json || {};
    if (res.status === 200) showStopped(j.all);
    else if (res.status === 403) notice("error", h("b", {}, "Not stopped: the editor refused this page. "), (refusal || "It has been started again since this page was opened. Press ✕ once more to stop it.") + stillHere());
    else notice("error", h("b", {}, "Not stopped. "), `${j.error || `The editor answered ${res.status}`}.`);
  } finally {
    quitting = false;
    if (button()) button().disabled = false;
  }
}
// Nothing answers any more, so the page asks nothing and holds nobody back.
function showStopped(all) {
  stoppedAll = true;
  document.body.replaceChildren(h("div", { class: "stopped-page" },
    h("h1", {}, all ? "HomeGym is stopped." : "This editor is stopped."),
    h("p", {}, "You can close this tab.")));
}

// "exercise set 'X', row 3" and the like, as store.py and content.py name a
// place: open that set and point at that row.
function placeOf(where) {
  const quoted = String.raw`(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")`;
  const unq = (a, b) => (a ?? b ?? "").replace(/\\(.)/g, "$1");
  let m = where.match(new RegExp(String.raw`^(exercise set|stretch set) ${quoted}(?:, row (\d+))?`));
  if (m) {
    const list = m[1] === "exercise set" ? exerciseSets() : stretchSets();
    const i = list.findIndex((b) => norm(b.name) === norm(unq(m[2], m[3])));
    if (i < 0) return null;
    return { page: m[1] === "exercise set" ? "esets" : "ssets", index: i, row: m[4] ? list[i].rows[Number(m[4]) - 1] : null };
  }
  m = where.match(/^(exercise pool|stretch pool)(?:, row (\d+))?/);
  if (m) {
    const list = m[1] === "exercise pool" ? exercisePool() : stretchPool();
    return { page: m[1] === "exercise pool" ? "epool" : "spool", row: m[2] ? list[Number(m[2]) - 1] : null };
  }
  m = where.match(/^(exercise set|stretch set) (\d+)/);
  if (m) return { page: m[1] === "exercise set" ? "esets" : "ssets", index: Number(m[2]) - 1, row: null };
  if (/^tonight/.test(where)) return { page: "workout", row: null };
  if (/^settings/.test(where)) return { page: "settings", row: null };
  return null;
}
function goTo(place) {
  editPage = place.page;
  if (place.page === "esets" && place.index !== undefined) { ei = place.index; closed.esets = false; }
  if (place.page === "ssets" && place.index !== undefined) { si = place.index; closed.ssets = false; }
  if (place.page === "epool") search.epool = "";
  if (place.page === "spool") search.spool = "";
  if (place.row) { pointedRow = place.row; focusAfter = { row: place.row, field: "name" }; }
  render();
}
function errorList(errors) {
  return h("ul", {}, errors.map((e) => {
    const place = e.where ? placeOf(e.where) : null;
    return h("li", {},
      e.where ? (place ? h("button", { class: "link where", title: "Show it", onclick: () => goTo(place) }, e.where) : h("span", { class: "where" }, e.where)) : null,
      e.where ? ": " : null, e.message);
  }));
}

// Writes settings.json. True when it wrote, false when the file already
// held this, null when it failed (and a notice says why).
async function saveOwnSettings() {
  // A change made while the request is on its way is not saved yet.
  const sent = sameText(ownSettings());
  let res, body;
  try {
    res = await ask("/api/settings", {
      method: "PUT", limited: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: settingsVersion, settings: ownSettings() }),
    });
    body = await readBody(res);
  } catch (e) {
    notice("error", h("b", {}, "Not saved. "), noAnswer(e));
    return null;
  }
  const j = body.json || {};
  if (res.status === 200) {
    const wrote = (j.version ?? null) !== settingsVersion;
    settingsVersion = j.version ?? null;
    saved.settings = sent;
    return wrote;
  }
  if (res.status === 409 && j.error === "stale") {
    notice("error", h("b", {}, "Not saved: settings.json changed after this page read it. "),
      "Another window or program has written it since. Nothing was saved.",
      h("div", { class: "actions" },
        h("button", { onclick: () => { if (confirm("Reload the files? This discards your changes here.")) { hideNotice(); load(); } } }, "Reload the files (discards your changes here)")));
    return null;
  }
  if (res.status === 422 && Array.isArray(j.errors)) {
    notice("error", h("b", {}, "Not saved. "), j.errors.length === 1 ? "One setting must be fixed first:" : `${j.errors.length} settings must be fixed first:`, errorList(j.errors));
    return null;
  }
  if (res.status === 403) {
    notice("error", h("b", {}, "Not saved: the editor refused this page. "), res.refusal);
    return null;
  }
  notice("error", h("b", {}, "Not saved. "), j.error || `The editor answered ${res.status}: ${body.text.slice(0, 300)}`);
  return null;
}
// True when the files now hold what the page sent: the settings first, since
// the workout file is checked with them. Every disk calls it: the whole
// workout file goes, and the settings when they changed. unit is the one
// whose disk was used, so the notice can say what else was saved with it.
async function save(overVersion, unit) {
  if (saving || !doc) return false;
  const also = unit ? unsavedUnits().filter((x) => !covers(unit, x)).map((x) => x.name) : [];
  saving = true;
  // Not saved: a pick that waited for this answer is not sent after it. Its
  // own notice would take the place of this save's, and the pick stays
  // unsaved with its disk.
  let ended = false;
  const finish = (ok) => { ended = true; finishSave(ok); };
  const failSave = () => { pickQueued = false; finish(false); };
  // Whatever happens below, the save ends: saving never stays on.
  try {
  updateSaveBars();
  setStatus("Saving…");
  // Whether the workout file had unsaved changes when the disk was used.
  const docWasUnsaved = docUnsaved();
  const savedNotice = () => notice("ok",
    unit ? h("b", {}, `Saved: ${unit.name}${also.length ? `, and also ${also.join(", ")}` : ""}.`) : "Saved.",
    sessionRunning ? ` ${SESSION_NOTE}` : "");
  let wroteSettings = false;
  if (settingsUnsaved()) {
    const done = await saveOwnSettings();
    if (done === null) { failSave(); return false; }
    wroteSettings = done;
    if (!docWasUnsaved && overVersion === undefined) {
      // Only settings changed: the workout file is not sent at all, so a
      // file a session wrote meanwhile is neither refused nor written over.
      finish(true);
      if (!isDirty()) setStatus(wroteSettings ? `Saved ${new Date().toTimeString().slice(0, 5)}` : "");
      if (wroteSettings) savedNotice();
      else notice("ok", "Nothing to save: the file already holds this.");
      checkSession();
      return true;
    }
  }
  // When the workout file is then not saved, the notice says the settings were.
  const failed = (...kids) => notice("error", ...kids, wroteSettings ? h("p", { id: "settings-saved" }, "Your settings were saved (settings.json); the workout file was not.") : null);
  let res, body;
  // What is sent, taken in the same step as the body: a change made while
  // the request is on its way is not saved yet, and stays unsaved.
  const sentDoc = docSnapshot();
  try {
    res = await ask("/api/doc", {
      method: "PUT", limited: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: overVersion ?? version, doc: toSave() }),
    });
    body = await readBody(res);
  } catch (e) {
    failSave();
    failed(h("b", {}, "Not saved. "), noAnswer(e));
    return false;
  }
  const j = body.json || {};
  if (res.status === 200) {
    // The version is the file's sha256: the same one back means the server
    // wrote nothing, because the file already held this.
    const wrote = wroteSettings || j.version !== (overVersion ?? version);
    version = j.version ?? version;
    saved.doc = sentDoc;
    tickMovedFrom.clear();
    // Saved over the session's times, as the button said: they no longer hold.
    if (overVersion !== undefined && missed.length) { missed = []; closeSessionMessage(); }
    finish(true);
    if (!isDirty()) setStatus(wrote ? `Saved ${new Date().toTimeString().slice(0, 5)}` : "");
    if (wrote) savedNotice();
    else notice("ok", "Nothing to save: the file already holds this.");
    checkSession();
    return true;
  }
  if (res.status === 409 && j.version && isDirty()) {
    // Said at once; what changed the file is asked for before the save ends,
    // so the disks stay off until there is something to choose.
    failed(h("b", {}, "Not saved: the workout file changed after this page read it. "), "Looking for what changed it…");
    await checkSession();
  }
  failSave();
  if (res.status === 409) {
    if (j.version === null || j.version === undefined) {
      failed(h("b", {}, "Not saved. "), "The workout file was removed after this page read it.");
      return false;
    }
    if (!isDirty()) {
      // Nothing here to keep: the file on disk is the newer one (a session
      // that ended wrote its times for next time, or another window saved).
      // It is read again, and never offered to be written over.
      await reloadDoc();
      if (doc) notice("info", h("b", {}, "The workout file had changed since this page read it, so the page has read it again. "),
        "A session that ended, or another window, saved it. You had no unsaved changes, and nothing was written. Look it over, then press the button again.");
      return false;
    }
    const times = missedTimes();
    failed(h("b", {}, `Not saved: ${times.length ? changedBySession(j.version) : "the workout file changed after this page read it"}. `),
      times.length ? [h("div", { class: "session-times" }, someTimes(times)), "Pick one:"]
        : "Another window or program has saved it since. Pick one:",
      h("div", { class: "actions" },
        h("button", { onclick: () => { if (!isDirty() || confirm("Reload the file? This discards your changes here.")) { hideNotice(); load(); } } }, "Reload the file (discards your changes here)"),
        h("button", { class: "primary", onclick: () => { hideNotice(); save(j.version, unit); } }, times.length ? "Save mine over it (drops the new times)" : "Save mine over it")));
    return false;
  }
  if (res.status === 422 && Array.isArray(j.errors)) {
    failed(h("b", {}, "Not saved. "), j.errors.length === 1 ? "One thing must be fixed first:" : `${j.errors.length} things must be fixed first:`, errorList(j.errors));
    return false;
  }
  if (res.status === 403) {
    failed(h("b", {}, "Not saved: the editor refused this page. "), res.refusal);
    return false;
  }
  failed(h("b", {}, "Not saved. "), `The editor answered ${res.status}: ${j.error || body.text.slice(0, 300)}`);
  return false;
  } catch (e) {
    if (!ended) failSave();
    notice("error", h("b", {}, "Not saved. "), `The page failed: ${e}`);
    return false;
  } finally {
    if (!ended) failSave();
  }
}
// The save's answer is in: the disks and the status as they now stand.
let saveWaiters = [];
function finishSave(ok) {
  saving = false;
  markDirty();
  if (pickQueued) { pickQueued = false; savePickSoon(); }
  const waiters = saveWaiters;
  saveWaiters = [];
  for (const done of waiters) done(ok === true);
}
// Resolves when the save on its way has its answer: true when it was saved.
function saveEnded() { return new Promise((done) => saveWaiters.push(done)); }

window.addEventListener("beforeunload", (e) => { if (!stoppedAll && isDirty()) { e.preventDefault(); e.returnValue = ""; } });
setInterval(() => { if (doc && !stoppedAll) checkSession(); }, 30000);
load();
"""

# The name grammar in the page: a line-by-line port of namecell.py, so the page
# reads a cell exactly as the reader does: the same parts, the same
# probabilities, and an error where the reader refuses the cell. Only the
# wording of an error is the page's own. A shared table in
# tests/unit/test_editor_page.py runs both. One known gap: Python's float()
# also reads digits from other scripts (e.g. Arabic-Indic); the page does not.
_NAMECELL_JS = r"""
// Whitespace as Python's str.split() and str.strip() see it.
const PY_SPACE = "\\t\\n\\v\\f\\r \\x1c-\\x1f\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
const PY_SPACES = new RegExp(`[${PY_SPACE}]+`);
const PY_STRIP = new RegExp(`^[${PY_SPACE}]+|[${PY_SPACE}]+$`, "g");
function pyWords(s) { return s.split(PY_SPACES).filter(Boolean); }
function pyStrip(s) { return s.replace(PY_STRIP, ""); }
// content.normalize_name: whitespace and letter case ignored.
function normName(s) { return pyWords(s).join(" ").toLowerCase(); }
// Python's float() for one token: a number, inf or nan; null when it is none.
const PY_DIGITS = "\\d(?:_?\\d)*";
const PY_DECIMAL = new RegExp(`^[+-]?(?:${PY_DIGITS}(?:\\.(?:${PY_DIGITS})?)?|\\.${PY_DIGITS})(?:[eE][+-]?${PY_DIGITS})?$`);
const PY_SPECIAL = /^([+-]?)(inf|infinity|nan)$/i;
function pyFloat(s) {
  if (PY_DECIMAL.test(s)) return Number(s.replace(/_/g, ""));
  const m = s.match(PY_SPECIAL);
  if (!m) return null;
  return m[2].toLowerCase() === "nan" ? NaN : m[1] === "-" ? -Infinity : Infinity;
}
// namecell._probability_token: a dotted value strictly between 0 and 1, or a
// percent strictly between 0 and 100. "3", "1.0" and "100%" are names.
function probabilityToken(token) {
  if (token.endsWith("%")) {
    const percent = pyFloat(token.slice(0, -1));
    return percent !== null && 0 < percent && percent < 100 ? percent / 100 : null;
  }
  if (!token.includes(".")) return null;
  const value = pyFloat(token);
  return value !== null && 0 < value && value < 1 ? value : null;
}
function splitProbability(part) {
  const tokens = pyWords(part);
  const probability = probabilityToken(tokens[tokens.length - 1]);
  if (probability === null) return [part, null];
  return [tokens.slice(0, -1).join(" "), probability];
}
const occurrences = (s, sub) => s.split(sub).length - 1;
function partition(s, sep) {
  const i = s.indexOf(sep);
  return i < 0 ? [s, ""] : [s.slice(0, i), s.slice(i + sep.length)];
}
class NameCellError extends Error {}
function expandBrackets(text) {
  if (!text.includes("[") && !text.includes("]")) return text;
  if (occurrences(text, "[") !== occurrences(text, "]")) throw new NameCellError("the [ ] brackets do not pair up");
  if (occurrences(text, "[") > 1) throw new NameCellError("only one [ ] group is allowed; write the // or && form for more");
  if (text.indexOf("]") < text.indexOf("[")) throw new NameCellError("the [ ] brackets do not pair up");
  const [prefix, rest] = partition(text, "[");
  const [inner, suffix] = partition(rest, "]");
  for (const outside of [prefix, suffix]) {
    if (outside.includes("//") || outside.includes("&&")) throw new NameCellError("a [ ] group cannot be mixed with // or && outside it; write the spelled-out form");
  }
  const hasAlternatives = inner.includes("//"), hasParts = inner.includes("&&");
  if (hasAlternatives && hasParts) throw new NameCellError("a [ ] group holds either // or &&, not both");
  if (!hasAlternatives && !hasParts) throw new NameCellError("a [ ] group needs // or && between its items");
  const separator = hasAlternatives ? "//" : "&&";
  const items = inner.split(separator).map(pyStrip);
  if (items.some((item) => !item)) throw new NameCellError("the [ ] group has an empty item");
  const spliced = items.map((item) => {
    const tokens = pyWords(item);
    const last = tokens[tokens.length - 1];
    const weight = probabilityToken(last) !== null ? last : null;
    if (weight !== null) {
      if (!hasAlternatives) throw new NameCellError("a chance makes no sense in a [ && ] group: every part is run");
      item = tokens.slice(0, -1).join(" ");
      if (!item) throw new NameCellError("an item in the [ ] group is only a chance, with no name");
    }
    const name = pyWords(`${prefix} ${item} ${suffix}`).join(" ");
    const words = pyWords(name);
    if (probabilityToken(words[words.length - 1]) !== null) throw new NameCellError("a chance goes at the end of its own item inside the [ ]");
    return weight === null ? name : `${name} ${weight}`;
  });
  return spliced.join(` ${separator} `);
}
const fmtPct = (p) => `${Math.round(p * 100)} %`;
function parseCellText(text) {
  const expanded = expandBrackets(text);
  const chunks = expanded.split("//").map(pyStrip);
  const single = chunks.length === 1;
  const raw = [];
  for (const chunk of chunks) {
    if (!chunk) throw new NameCellError("an empty name next to //");
    const parts = chunk.split("&&").map(pyStrip);
    if (parts.some((part) => !part)) throw new NameCellError("an empty name next to &&");
    const [trimmed, probability] = splitProbability(parts[parts.length - 1]);
    if (probability !== null) {
      if (single) throw new NameCellError("a chance on the only alternative means nothing: add // alternatives or remove it");
      if (!trimmed) throw new NameCellError("an alternative that is only a chance has no name");
      parts[parts.length - 1] = trimmed;
    }
    raw.push({ parts, p: probability });
  }
  const labelled = raw.filter((a) => a.p !== null).map((a) => a.p);
  const total = labelled.reduce((s, p) => s + p, 0);
  if (total > 1 + 1e-6) throw new NameCellError(`the chances add up to ${fmtPct(total)}, more than 100 %`);
  const unlabelled = raw.length - labelled.length;
  let share = 0;
  if (unlabelled) {
    const remainder = 1.0 - total;
    if (remainder <= 1e-6) throw new NameCellError("the chances use up 100 %, so nothing is left for the alternatives without one");
    share = remainder / unlabelled;
  } else if (Math.abs(total - 1) > 1e-6) {
    throw new NameCellError(`the chances add up to ${fmtPct(total)}, not 100 %: make them 100 %, or leave one without a chance`);
  }
  return raw.map((a) => ({ parts: a.parts, p: a.p !== null ? a.p : share }));
}
// The cell as the page uses it: { alts, plain }, or { error }.
function parseCell(raw) {
  let alts;
  try { alts = parseCellText(String(raw ?? "")); }
  catch (e) { if (e instanceof NameCellError) return { error: e.message }; throw e; }
  return { alts, plain: alts.length === 1 && alts[0].parts.length === 1 };
}
"""
_JS = _JS.replace("__NAMECELL_JS__\n", _NAMECELL_JS.lstrip("\n"))


_PAGE = (
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="edit-token" content="__EDIT_TOKEN__">
<title>Workouts</title>
<style>"""
    + _CSS
    + STATS_CSS
    + """</style>
</head>
<body>
<div id="app"></div>
<datalist id="exercise-names"></datalist>
<datalist id="stretch-names"></datalist>
<script>"""
    + _JS
    + STATS_JS
    + """</script>
</body>
</html>
"""
)
