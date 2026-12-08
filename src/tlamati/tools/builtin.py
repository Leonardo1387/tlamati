"""Built-in toolset composition (B2/B3): files + search + terminal.

``make_tools(workdir)`` returns the full formal toolset. Order is stable
(read, write, edit, list_dir, search, terminal) because tool specs are part of
the cacheable prefix ("caching is sacred").

``sandbox``: None (default) → jaula bwrap ON si bwrap existe (CLI y evals);
True/False fuerza el modo (tests). Solo afecta a tools sandboxable (terminal).
"""

from __future__ import annotations

from pathlib import Path

from tlamati.tools.files import make_file_tools
from tlamati.tools.fotometria import make_fotometria_tools
from tlamati.tools.registry import Tool
from tlamati.tools.search import make_search_tools
from tlamati.tools.terminal import make_terminal_tools
from tlamati.tools.webfetch import make_web_fetch_tools


def make_tools(
    workdir: Path, *, sandbox: bool | None = None, sandbox_net: bool = False
) -> list[Tool]:
    """Build the built-in toolset pinned to ``workdir``."""
    return [
        *make_file_tools(workdir),
        *make_search_tools(workdir),
        *make_terminal_tools(workdir, sandbox=sandbox, sandbox_net=sandbox_net),
        *make_web_fetch_tools(),
        # P3: fotometría al FINAL — "caching is sacred": no reordenar las tools
        # existentes; las nuevas se añaden detrás.
        *make_fotometria_tools(workdir),
    ]
