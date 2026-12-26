"""Nothing may follow a module's ``if __name__ == "__main__":`` block.

Run as ``python -m``, the block starts a server or a session and blocks
there, so a function defined after it never exists while the program runs:
every call to it fails, though a test that imports the module sees it fine.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import homegym

PACKAGE = Path(homegym.__file__).parent
MODULES = sorted(PACKAGE.glob("*.py"))


def _is_main_block(node: ast.stmt) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


@pytest.mark.parametrize("module", MODULES, ids=lambda p: p.name)
def test_the_main_block_is_the_last_statement(module):
    body = ast.parse(module.read_text(encoding="utf-8")).body
    blocks = [i for i, node in enumerate(body) if _is_main_block(node)]
    assert len(blocks) <= 1
    if blocks:
        after = body[blocks[0] + 1 :]
        assert not after, (
            f"{module.name}: line {after[0].lineno} comes after the "
            f'if __name__ == "__main__" block, so it does not exist while '
            f"the program runs"
        )


def test_the_check_finds_the_main_blocks():
    found = [
        m.name
        for m in MODULES
        if any(_is_main_block(n) for n in ast.parse(m.read_text("utf-8")).body)
    ]
    assert "edit.py" in found and "__main__.py" in found
