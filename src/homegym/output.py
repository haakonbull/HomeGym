"""What the program prints, whatever it is printed to.

Printed to a file, as a start with no window does, Python writes in the code
page of the PC, and one name with a letter outside it (``Łydki``, an emoji, a
folder) would end the program. Every entry point calls :func:`use_utf8` first.
"""

from __future__ import annotations

import sys


def use_utf8() -> None:
    """Make stdout and stderr write UTF-8, and never fail on a letter. With
    ``pythonw`` there may be none of them; that, or one that cannot be
    changed, is left as it is."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="backslashreplace")
        except (OSError, ValueError):  # closed, or already read from
            pass
