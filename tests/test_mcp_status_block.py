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
