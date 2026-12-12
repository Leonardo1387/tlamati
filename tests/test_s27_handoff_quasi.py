"""s27 — Auditoría dogfooding 30-nov: tres fixes medidos.

1. ModelSummarizer ahora ANTEPONE SUMMARY_SYSTEM a la transcripción (medición:
   s26 compactó 291 msgs en 821 chars porque el transcript viajaba sin
   ninguna instrucción).
2. Compactor.force_summary + loop.checkpoint_turns: handoff periódico cada N
   turnos aunque el presupuesto siga en "ok" (la compactación llegaba de
   golpe al final de sesiones de 150-290 turnos).
3. Cuasi-stall con fingerprint del RESULTADO: re-runs legítimos de pipeline
   (mismo comando, output nuevo) ya NO apilan repeticiones; el bucle real
   (mismo comando, MISMO error) sigue cayendo.

Zero network: providers dobles.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from tlamati.cli import resolve_checkpoint_turns
from tlamati.context.budget import Budget
from tlamati.context.compaction import (
    SUMMARY_SYSTEM,
    CompactionConfig,
    Compactor,
    ModelSummarizer,
)
from tlamati.core.loop import QuasiStallConfig, run_loop
from tlamati.core.messages import (
    Event,
    MessageEnd,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallStart,
    Usage,
)
from tlamati.providers.base import ToolSpec
from tlamati.tools.builtin import make_tools
from tlamati.tools.registry import Registry


class _CapturingProvider:
    """Doble de ModelSummarizer: captura el prompt que recibió."""

    model = "capture"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def stream(
        self, messages: Sequence[Any], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Event]:
        self.prompts.append(messages[0].content)
        yield TextDelta(text="RESUMEN")
        yield MessageEnd(stop_reason="end_turn", usage=Usage())


class TestSummarizerInstruction:
    async def test_transcript_viaja_con_instruccion(self) -> None:
        p = _CapturingProvider()
        s = ModelSummarizer([p])
        summary, _ = await s.summarize("TRANSCRIPCIÓN-CRUDA")
        assert summary == "RESUMEN"
        assert p.prompts and p.prompts[0].startswith(SUMMARY_SYSTEM), (
            "el transcript debe ir precedido de la instrucción de handoff"
        )
        assert "TRANSCRIPCIÓN-CRUDA" in p.prompts[0]

    def test_instruccion_exige_datos_duros(self) -> None:
        # Regresión del 821-chars: la instrucción debe pedir literals y
        # fijar piso de extensión, no solo "resume".
        assert "DATOS DUROS" in SUMMARY_SYSTEM
        assert "HIPÓTESIS REFUTADAS" in SUMMARY_SYSTEM
        assert "1500-2000" in SUMMARY_SYSTEM


class _BigBudgetProvider:
    """N turnos de tool call (args fijos) y termina — para tests de loop."""

    model = "fake"

    def __init__(self, tool_turns: int, variant_fn: Any = None) -> None:
        self.turns_left = tool_turns
        self.variant_fn = variant_fn
        self.n = 0

    async def stream(
        self, messages: Sequence[Any], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Event]:
        if self.turns_left > 0:
            self.turns_left -= 1
            self.n += 1
            tid = f"c{self.n}"
            args = self.variant_fn(self.n) if self.variant_fn else {"path": "a.txt"}
            yield ToolCallStart(id=tid, name="read_file")
            yield ToolCallArgsDelta(id=tid, args_json=json.dumps(args))
            yield MessageEnd(stop_reason="tool_use", usage=Usage())
        else:
            yield TextDelta(text="TERMINADO")
            yield MessageEnd(stop_reason="end_turn", usage=Usage())


class _FakeSum:
    def __init__(self) -> None:
        self.calls = 0

    async def summarize(self, transcript: str):
        self.calls += 1
        return f"RESUMEN-{self.calls}", Usage()


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "a.txt").write_text("contenido\n" * 10)
    return tmp_path


def _registry(workdir: Path) -> Registry:
    return Registry(make_tools(workdir))


class TestCheckpointTurns:
    async def test_force_summary_dispara_sin_presupuesto(self, tmp_path: Path) -> None:
        """Budget holgado (nunca exceeded) + checkpoint_turns=3 → resumen
        forzado al cruzar el bloque de 3 turnos."""
        (tmp_path / "a.txt").write_text("x" * 400)
        fake = _FakeSum()
        comp = Compactor(
            CompactionConfig(
                retain_first=2,
                retain_recent=2,
                min_summary_target=1,
                summary_at_tokens=0,
                checkpoint_turns=3,
            ),
            fake,
        )
        result = await run_loop(
            _BigBudgetProvider(tool_turns=6),
            system="s",
            user_prompt="lee a.txt en loop",
            tools=_registry(tmp_path),
            budget=Budget(500_000),  # jamás exceeded: solo el checkpoint puede disparar
            max_turns=20,
            stall_repeats=0,
            compactor=comp,
        )
        assert result.stop_reason == "end_turn"
        assert fake.calls >= 1, "el checkpoint por turnos no forzó ningún resumen"
        # el marcador de compactación quedó en la history
        assert any(
            m.role == "user" and m.content.startswith("[CONTEXTO COMPACTADO")
            for m in result.history
        )

    async def test_checkpoint_una_vez_por_bloque(self, tmp_path: Path) -> None:
        """Dentro del mismo bloque de 90 no se re-resume cada turno."""
        (tmp_path / "a.txt").write_text("x" * 400)
        fake = _FakeSum()
        comp = Compactor(
            CompactionConfig(
                retain_first=2,
                retain_recent=2,
                min_summary_target=1,
                summary_at_tokens=0,
                checkpoint_turns=3,
            ),
            fake,
        )
        await run_loop(
            _BigBudgetProvider(tool_turns=5),  # cruza el bloque ck=1 una sola vez
            system="s",
            user_prompt="lee a.txt",
            tools=_registry(tmp_path),
            budget=Budget(500_000),
            max_turns=20,
            stall_repeats=0,
            compactor=comp,
        )
        assert fake.calls == 1, f"checkpoint disparado {fake.calls}x en un solo bloque"

    async def test_checkpoint_turns_cero_desactiva(self, tmp_path: Path) -> None:
        (tmp_path / "a.txt").write_text("x" * 400)
        fake = _FakeSum()
        comp = Compactor(
            CompactionConfig(
                retain_first=2, retain_recent=2, summary_at_tokens=0, checkpoint_turns=0
            ),
            fake,
        )
        await run_loop(
            _BigBudgetProvider(tool_turns=8),
            system="s",
            user_prompt="lee",
            tools=_registry(tmp_path),
            budget=Budget(500_000),
            max_turns=20,
            stall_repeats=0,
            compactor=comp,
        )
        assert fake.calls == 0

    def test_resolutor_config(self) -> None:
        assert resolve_checkpoint_turns({}) == 0
        assert resolve_checkpoint_turns({"compaction": {"checkpoint_turns": 40}}) == 40
        assert resolve_checkpoint_turns({"compaction": {"checkpoint_turns": "0"}}) == 0
        assert resolve_checkpoint_turns({"compaction": {"checkpoint_turns": "nope"}}) == 0


class TestQuasiStallFingerprint:
    FAST = QuasiStallConfig(similarity=0.85, window=15, warn_count=3, ask_count=5)

    async def test_output_distinto_no_apila_repeticiones(self, tmp_path: Path) -> None:
        """El patrón pipeline legítimo: comandos cuasi-idénticos (dígitos
        normalizados) pero cada lectura devuelve CONTENIDO DISTINTO (lote 1,
        lote 2, ...). ANTES s27: 4 avisos falsos en s26. Ahora: cero."""

        def variant(i: int) -> dict[str, Any]:
            return {"path": f"lote{i}.txt", "_tick": i}

        words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel"]
        for i in range(1, 9):
            (tmp_path / f"lote{i}.txt").write_text(
                f"proceso-{words[i - 1]} ok\n" + f"fila {words[i - 1]} " * 20
            )
        events: list[tuple[str, dict[str, Any]]] = []
        await run_loop(
            _BigBudgetProvider(tool_turns=8, variant_fn=variant),
            system="s",
            user_prompt="corre los lotes",
            tools=Registry(make_tools(tmp_path)),
            budget=Budget(500_000),
            max_turns=20,
            stall_repeats=0,
            quasi_stall=self.FAST,
            on_event=lambda k, d: events.append((k, d)),
        )
        assert not [e for e in events if e[0].startswith("quasi_stall")], (
            "re-runs con output nuevo no deben contar como cuasi-stall"
        )

    async def test_mismo_output_sigue_cazandose(self, tmp_path: Path) -> None:
        """Bucle real: mismas mutaciones de args Y misma salida (mismo error
        repetido) → el aviso sigue disparando (no se perdió detección)."""
        p = _BigBudgetProvider(tool_turns=6)  # args fijos → salida idéntica
        events: list[tuple[str, dict[str, Any]]] = []
        await run_loop(
            p,
            system="s",
            user_prompt="lee a.txt mil veces",
            tools=_registry(tmp_path),
            budget=Budget(500_000),
            max_turns=20,
            stall_repeats=0,
            quasi_stall=self.FAST,
            on_event=lambda k, d: events.append((k, d)),
        )
        warns = [d for k, d in events if k == "quasi_stall_warning"]
        assert warns, "mismo comando + mismo resultado debe seguir disparando el aviso"
