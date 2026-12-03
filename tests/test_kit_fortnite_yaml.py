"""Kit fortnite-setup — contrato del yaml de ejemplo (regression del bug real).

Bug encontrado por el cliente #1 (03-dic): el yaml declaraba el puente de
Blender como url http://127.0.0.1:9876, pero el addon del propio kit escucha
un SOCKET TCP CRUDO con JSON propio (blender_mcp_addon.py:1431-1433) — jamás
respondería un POST JSON-RPC de MCPHTTPClient. El bridge correcto es el
servidor stdio oficial (uvx mcp-for-blender). Este test fija el contrato para
que el kit no vuelva a derivar.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from tlamati.mcp.client import parse_mcp_config

KIT = Path(__file__).parent.parent / "examples" / "fortnite-setup"


class TestKitFortniteYaml:
    def test_yaml_parsea_sin_errores(self) -> None:
        cfg = yaml.safe_load((KIT / "tlamati.yaml").read_text())
        servers, errors = parse_mcp_config(cfg.get("mcp"))
        assert errors == []
        assert [s.name for s in servers] == ["blender", "unreal"]

    def test_blender_es_stdio_no_http(self) -> None:
        cfg = yaml.safe_load((KIT / "tlamati.yaml").read_text())
        servers, _ = parse_mcp_config(cfg.get("mcp"))
        blender = next(s for s in servers if s.name == "blender")
        # El addon habla TCP crudo en 9876 — declararlo como url sería el bug.
        assert blender.url is None
        assert blender.command == ("uvx", "mcp-for-blender")

    def test_unreal_si_es_http(self) -> None:
        cfg = yaml.safe_load((KIT / "tlamati.yaml").read_text())
        servers, _ = parse_mcp_config(cfg.get("mcp"))
        unreal = next(s for s in servers if s.name == "unreal")
        # El plugin MCP oficial de UE 5.8 sí sirve Streamable HTTP.
        assert unreal.url == "http://127.0.0.1:8000/mcp"
        assert unreal.command == ()

    def test_addon_del_kit_es_socket_crudo(self) -> None:
        """Guarda la premisa del fix: si algún día el addon cambiara a HTTP
        real, este test avisa y el yaml debería revisarse."""
        src = (KIT / "blender_mcp_addon.py").read_text()
        assert "socket.socket(socket.AF_INET, socket.SOCK_STREAM)" in src
        assert "HTTPServer" not in src
