"""Entry point for ``python -m homegym``.

The orchestration lives in ``main`` so the console script (which pyproject
binds to ``homegym.main:main``) and ``python -m`` share one code path; this
module is only the ``python -m`` shim.
"""

from __future__ import annotations

from .main import main

if __name__ == "__main__":
    raise SystemExit(main())
