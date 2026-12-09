"""status_prompt_block — estado MCP real en el system prompt.

Cliente #1 (03-dic): preguntó por Blender vía MCP y el modelo confabuló
("Multi-Client Protocol", plugin inexistente) porque el harness no le decía
qué servidores había cargado. El bloque inyecta la verdad de la sesión.
"""

from __future__ import annotations

from typing import Any

import pytest

from tlamati import cli
from tlamati.core.loop import LoopResult
from tlamati.core.messages import Usage
from tlamati.mcp.client import status_prompt_block


class TestStatusPromptBlock:
    def test_sin_servidores_lo_dice_explicito(self) -> None:
        bloque = status_prompt_block(["terminal", "read_file", "search_files"])
        assert "NINGÚN servidor MCP conectado" in bloque
        assert "No inventes" in bloque

    def test_servidor_conectado_lista_tools(self) -> None:
        names = ["terminal", "mcp__blender__get_scene", "mcp__blender__run_code"]
        bloque = status_prompt_block(names)
        assert "'blender' CONECTADO: 2 tools" in bloque

    def test_varios_servidores_y_fallos(self) -> None:
        names = ["mcp__blender__get_scene", "mcp__unreal__manage_actor"]
        errors = [("unreal", "conexión rehusada 127.0.0.1:8000")]
        bloque = status_prompt_block(names, errors)
        assert "'blender' CONECTADO" in bloque
        assert "'unreal' FALLÓ: conexión rehusada" in bloque

    def test_tools_no_mcp_no_cuentan(self) -> None:
        bloque = status_prompt_block(["terminal", "mcp_parecido"])
        assert "NINGÚN servidor MCP conectado" in bloque

    def test_naming_real_single_underscore_con_server_names(self) -> None:
        """Bug 08-dic confirmado: make_mcp_tools genera mcp_<server>_<tool>
        (underscore simple) pero el bloque buscaba mcp__ (doble) → con
        servidor vivo decía "NINGÚN servidor conectado". El fix usa los
        nombres de servidor (los callers tienen los clients)."""
        names = ["terminal", "mcp_unreal_call_tool", "mcp_unreal_describe_toolset"]
        bloque = status_prompt_block(names, None, server_names=["unreal"])
        assert "'unreal' CONECTADO: 2 tools" in bloque
        assert "NINGÚN" not in bloque

    def test_sin_server_names_el_viejo_naming_doble_sigue_funcionando(self) -> None:
        """Fallback de compatibilidad: parseo mcp__ sigue vivo."""
        bloque = status_prompt_block(["mcp__blender__get_scene"])
        assert "'blender' CONECTADO: 1 tools" in bloque

    def test_server_conectado_cero_tools_no_aparece(self) -> None:
        """Servidor que conectó pero expuso 0 tools: no mentir con CONECTADO."""
        bloque = status_prompt_block(["terminal"], None, server_names=["fantasma"])
        assert "NINGÚN servidor MCP conectado" in bloque


class TestBlockLlegaAlPromptHeadless:
    """Integración: _run_headless debe inyectar el bloque en el system prompt."""

    async def test_system_prompt_contiene_estado_mcp(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        captured: dict[str, Any] = {}

        async def fake_run_loop(provider: Any, system: str, **kw: Any) -> LoopResult:
            captured["system"] = system
            return LoopResult(
                final_text="OK",
                stop_reason="end_turn",
                turns=1,
                usage=Usage(input_tokens=1, output_tokens=1),
            )

        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
        monkeypatch.chdir(tmp_path)
        # Aislar del config real del home (trae servidor MCP que intentaría conectar)
        monkeypatch.setattr(
            cli, "CONFIG_PATHS", (tmp_path / "tlamati.yaml", tmp_path / "config.yaml")
        )
        monkeypatch.setattr(cli, "run_loop", fake_run_loop)
        args = cli.build_parser().parse_args(
            ["-p", "x", "--no-session", "--no-audit", "--no-memory", "--quiet"]
        )
        rc = await cli._run_headless(args)
        assert rc == 0
        assert "## Estado MCP de ESTA sesión" in captured["system"]
        assert "NINGÚN servidor MCP conectado" in captured["system"]
