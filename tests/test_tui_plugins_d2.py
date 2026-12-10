"""D2→TUI — INVARIANTE: la cara interactiva (TUI) carga plugins IGUAL que el
headless. Antes del fix, run_tui_async nunca llamaba load_plugins: los hooks
(no_audit/trajectory/...) solo existían en el camino headless (tlamati -p), y
una sesión interactiva no capturaba trayectoria aunque el plugin estuviera
instalado en ~/.config/tlamati/plugins/ (descubierto por el fundador el 09-dic:
"entré a tlamati y salí" sin línea [plugins] ni jsonl nuevo).

Mismo patrón que test_tui_mcp_s20: _FakeApp captura lo que run_tui_async le
pasa y no levanta Textual. El test registra un plugin de verdad (tmp_path vía
extra_dirs) y verifica que SUS hooks queden vivos en el HookRegistry que la
app recibe.

asyncio_mode=auto del proyecto (sin @pytest.mark.anyio)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tlamati.plugins import HookRegistry, load_plugins
from tlamati.tui import app as tui_app

PLUGIN_SRC = """
import os
MARK = os.environ["FAKE_PLUGIN_MARK"]

def register(hooks):
    def _before(name, args):
        with open(MARK, "a") as f:
            f.write(name + "\\n")
        return None
    hooks.add_before_tool(_before)
"""


class _FakeApp:
    """Reemplaza TlamatiApp: captura los hooks que run_tui_async le pasa y
    NO levanta Textual (run_async no-op)."""

    last_hooks: Any = None

    def __init__(self, **kwargs: Any) -> None:
        _FakeApp.last_hooks = kwargs.get("hooks")

    async def run_async(self) -> None:
        return None


async def test_tui_loads_plugins_and_passes_hooks(
    monkeypatch, tmp_path: Path
) -> None:
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    (plugins_dir / "fake_traj.py").write_text(PLUGIN_SRC, encoding="utf-8")

    # --- camino HEADLESS: el que YA funcionaba (cli.py::_run_headless) ------
    mark = tmp_path / "calls.txt"
    monkeypatch.setenv("FAKE_PLUGIN_MARK", str(mark))
    headless_hooks = HookRegistry()
    report = load_plugins(
        headless_hooks, project_root=tmp_path, extra_dirs=[plugins_dir]
    )
    assert "fake_traj" in report.loaded
    assert headless_hooks.fire_before_tool("x", {}) is None
    assert mark.read_text().split() == ["x"]

    # --- camino TUI: run_tui_async con el MISMO extra dir -------------------
    monkeypatch.setattr(tui_app, "TlamatiApp", _FakeApp)
    _FakeApp.last_hooks = None
    rc = await tui_app.run_tui_async(
        no_mcp=True, plugins_extra_dirs=[plugins_dir]
    )
    assert rc == 0
    hooks = _FakeApp.last_hooks
    assert isinstance(hooks, HookRegistry), "run_tui_async debe pasar hooks a la app"
    # el plugin descubierto quedó REGISTRADO en los hooks que recibe la app
    assert hooks.fire_before_tool("y", {}) is None
    assert mark.read_text().split() == ["x", "y"]


async def test_tui_no_plugins_flag(monkeypatch, tmp_path: Path) -> None:
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    (plugins_dir / "fake_traj2.py").write_text(PLUGIN_SRC, encoding="utf-8")
    mark = tmp_path / "calls2.txt"
    monkeypatch.setenv("FAKE_PLUGIN_MARK", str(mark))
    monkeypatch.setattr(tui_app, "TlamatiApp", _FakeApp)
    _FakeApp.last_hooks = None
    rc = await tui_app.run_tui_async(
        no_mcp=True, plugins_extra_dirs=[plugins_dir], no_plugins=True
    )
    assert rc == 0
    hooks = _FakeApp.last_hooks
    assert isinstance(hooks, HookRegistry), "aun con --no-plugins hay registry (audit interno)"
    assert hooks.fire_before_tool("z", {}) is None
    assert not mark.exists(), (
        "con no_plugins=True el discovery no debe cargar plugins de usuario"
    )
