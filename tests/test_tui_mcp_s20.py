"""s20 — INVARIANTE: la cara interactiva (TUI) expone las MISMAS tools MCP
que el headless. Antes del fix, _setup_run nunca llamaba a
parse_mcp_config/load_mcp_servers: las tools mcp_* solo existían en el camino
headless (tlamati -p), y el fundador veía "0 eventos mcp_*" en la TUI aunque
el audit DB tenía 17 eventos headless reales.

El test NO hace snapshot de nombres (frágil): arranca un servidor MCP de
verdad (fake_mcp_server.py, subprocess stdio) y compara el CONJUNTO de tools
que produce cada camino para la MISMA config. Si la TUI vuelve a perder MCP,
los conjuntos divergen y el test falla.

asyncio_mode=auto del proyecto (sin @pytest.mark.anyio)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import yaml

from tlamati.mcp.client import close_mcp, load_mcp_servers, parse_mcp_config
from tlamati.tui import app as tui_app

FAKE = str(Path(__file__).parent / "fake_mcp_server.py")


def _mcp_cfg(mode: str = "ok") -> dict[str, Any]:
    return {
        "mcp": {
            "servers": [
                {"name": "fake", "command": [sys.executable, FAKE, mode]},
            ]
        }
    }


class _FakeApp:
    """Reemplaza TlamatiApp: captura las mcp_tools que run_tui_async le pasa y
    NO levanta Textual (run_async no-op). Así el test cubre el cableado
    real resolve→load→make_mcp_tools→constructor sin depender del driver."""

    last_mcp_tools: list[Any] | None = None

    def __init__(self, **kwargs: Any) -> None:
        _FakeApp.last_mcp_tools = list(kwargs.get("mcp_tools") or [])

    async def run_async(self) -> None:
        return None


async def test_tui_exposes_same_mcp_tools_as_headless(
    monkeypatch, tmp_path: Path
) -> None:
    cfg = _mcp_cfg()
    cfg_path = tmp_path / "mcp.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))

    # --- camino HEADLESS: el que YA funcionaba (cli.py::_run_headless) ------
    servers, errors = parse_mcp_config(cfg["mcp"])
    assert errors == []
    headless_report = await load_mcp_servers(servers)
    headless_names = {t.name for t in headless_report.tools}
    await close_mcp(headless_report.clients)
    assert headless_names, "el servidor fake debe exponer tools (echo/add)"

    # --- camino TUI: run_tui_async con el MISMO override --------------------
    monkeypatch.setattr(tui_app, "TlamatiApp", _FakeApp)
    _FakeApp.last_mcp_tools = None
    rc = await tui_app.run_tui_async(mcp_config=str(cfg_path))
    assert rc == 0
    tui_tools = _FakeApp.last_mcp_tools
    assert isinstance(tui_tools, list), "run_tui_async debe pasar mcp_tools a la app"
    tui_names = {t.name for t in tui_tools}

    # --- EL INVARIANTE ------------------------------------------------------
    assert tui_names == headless_names
    # y que no es un conjunto vacío disfrazado de igualdad
    assert all(n.startswith("mcp_fake_") for n in tui_names)


async def test_tui_no_mcp_flag_skips_servers(monkeypatch, tmp_path: Path) -> None:
    """--no-mcp (kill switch) debe dejar la TUI SIN tools MCP aunque la config
    declare servidores — misma semántica que headless."""
    cfg = _mcp_cfg()
    cfg_path = tmp_path / "mcp.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))

    monkeypatch.setattr(tui_app, "TlamatiApp", _FakeApp)
    _FakeApp.last_mcp_tools = None
    rc = await tui_app.run_tui_async(mcp_config=str(cfg_path), no_mcp=True)
    assert rc == 0
    assert _FakeApp.last_mcp_tools == []


async def test_tui_failsoft_server_down(monkeypatch, tmp_path: Path) -> None:
    """Servidor que no arranca (die_immediately) = fail-soft: la TUI arranca
    igual, sin esas tools, sin raise (mismo contrato que headless)."""
    cfg = _mcp_cfg("die_immediately")
    cfg_path = tmp_path / "mcp.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))

    monkeypatch.setattr(tui_app, "TlamatiApp", _FakeApp)
    _FakeApp.last_mcp_tools = None
    rc = await tui_app.run_tui_async(mcp_config=str(cfg_path))
    assert rc == 0
    assert _FakeApp.last_mcp_tools == []


async def test_setup_run_registers_preloaded_mcp_tools(
    monkeypatch, tmp_path: Path
) -> None:
    """Segunda mitad del invariante: _setup_run debe meter las tools
    pre-cargadas en el Registry REAL (no solo recibirlas en __init__).
    App real vía run_test() — sin _FakeApp."""
    from tlamati.mcp.client import make_mcp_tools, MCPClient, MCPServerConfig
    from tlamati.tui.app import TlamatiApp

    monkeypatch.setenv("OPENROUTER_API_KEY", "dummy")
    monkeypatch.chdir(tmp_path)

    client = MCPClient(MCPServerConfig(name="fake", command=(sys.executable, FAKE, "ok")))
    await client.connect()
    try:
        preloaded = make_mcp_tools(client)
        app = TlamatiApp(workdir=tmp_path, session_db=str(tmp_path / "s.db"),
                         mcp_tools=preloaded)
        async with app.run_test():
            assert app.setup_error is None
            assert app.registry is not None
            registered = {t.name for t in app.registry}
            expected = {t.name for t in preloaded}
            assert expected <= registered
            # ASK + produces_untrusted innegociables siguen vivos en el Registry
            for t in preloaded:
                assert app.registry.get(t.name) is not None
    finally:
        await client.close()
