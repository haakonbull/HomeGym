"""The look the pages share: the colours, the background and the card.

The editor's page (:mod:`.editor_page`) and the training history
(:mod:`.history_page`) are served apart, and each holds all its own CSS; both
start from this, so they read as one program.
"""

LOOK_CSS = r"""
  /* Everything sits on the dark gradient the session view uses: near-black
     panels, warm white text, and red as the one accent. */
  :root {
    color-scheme: dark;
    --text: #f2efe9; --dim: #b3aca3; --faint: #7d776f;
    --panel: rgba(16, 17, 20, 0.86); --panel-2: rgba(255, 255, 255, 0.05);
    --line: rgba(255, 255, 255, 0.10);
    --accent: #e0483e; --accent-hover: #f25c51;
    --own: #ffd6cf; --own-bg: rgba(224, 72, 62, 0.20); --own-border: rgba(240, 92, 81, 0.85);
    --warn: #f2a541; --err: #ff6f6f; --err-bg: rgba(255, 111, 111, 0.14);
  }
  * { box-sizing: border-box; }
  body {
    font-family: sans-serif; margin: 0; color: var(--text); min-height: 100vh;
    background: linear-gradient(#16181c, #0a0b0d) fixed;
  }
  .card {
    max-width: 46rem; margin: 1.4rem auto 3rem; padding: 1.3rem 1.6rem 1.6rem; background: var(--panel);
    border: 1px solid var(--line); border-radius: 8px; box-shadow: 0 10px 40px rgba(0, 0, 0, 0.45); backdrop-filter: blur(6px);
  }
"""
