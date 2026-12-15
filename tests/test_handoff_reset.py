"""MODO HANDOFF-RESET (fundador 14-dic) — el flujo pedido, testeado sin red.

Flujo: al cruzar el umbral (ratio de ventana, medido con max(input_tokens
REAL del provider, estimate tiktoken)), el loop inyecta un aviso; el MISMO
modelo escribe el handoff con write_file; en la siguiente frontera el loop
compacta a CERO (marker [lee el handoff] + turno escritor) y la sesión
continúa. Sin handoff en disco NO se descarta nada.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from tlamati.context.budget import Budget
from tlamati.context.compaction import (
    CompactionConfig,
    Compactor,
    handoff_reset_instruction,
    handoff_reset_marker,
)
from tlamati.core.loop import run_loop
from tlamati.core.messages import (
    Event,
    Message,
    MessageEnd,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallStart,
    ToolResult,
    Usage,
)
from tlamati.providers.base import ToolSpec
from tlamati.tools.builtin import make_tools
from tlamati.tools.registry import Registry


class ScriptedProvider:
    """Cada stream() pop-ea el siguiente guion. input_tokens configurable
    por turno para simular el conteo REAL del provider (s23: el estimate
    tiktoken iba por debajo y el trigger nunca disparaba)."""

    model = "fake"

    def __init__(self, turns: list[tuple[list[tuple[Any, ...]], int]]) -> None:
        self.turns = turns
        self.calls: list[list[Message]] = []

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Event]:
        self.calls.append(list(messages))
        script, in_tok = self.turns.pop(0) if self.turns else ([("text", "fin")], 10)
        has_tools = False
        for step in script:
            if step[0] == "text":
                yield TextDelta(text=str(step[1]))
            elif step[0] == "tool":
                tid, name, args = str(step[1]), str(step[2]), step[3]
                yield ToolCallStart(id=tid, name=name)
                yield ToolCallArgsDelta(id=tid, args_json=json.dumps(args))
                has_tools = True
        yield MessageEnd(
            stop_reason="tool_use" if has_tools else "end_turn",
            usage=Usage(input_tokens=in_tok, output_tokens=5),
        )


def _compactor(tmp_path: Path, **kw: Any) -> Compactor:
    cfg = CompactionConfig(
        enabled=True,
        handoff_reset=True,
        handoff_at_ratio=0.20,
        handoff_dir=str(tmp_path / "handoffs"),
        **kw,
    )
    return Compactor(cfg)


class TestHandoffResetLoop:
    async def test_notice_then_write_then_zero_reset(self, tmp_path: Path) -> None:
        """El flujo COMPLETO: aviso → el modelo escribe el handoff → reset a
        cero → el modelo lee el handoff y continúa. Ventana 10000, umbral 2000;
        el provider reporta 2500 reales aunque el estimate local sea ~30."""
        events: list[tuple[str, dict[str, Any]]] = []
        # Provider dinámico: turno 1 trabaja (tool); turno 2 lee el AVISO del
        # último mensaje, extrae la ruta exacta y emite el write_file real;
        # turno 3 (post-reset) obedece el marker y lee el handoff; turno 4
        # cierra con texto.

        class WriterProvider(ScriptedProvider):
            async def stream(
                self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
            ) -> AsyncIterator[Event]:
                self.calls.append(list(messages))
                if len(self.calls) == 1:
                    # turno 1: trabajo con tool (texto puro cerraría la corrida
                    # antes de llegar a la frontera donde vive el trigger).
                    yield ToolCallStart(id="t1", name="terminal")
                    yield ToolCallArgsDelta(id="t1", args_json=json.dumps({"command": "echo ok"}))
                    yield MessageEnd(
                        stop_reason="tool_use", usage=Usage(input_tokens=2500, output_tokens=5)
                    )
                    return
                if len(self.calls) == 2:
                    notice = messages[-1].content
                    path = ""
                    for line in notice.splitlines():
                        if "HANDOFF-AUTO-" in line and "write_file" in line:
                            path = line.split("en: ", 1)[1].strip()
                    assert path, "el aviso debe llevar la ruta exacta"
                    yield ToolCallStart(id="w1", name="write_file")
                    yield ToolCallArgsDelta(
                        id="w1",
                        args_json=json.dumps(
                            {"path": path, "content": "# HANDOFF\nSIGUIENTE: paso X"}
                        ),
                    )
                    yield MessageEnd(
                        stop_reason="tool_use", usage=Usage(input_tokens=2600, output_tokens=5)
                    )
                    return
                if len(self.calls) == 3:
                    # post-reset: el marker pide LEER el handoff — el modelo
                    # obedece (tool) y la corrida llega a la frontera final.
                    marker = next(m for m in messages if "COMPACTADA A CERO" in m.content)
                    path = ""
                    for line in marker.content.splitlines():
                        if "está en: " in line:
                            path = line.split("está en: ", 1)[1].strip()
                    assert path
                    yield ToolCallStart(id="r1", name="read_file")
                    yield ToolCallArgsDelta(id="r1", args_json=json.dumps({"path": path}))
                    yield MessageEnd(
                        stop_reason="tool_use", usage=Usage(input_tokens=400, output_tokens=5)
                    )
                    return
                script, in_tok = self.turns.pop(0) if self.turns else ([("text", "fin")], 10)
                for step in script:
                    if step[0] == "text":
                        yield TextDelta(text=str(step[1]))
                yield MessageEnd(
                    stop_reason="end_turn", usage=Usage(input_tokens=in_tok, output_tokens=5)
                )

        wp = WriterProvider(
            [
                ([("text", "trabajando")], 2500),
                ([("text", "continuo")], 400),
                ([("text", "fin")], 400),
            ]
        )
        result = await run_loop(
            wp,
            system="s",
            user_prompt="tarea",
            tools=Registry(make_tools(tmp_path)),
            budget=Budget(10_000),
            compactor=_compactor(tmp_path),
            on_event=lambda k, d: events.append((k, d)),
        )
        assert result.stop_reason == "end_turn"
        kinds = [k for k, _ in events]
        assert "handoff_notice" in kinds
        comps = [d for k, d in events if k == "compaction"]
        assert len(comps) == 1 and comps[0]["mode"] == "handoff_reset"
        assert comps[0]["tokens_after"] < comps[0]["tokens_before"]
        # el handoff existe en disco
        hp = Path(comps[0]["handoff_path"])
        assert hp.is_file() and "SIGUIENTE: paso X" in hp.read_text()
        # la 4a llamada al provider (post-reset) lleva el marker LITERAL
        third = wp.calls[3]
        marker = next(m for m in third if "COMPACTADA A CERO" in m.content)
        assert "SIGUIENTE: paso X" in marker.content
        assert str(hp) in marker.content
        # el dump del rango descartado existe (seguro, no la verdad)
        assert comps[0]["dump_path"] and Path(comps[0]["dump_path"]).is_file()
        # y la historia cruda del trabajo previo YA no viaja
        assert not any(m.content == "trabajando" for m in third)

    async def test_no_reset_without_file_on_disk(self, tmp_path: Path) -> None:
        """Si el modelo NO escribe el handoff, el loop NO descarta nada: el
        aviso sigue vigente y la historia viaja intacta (jamás perder el
        hilo sin handoff en disco)."""

        # provider que hace una tool barata por turno y cierra al 4o: el
        # contexto REAL reportado (2500/10000=25%) dispara el aviso aunque el
        # estimate local sea minúsculo; sin archivo en disco no hay reset.
        class ToolThenText(ScriptedProvider):
            async def stream(
                self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
            ) -> AsyncIterator[Event]:
                self.calls.append(list(messages))
                if len(self.calls) >= 4:
                    yield TextDelta(text="fin")
                    yield MessageEnd(
                        stop_reason="end_turn", usage=Usage(input_tokens=2500, output_tokens=5)
                    )
                    return
                yield ToolCallStart(id=f"t{len(self.calls)}", name="terminal")
                yield ToolCallArgsDelta(
                    id=f"t{len(self.calls)}",
                    args_json=json.dumps({"command": f"echo {len(self.calls)}"}),
                )
                yield MessageEnd(
                    stop_reason="tool_use", usage=Usage(input_tokens=2500, output_tokens=5)
                )

        p = ToolThenText([])
        events: list[str] = []
        result = await run_loop(
            p,
            system="s",
            user_prompt="tarea",
            tools=Registry(make_tools(tmp_path)),
            budget=Budget(10_000),
            compactor=_compactor(tmp_path),
            on_event=lambda k, d: events.append(k),
        )
        assert result.stop_reason == "end_turn"
        assert "compaction" not in events
        assert events.count("handoff_notice") == 1  # un solo aviso, no spam
        # la historia final conserva TODO el trabajo (3 turnos de tools)
        tool_msgs = [m for m in result.history if m.tool_result is not None]
        assert len(tool_msgs) == 3

    async def test_provider_tokens_beat_local_estimate(self, tmp_path: Path) -> None:
        """s23: el estimate tiktoken iba POR DEBAJO del provider y el trigger
        absoluto nunca disparaba. Aquí el estimate local es minúsculo (~30
        tokens) pero el provider reporta 2500/10000 = 25% ≥ 20% → aviso SÍ."""
        p = ScriptedProvider(
            [
                ([("tool", "t1", "terminal", {"command": "true"})], 2500),
                ([("text", "fin")], 2500),
            ]
        )
        events: list[str] = []
        await run_loop(
            p,
            system="s",
            user_prompt="x",
            tools=Registry(make_tools(tmp_path)),
            budget=Budget(10_000),
            compactor=_compactor(tmp_path),
            on_event=lambda k, d: events.append(k),
        )
        assert "handoff_notice" in events

    async def test_disabled_mode_keeps_legacy_path(self, tmp_path: Path) -> None:
        """handoff_reset=False → cero avisos nuevos; el camino viejo intacto."""
        p = ScriptedProvider([([("text", "hola")], 250)])
        events: list[str] = []
        comp = Compactor(CompactionConfig(enabled=True, handoff_reset=False))
        await run_loop(
            p,
            system="s",
            user_prompt="x",
            tools=Registry(make_tools(tmp_path)),
            budget=Budget(10_000),
            compactor=comp,
            on_event=lambda k, d: events.append(k),
        )
        assert "handoff_notice" not in events


class TestCompactToHandoff:
    async def test_marker_keeps_writer_turn_and_dumps_rest(self, tmp_path: Path) -> None:
        hp = tmp_path / "H.md"
        hp.write_text("# HANDOFF\nDATO: 42", encoding="utf-8")
        history = [
            Message(role="user", content="tarea"),
            Message(role="assistant", content="viejo"),
            Message(role="user", content="[AVISO] escribe"),
            Message(
                role="assistant",
                content="escribo",
                tool_calls=[
                    _tc("w1", "write_file", {"path": str(hp), "content": "# HANDOFF\nDATO: 42"})
                ],
            ),
            Message(role="tool", tool_result=ToolResult(tool_call_id="w1", content="ok")),
        ]
        comp = _compactor(tmp_path)
        budget = Budget(100_000)
        new, report = await comp.compact_to_handoff(
            history, system="s", tools=[], budget=budget, handoff_path=str(hp)
        )
        assert report.summarized == 3
        assert "COMPACTADA A CERO" in new[0].content
        assert "DATO: 42" in new[0].content  # literal inline
        assert new[1].role == "assistant" and new[1].tool_calls  # turno escritor
        assert new[2].tool_result is not None and new[2].tool_result.tool_call_id == "w1"
        assert report.dump_path and Path(report.dump_path).is_file()
        assert "viejo" in Path(report.dump_path).read_text()

    async def test_missing_file_is_noop(self, tmp_path: Path) -> None:
        history = [Message(role="user", content="tarea")]
        comp = _compactor(tmp_path)
        new, report = await comp.compact_to_handoff(
            history,
            system="s",
            tools=[],
            budget=Budget(100_000),
            handoff_path=str(tmp_path / "NO_EXISTE.md"),
        )
        assert report.summarized == 0
        assert new == history

    async def test_orphan_tool_calls_get_receipt(self, tmp_path: Path) -> None:
        """Si la cola recorta el result del write_file, se sintetiza el
        recibo — jamás tool results huérfanos (los providers los rechazan)."""
        hp = tmp_path / "H.md"
        hp.write_text("ok", encoding="utf-8")
        history = [
            Message(role="user", content="tarea"),
            Message(
                role="assistant",
                content="",
                tool_calls=[_tc("w1", "write_file", {"path": str(hp), "content": "ok"})],
            ),
            # el result NO está (fue recortado) → recibo sintético
        ]
        comp = _compactor(tmp_path)
        new, _ = await comp.compact_to_handoff(
            history, system="s", tools=[], budget=Budget(100_000), handoff_path=str(hp)
        )
        results = [m.tool_result.tool_call_id for m in new if m.tool_result is not None]
        assert "w1" in results


class TestMessages:
    def test_instruction_carries_exact_path(self, tmp_path: Path) -> None:
        m = handoff_reset_instruction(str(tmp_path), 25_000, 128_000)
        assert m.role == "user"
        assert str(tmp_path / "HANDOFF-AUTO-") in m.content
        assert "20%" in m.content or "19%" in m.content  # pct visible
        assert "write_file" in m.content

    def test_marker_inline_literal(self) -> None:
        m = handoff_reset_marker("/x/H.md", "DATO: 42")
        assert "/x/H.md" in m.content and "DATO: 42" in m.content
        assert "read_file" in m.content


def _tc(tid: str, name: str, args: dict[str, Any]) -> Any:
    from tlamati.core.messages import ToolCall

    return ToolCall(id=tid, name=name, arguments=args, raw_arguments=json.dumps(args))
