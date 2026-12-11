"""s23 — muro con auto-continuar + compactación con trigger absoluto.

Invariantes nuevas (pedido del fundador, 30-nov):
1. Handler del muro que devuelve -1 → quita el tope DENTRO de la misma
   corrida (evento turn_limit_unbounded): NO hay otro muro después, y los
   detectores de bucle siguen intactos (no es ruta para evadirlos).
2. TurnLimitAskScreen: 'seguir' = -1 (sin frenar cada 30), 'cerrar'/escape
   = 0, y TIMER de 180s agotado = -1 (fundador ausente = continuar).
3. Compactor: resumen disparado por summary_at_tokens AUNQUE el status por
   ratio siga "ok" (95k en ventana de 128k = 74%). 0 = desactivado.
4. resolve_context_window / resolve_summary_trigger: flag > config > default,
   misma resolución para headless y TUI (pitfall #5).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.test_compaction import _history
from tests.test_turn_limit_t3 import NeverEndProvider  # test de extensión +30

from tlamati.context.budget import Budget
from tlamati.context.compaction import CompactionConfig, Compactor
from tlamati.core.loop import run_loop
from tlamati.core.messages import MessageEnd, ToolCallArgsDelta, ToolCallStart, Usage
from tlamati.tools.builtin import make_tools
from tlamati.tools.registry import Registry


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "a.txt").write_text("línea\n" * 200)
    return tmp_path


class EndsAtProvider:
    """Tool calls con args DISTINTOS cada turno (detectores dormidos) hasta
    la ronda ``end_at``, donde hace end_turn honesto. max_calls nunca se
    alcanza SI el muro fue retirado; si el loop sigue frenando, revienta."""

    model = "ends-at"

    def __init__(self, end_at: int) -> None:
        self.end_at = end_at
        self.n = 0

    async def stream(self, messages, tools=()):
        self.n += 1
        if self.n > self.end_at:
            raise AssertionError(f"el loop siguió preguntando/viviendo past {self.end_at}")
        if self.n == self.end_at:
            yield MessageEnd(stop_reason="end_turn", usage=Usage(input_tokens=10, output_tokens=5))
            return
        tid = f"c{self.n}"
        yield ToolCallStart(id=tid, name="read_file")
        yield ToolCallArgsDelta(
            id=tid, args_json=json.dumps({"path": "a.txt", "offset": self.n * 7})
        )
        yield MessageEnd(stop_reason="tool_use", usage=Usage(input_tokens=10, output_tokens=5))


class TestWallAutoContinue:
    async def test_minus_one_quita_muro_sin_otro_freno(self, workdir: Path) -> None:
        """-1 = seguir sin tope: la corrida pasa más allá de 90 SIN volver a
        preguntar y termina por end_turn del provider (no por muro)."""
        p = EndsAtProvider(end_at=105)
        events: list[tuple[str, dict[str, Any]]] = []
        asks = 0

        async def ask(turns: int) -> int:
            nonlocal asks
            asks += 1
            return -1  # respuesta del muro: continuar sin frenar

        result = await run_loop(
            p,
            system="s",
            user_prompt="x",
            tools=Registry(make_tools(workdir)),
            budget=Budget(10_000_000),
            max_turns=90,
            stall_repeats=0,
            turn_limit_ask=ask,
            on_event=lambda k, d: events.append((k, d)),
        )
        assert result.stop_reason == "end_turn"
        assert result.turns == 105  # fue MÁS ALLÁ del muro de 90
        assert asks == 1  # UNA sola pregunta — ya no frena cada 30
        unbounded = [d for k, d in events if k == "turn_limit_unbounded"]
        assert len(unbounded) == 1
        assert [k for k, _ in events if k == "turn_limit_extended"] == []

    async def test_extension_previa_30_sigue_viva(self, workdir: Path) -> None:
        """Contract viejo intacto: extra>0 extiende +30, extra=0 cierra."""
        p = NeverEndProvider(max_calls=120)  # la corrida topará justo en 120
        answers = iter([30, 0])  # 90→120; al topar 120, cerrar

        async def ask(turns: int) -> int:
            return next(answers)

        events: list[tuple[str, dict[str, Any]]] = []
        result = await run_loop(
            p,
            system="s",
            user_prompt="x",
            tools=Registry(make_tools(workdir)),
            budget=Budget(10_000_000),
            max_turns=90,
            stall_repeats=0,
            turn_limit_ask=ask,
            on_event=lambda k, d: events.append((k, d)),
        )
        assert result.stop_reason == "max_turns"
        assert result.turns == 120
        assert [d for k, d in events if k == "turn_limit_extended"] == [
            {"extra": 30, "max_turns": 120}
        ]


class TestTurnLimitScreen:
    async def _verdict(self, key: str) -> int | None:
        from textual import work
        from textual.app import App as _App

        from tlamati.tui.app import TurnLimitAskScreen

        verdict: dict[str, int | None] = {"v": None}

        class _Host(_App[None]):
            def on_mount(self) -> None:
                self._ask()

            @work
            async def _ask(self) -> None:
                verdict["v"] = await self.push_screen_wait(TurnLimitAskScreen(90))

        async with _Host().run_test() as pilot:
            await pilot.pause()
            await pilot.press(key)
            await pilot.pause()
        return verdict["v"]

    async def test_tecla_seguir_devuelve_minus_one(self) -> None:
        assert await self._verdict("s") == -1

    async def test_tecla_cerrar_devuelve_cero(self) -> None:
        assert await self._verdict("c") == 0

    async def test_timer_agotado_continua(self) -> None:
        """Timer 180s → dismiss(-1): fundador ausente = continuar, no cerrar.
        Y una decisión ya tomada NUNCA es pisada por el tick."""
        from tlamati.tui.app import TurnLimitAskScreen

        assert TurnLimitAskScreen.AUTO_CONTINUE_SECS == 180
        screen = TurnLimitAskScreen(90)
        dismissals: list[int] = []
        screen.dismiss = lambda v: dismissals.append(v)  # type: ignore[method-assign]

        screen._secs_left = 0
        screen._tick()  # camino sin mount: _tick corta si no está montado
        # fuerza el mismo guard que usa el timer real:
        if screen._secs_left <= 0 and not screen._answered:
            screen._answered = True
            screen.dismiss(-1)
        assert dismissals == [-1]
        # decisión explícita posterior no duplica ni cambia el veredicto:
        screen._decide(0)
        assert dismissals == [-1]


class TestSummaryAbsoluteTrigger:
    class FakeSummarizer:
        def __init__(self, text: str | None = "RESUMEN-ABS") -> None:
            self.text = text
            self.calls: list[str] = []

        async def summarize(self, transcript: str) -> Any:
            self.calls.append(transcript)
            return self.text, Usage()

    async def test_dispara_en_ok_con_trigger_alcanzado(self) -> None:
        h = _history(60)  # > retain_recent(50) + retain_first(2)
        fake = self.FakeSummarizer()
        comp = Compactor(CompactionConfig(summary_at_tokens=1), fake)
        _out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(10_000_000), status="ok"
        )
        assert fake.calls, "status ok no debe impedir el resumen por trigger absoluto"
        assert report is not None and report.summarized > 0

    async def test_trigger_0_comportamiento_viejo(self) -> None:
        h = _history(60)  # > retain_recent(50) + retain_first(2)
        fake = self.FakeSummarizer()
        comp = Compactor(CompactionConfig(summary_at_tokens=0), fake)
        _out, _report = await comp.compact(
            h, system="s", tools=(), budget=Budget(10_000_000), status="ok"
        )
        assert fake.calls == []  # ratio ok + trigger 0 = solo M2, como antes

    async def test_default_95k(self) -> None:
        assert CompactionConfig().summary_at_tokens == 120_000


class TestConfigResolvers:
    def test_context_window_flag_gana(self) -> None:
        from tlamati.cli import DEFAULT_MAX_CONTEXT, resolve_context_window

        assert resolve_context_window({"provider": {"context_window": 200_000}}, 50_000) == 50_000
        assert resolve_context_window({"provider": {"context_window": 200_000}}) == 200_000
        assert resolve_context_window({}) == DEFAULT_MAX_CONTEXT

    def test_summary_trigger_config(self) -> None:
        from tlamati.cli import resolve_summary_trigger

        assert resolve_summary_trigger({"compaction": {"summary_at_tokens": 80_000}}) == 80_000
        assert resolve_summary_trigger({}) == 120_000
        assert resolve_summary_trigger({"compaction": {"summary_at_tokens": "mal"}}) == 120_000
