"""Tests for context/compaction.py (A6) — M2 microcompaction, cheap-model
summary with fallback chain, and the golden rule: the cacheable prefix
(system + head anchor) survives compaction byte-stable. Zero network."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from tlamati.context.budget import Budget
from tlamati.context.compaction import (
    CLEARED_PLACEHOLDER,
    TRUNCATED_MARKER,
    CompactionConfig,
    Compactor,
    ModelSummarizer,
    _tail_with_clean_boundary,
    microcompact,
    render_for_summary,
)
from tlamati.core.loop import run_loop
from tlamati.core.messages import (
    Event,
    Message,
    MessageEnd,
    TextDelta,
    ToolCall,
    ToolCallArgsDelta,
    ToolCallStart,
    ToolResult,
    Usage,
)
from tlamati.providers.base import ProviderError, ToolSpec
from tlamati.tools.builtin import make_tools
from tlamati.tools.registry import Registry

BIG = "x" * 600  # ~150+ tokens por tool result


def _assistant_call(cid: str, name: str, args: dict[str, Any]) -> Message:
    return Message(
        role="assistant",
        content="",
        tool_calls=(ToolCall(id=cid, name=name, arguments=args, raw_arguments=json.dumps(args)),),
    )


def _tool_msg(cid: str, content: str, *, is_error: bool = False) -> Message:
    return Message(
        role="tool", tool_result=ToolResult(tool_call_id=cid, content=content, is_error=is_error)
    )


def _history(n_reads: int, tool: str = "read_file") -> list[Message]:
    """user prompt + n (assistant call + tool result) pares."""
    h = [Message(role="user", content="arregla el bug")]
    for i in range(n_reads):
        h.append(_assistant_call(f"c{i}", tool, {"path": "a.py"}))
        h.append(_tool_msg(f"c{i}", f"{i}|{BIG}"))
    return h


CFG = CompactionConfig(
    retain_first=2, retain_recent=2, min_summary_target=2, min_chars_to_clear=100
)


class FakeSummarizer:
    """Summarizer protocol double: canned text or total failure."""

    def __init__(self, summary: str | None = "RESUMEN-X") -> None:
        self.summary = summary
        self.calls: list[str] = []

    async def summarize(self, transcript: str) -> tuple[str | None, Usage]:
        self.calls.append(transcript)
        return self.summary, Usage(input_tokens=100, output_tokens=10)


class _SummaryProvider:
    """Provider double for ModelSummarizer: canned summary text."""

    model = "cheap-fake"

    def __init__(self, text: str = "RESUMEN-BARATO") -> None:
        self.text = text
        self.calls = 0

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Event]:
        self.calls += 1
        yield TextDelta(text=self.text)
        yield MessageEnd(stop_reason="end_turn", usage=Usage(input_tokens=50, output_tokens=7))


class _DeadProvider:
    model = "dead"

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Event]:
        raise ProviderError("boom", kind="http", retryable=True, status=500)
        yield  # pragma: no cover


class _FlakyProvider:
    """F2 double: falla con error TRANSITORIO los primeros N intentos y luego
    devuelve un resumen válido. ``calls`` cuenta los intentos consumidos."""

    model = "flaky"

    def __init__(self, fails_first: int = 1, text: str = "RESUMEN-FLAKY") -> None:
        self.fails_left = fails_first
        self.text = text
        self.calls = 0

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Event]:
        self.calls += 1
        if self.fails_left > 0:
            self.fails_left -= 1
            raise ProviderError("429 rate limit", kind="http", retryable=True, status=429)
        yield TextDelta(text=self.text)
        yield MessageEnd(stop_reason="end_turn", usage=Usage(input_tokens=5, output_tokens=2))


class _FatalProvider:
    """F2 double: error FATAL (retryable=False) — no debe reintentarse."""

    model = "fatal"

    def __init__(self) -> None:
        self.calls = 0

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Event]:
        self.calls += 1
        raise ProviderError("invalid key", kind="config", retryable=False, status=401)
        yield  # pragma: no cover


# ---------------------------------------------------------------------------
# M2 microcompaction
# ---------------------------------------------------------------------------


class TestMicrocompact:
    def test_clears_old_keeps_recent(self) -> None:
        h = _history(6)  # 13 mensajes: cutoff = max(2, 13-2) = 11
        out, cleared = microcompact(h, CFG)
        assert cleared == 5  # tool results viejos (índices < 11) limpiados
        # los 2 últimos mensajes (tail) intactos
        assert out[-1] is h[-1] and out[-2] is h[-2]
        for m in out[:11]:
            if m.role == "tool":
                assert m.tool_result is not None
                assert m.tool_result.content == CLEARED_PLACEHOLDER
                assert m.tool_result.microcompacted is True

    def test_skips_errors_small_and_non_whitelist(self) -> None:
        h = [
            Message(role="user", content="p"),
            _assistant_call("c1", "read_file", {}),
            _tool_msg("c1", "ERROR: boom", is_error=True),  # error → nunca
            _assistant_call("c2", "read_file", {}),
            _tool_msg("c2", "corto"),  # < min_chars_to_clear → nunca
            _assistant_call("c3", "herramienta_secreta", {}),
            _tool_msg("c3", f"9|{BIG}"),  # fuera del whitelist → nunca
        ]
        out, cleared = microcompact(
            h, CompactionConfig(retain_first=0, retain_recent=0, min_chars_to_clear=100)
        )
        assert cleared == 0
        assert out == h

    def test_idempotent_and_anti_collision(self) -> None:
        h = _history(6)
        once, cleared1 = microcompact(h, CFG)
        twice, cleared2 = microcompact(once, CFG)
        assert cleared1 == 5 and cleared2 == 0  # segunda pasada: nada que hacer
        assert twice == once
        # anti-colisión: texto de usuario que EMPIEZA como el placeholder no es marcador
        tricky = Message(role="user", content=CLEARED_PLACEHOLDER[:-1] + " y además algo más")
        out3, cleared3 = microcompact([tricky], CompactionConfig(retain_first=0, retain_recent=0))
        assert cleared3 == 0 and out3[0] is tricky


# ---------------------------------------------------------------------------
# ModelSummarizer (fallback chain)
# ---------------------------------------------------------------------------


class TestModelSummarizer:
    async def test_fallback_chain_skips_dead_model(self) -> None:
        good = _SummaryProvider("RESUMEN-DEL-BUENO")
        # retry_delay=0: _DeadProvider ahora reintenta (su error es retryable);
        # el comportamiento bajo test es el salto de eslabón, no la espera.
        s = ModelSummarizer([_DeadProvider(), good], retry_delay=0.0)
        summary, usage = await s.summarize("transcript")
        assert summary == "RESUMEN-DEL-BUENO"
        assert usage.output_tokens == 7
        assert good.calls == 1

    async def test_all_fail_returns_none(self) -> None:
        s = ModelSummarizer([_DeadProvider(), _DeadProvider()], retry_delay=0.0)
        summary, _ = await s.summarize("transcript")
        assert summary is None


class TestModelSummarizerTransientRetry:
    """F2 (dogfood 10-dic): un error TRANSITORIO (429/5xx) no puede costar el
    hilo — reintenta el mismo eslabón antes de avanzar, y si sigue muerto cae
    al siguiente modelo de la cadena (el default de fábrica trae dos)."""

    async def test_transient_recovers_on_same_link(self) -> None:
        flaky = _FlakyProvider(fails_first=1, text="RESUMEN-TRAS-RETRY")
        s = ModelSummarizer([flaky], transient_retries=1, retry_delay=0.0)
        summary, _ = await s.summarize("transcript")
        assert summary == "RESUMEN-TRAS-RETRY"
        assert flaky.calls == 2  # falló el intento 1, recuperó el 2

    async def test_transient_exhausted_falls_to_next_link(self) -> None:
        # 2 fallos transitorios con 1 reintento = eslabón agotado → cadena avanza
        flaky = _FlakyProvider(fails_first=2, text="NO-DEBERIA")
        good = _SummaryProvider("RESUMEN-DEL-SEGUNDO")
        s = ModelSummarizer([flaky, good], transient_retries=1, retry_delay=0.0)
        summary, _ = await s.summarize("transcript")
        assert summary == "RESUMEN-DEL-SEGUNDO"
        assert flaky.calls == 2 and good.calls == 1

    async def test_fatal_error_skips_link_without_retry(self) -> None:
        fatal = _FatalProvider()  # retryable=False
        good = _SummaryProvider("RESUMEN-B")
        s = ModelSummarizer([fatal, good], transient_retries=2, retry_delay=0.0)
        summary, _ = await s.summarize("transcript")
        assert summary == "RESUMEN-B"
        assert fatal.calls == 1  # fatal NO reintenta: directo al siguiente


# ---------------------------------------------------------------------------
# Compactor (pass completo: M2 + resumen / ventana nueva)
# ---------------------------------------------------------------------------


class TestCompactor:
    async def test_summary_replaces_middle_only(self) -> None:
        h = _history(6)
        head = [m.as_dict() for m in h[: CFG.retain_first]]
        tail = [m.as_dict() for m in h[-CFG.retain_recent :]]
        budget = Budget(100_000)
        comp = Compactor(CFG, FakeSummarizer("RESUMEN-X"))
        out, report = await comp.compact(h, system="s", tools=(), budget=budget, status="exceeded")
        assert report is not None
        assert report.summarized == len(h) - CFG.retain_first - CFG.retain_recent
        assert report.tokens_after < report.tokens_before
        # head anchor y tail sobreviven BYTE-STABLE (regla de oro)
        assert [m.as_dict() for m in out[: CFG.retain_first]] == head
        assert [m.as_dict() for m in out[-CFG.retain_recent :]] == tail
        assert any(m.role == "user" and m.content.startswith("[CONTEXTO COMPACTADO") for m in out)
        assert "RESUMEN-X" in next(
            m.content for m in out if m.content.startswith("[CONTEXTO COMPACTADO")
        )

    async def test_window_drop_when_summary_fails(self, tmp_path: Path) -> None:
        h = _history(6)
        comp = Compactor(CFG, FakeSummarizer(None), dump_dir=tmp_path)  # cadena agotada
        out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        assert report is not None and report.summary_failed is True
        marker = next(
            m.content for m in out if m.content.startswith("[COMPACTACIÓN DE EMERGENCIA]")
        )
        # degradación HONESTA, nunca silenciosa — y ahora con copia en disco
        assert "descartaron" in marker
        assert report.dump_path is not None
        assert report.dump_path in marker  # el agente sabe DÓNDE leer
        dump = Path(report.dump_path)
        assert dump.exists()
        body = dump.read_text(encoding="utf-8")
        assert "TLAMATI COMPACT DUMP" in body
        assert BIG in body  # el contenido descartado sobrevive íntegro

    async def test_handoff_saved_when_summary_succeeds(self, tmp_path: Path) -> None:
        """Parte 2 (handoff 11-dic): con resumen exitoso YA NO hay dump de
        emergencia, pero el handoff estructurado se guarda SIEMPRE en
        <base>/.tlamati/HANDOFF_<ts>.md y el marker apunta al archivo."""
        comp = Compactor(CFG, FakeSummarizer("RESUMEN-OK"), dump_dir=tmp_path)
        out, report = await comp.compact(
            _history(6), system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        assert report is not None and report.summary_failed is False
        assert report.dump_path is None  # nada descartado: sin emergency dump
        assert report.handoff_path is not None
        hf = Path(report.handoff_path)
        assert hf.exists()
        assert ".tlamati" in str(hf)
        body = hf.read_text(encoding="utf-8")
        assert "RESUMEN-OK" in body
        marker = next(m.content for m in out if m.content.startswith("[CONTEXTO COMPACTADO"))
        assert report.handoff_path in marker  # el agente sabe DÓNDE releerlo

    async def test_handoff_save_failsoft_on_unwritable_dir(self, tmp_path: Path) -> None:
        """Si el guardado del handoff falla, la compactación NO truena: el
        marker inline sigue llevando el texto completo (fail-soft)."""
        blocker = tmp_path / "soy_un_archivo"
        blocker.write_text("x", encoding="utf-8")
        comp = Compactor(CFG, FakeSummarizer("RESUMEN-OK"), handoff_dir=blocker)
        out, report = await comp.compact(
            _history(6), system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        assert report is not None and report.summary_failed is False
        assert report.handoff_path is None  # disco imposible: sin copia
        marker = next(m.content for m in out if m.content.startswith("[CONTEXTO COMPACTADO"))
        assert "RESUMEN-OK" in marker  # el texto sobrevive inline

    async def test_dump_failsoft_on_unwritable_dir(self, tmp_path: Path) -> None:
        """Si el dump mismo falla (dir imposible), la compactación NO truena:
        cae al marker honesto viejo (ventana nueva sin copia)."""
        blocker = tmp_path / "soy_un_archivo"
        blocker.write_text("x", encoding="utf-8")
        comp = Compactor(CFG, FakeSummarizer(None), dump_dir=blocker)  # mkdir→OSError
        out, report = await comp.compact(
            _history(6), system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        assert report is not None and report.summary_failed is True
        assert report.dump_path is None
        marker = next(
            m.content for m in out if m.content.startswith("[COMPACTACIÓN DE EMERGENCIA]")
        )
        assert "NO está disponible" in marker

    async def test_warn_only_microcompacts_no_model_call(self) -> None:
        h = _history(6)
        fake = FakeSummarizer()
        comp = Compactor(CFG, fake)
        _out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(100_000), status="warn"
        )
        assert fake.calls == []  # en warn no se gasta modelo
        assert report is not None and report.summarized == 0 and report.microcompacted == 5

    async def test_noop_returns_none_report(self) -> None:
        h = [Message(role="user", content="hola")]
        comp = Compactor(CFG, FakeSummarizer())
        out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(100_000), status="warn"
        )
        assert report is None and out == h


# ---------------------------------------------------------------------------
# RESET DE VENTANA (handoff 12-dic, FASES 1-3)
# ---------------------------------------------------------------------------


class TestWindowReset:
    """FASE 1: tras un resumen EXITOSO la ventana = ancla + marker + últimos
    reset_recent mensajes (frontera limpia). Evidencia: sesión muerta
    20261212-105039 (102000→102000, budget_exceeded) — la cola intocable de
    retain_recent=50 llenaba la ventana porque el medio ya estaba destilado."""

    async def test_reset_window_is_anchor_marker_tail(self) -> None:
        h = _history(20)  # 41 mensajes
        cfg = CompactionConfig(
            retain_first=2,
            retain_recent=10,
            reset_recent=4,
            min_summary_target=2,
            summary_at_tokens=1,  # dispara por TOKENS (trigger absoluto), como s23
        )
        comp = Compactor(cfg, FakeSummarizer("RESUMEN-R"))
        out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(10_000_000), status="ok"
        )
        assert report is not None and report.summarized > 0
        # ventana final = ancla(2) + marker(1) + cola (≤ reset_recent + grupo)
        assert out[2].content.startswith("[CONTEXTO COMPACTADO")
        cola = out[3:]
        assert 0 < len(cola) <= cfg.reset_recent + 1
        assert len(out) == 2 + 1 + len(cola)
        # ancla byte-stable (regla de oro)
        assert [m.as_dict() for m in out[:2]] == [m.as_dict() for m in h[:2]]
        # sin tool results huérfanos: cada resultado tiene su assistant padre
        ids = {tc.id for m in out for tc in m.tool_calls}
        for m in cola:
            if m.role == "tool" and m.tool_result is not None:
                assert m.tool_result.tool_call_id in ids
        # el total baja de golpe (102000→~nada en la sesión real)
        assert report.tokens_after < report.tokens_before
        # tail_start sigue siendo índice válido sobre la history DE ENTRADA (T2)
        assert report.tail_start == len(h) - len(cola)
        assert report.summarized == report.tail_start - cfg.retain_first


class TestTailCleanBoundary:
    """FASE 1 helper: el corte nunca deja un tool result sin su assistant
    padre (los providers rechazan resultados huérfanos)."""

    def test_cut_on_tool_result_backs_up_to_parent(self) -> None:
        h = [
            Message(role="user", content="p"),
            _assistant_call("c1", "read_file", {}),
            _tool_msg("c1", "r1"),
            _assistant_call("c2", "read_file", {}),
            _tool_msg("c2", "r2"),
        ]
        start, cola = _tail_with_clean_boundary(h, 1)  # corte en tool c2
        assert start == 3  # retrocede hasta el assistant padre
        assert cola == h[3:]
        assert cola[0].role == "assistant" and cola[0].tool_calls

    def test_cut_backs_through_whole_multi_call_group(self) -> None:
        a = Message(
            role="assistant",
            content="",
            tool_calls=(
                ToolCall(id="c1", name="read_file", arguments={}, raw_arguments="{}"),
                ToolCall(id="c2", name="read_file", arguments={}, raw_arguments="{}"),
            ),
        )
        h = [
            Message(role="user", content="p"),
            a,
            _tool_msg("c1", "r1"),
            _tool_msg("c2", "r2"),
            Message(role="user", content="q"),
        ]
        start, cola = _tail_with_clean_boundary(h, 2)  # corte en tool c2
        assert start == 1  # atraviesa c2 y c1 hasta el assistant del grupo
        assert cola == h[1:]

    def test_edges(self) -> None:
        h = [Message(role="user", content="p")]
        assert _tail_with_clean_boundary(h, 0) == (1, [])
        assert _tail_with_clean_boundary([], 3) == (0, [])
        start, cola = _tail_with_clean_boundary(h, 5)  # n > len → todo
        assert start == 0 and cola == h


class TestMcpEviction:
    """FASE 2: los resultados MCP son re-fetchables por definición — cualquier
    mcp_* entra al predicado de microcompactación sin whitelist. Los built-ins
    siguen gobernados por ella."""

    def test_mcp_evicted_non_whitelist_builtin_kept(self) -> None:
        h = [
            Message(role="user", content="p"),
            _assistant_call("c1", "mcp_unreal_call_tool", {}),
            _tool_msg("c1", f"1|{BIG}"),  # MCP → evictable
            _assistant_call("c2", "mcp_foo_call_tool", {}),
            _tool_msg("c2", f"2|{BIG}"),  # cualquier otro servidor MCP
            _assistant_call("c3", "herramienta_secreta", {}),
            _tool_msg("c3", f"3|{BIG}"),  # built-in fuera de whitelist → nunca
            _assistant_call("c4", "read_file", {}),
            _tool_msg("c4", f"4|{BIG}"),  # built-in whitelisted → sí
        ]
        out, cleared = microcompact(
            h, CompactionConfig(retain_first=0, retain_recent=0, min_chars_to_clear=100)
        )
        assert cleared == 3
        assert out[2].tool_result is not None
        assert out[2].tool_result.content == CLEARED_PLACEHOLDER
        assert out[4].tool_result is not None
        assert out[4].tool_result.content == CLEARED_PLACEHOLDER
        assert out[8].tool_result is not None
        assert out[8].tool_result.content == CLEARED_PLACEHOLDER
        assert out[6].tool_result is not None
        assert out[6].tool_result.content == f"3|{BIG}"  # intacto


class TestSafetyNet:
    """FASE 3: si tras el reset el presupuesto SIGUE excedido (un resultado
    monstruoso dentro de la cola), se trunca con marker literal. El loop nunca
    debe morir de budget_exceeded por un resultado gigante."""

    async def test_giant_result_in_tail_truncated(self) -> None:
        giant_content = "x" * 100_000
        h = _history(6)  # 13 mensajes
        h[-1] = _tool_msg("c5", giant_content)  # gigante DENTRO de la cola
        cfg = CompactionConfig(
            retain_first=2, retain_recent=4, reset_recent=4, min_summary_target=2
        )
        comp = Compactor(cfg, FakeSummarizer("RESUMEN-SN"))
        budget = Budget(3_000)  # el gigante la excede incluso tras el reset
        out, report = await comp.compact(h, system="s", tools=(), budget=budget, status="exceeded")
        assert report is not None and report.truncated == 1
        giant = next(
            m
            for m in out
            if m.role == "tool" and m.tool_result is not None and m.tool_result.tool_call_id == "c5"
        )
        assert giant.tool_result is not None
        assert giant.tool_result.content.endswith(TRUNCATED_MARKER)
        assert len(giant.tool_result.content) <= cfg.truncate_result_chars + 1 + len(
            TRUNCATED_MARKER
        )
        # tras la red el presupuesto ya NO está excedido
        assert budget.breakdown("s", (), out).status != "exceeded"
        assert report.tokens_after < report.tokens_before


class TestResetRegression:
    """El camino viejo sigue intacto cuando el reset no encoge nada."""

    async def test_reset_disabled_keeps_old_path(self) -> None:
        h = _history(10)  # 21 mensajes
        cfg = CompactionConfig(
            retain_first=2, retain_recent=3, reset_recent=0, min_summary_target=2
        )
        comp = Compactor(cfg, FakeSummarizer("RESUMEN-OLD"))
        out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(10_000_000), status="exceeded"
        )
        assert report is not None
        assert [m.as_dict() for m in out[-3:]] == [m.as_dict() for m in h[-3:]]
        assert report.summarized == len(h) - 2 - 3
        assert report.tail_start == len(h) - 3
        assert report.truncated == 0

    async def test_reset_larger_than_retain_is_noop(self) -> None:
        h = _history(10)
        cfg = CompactionConfig(
            retain_first=2, retain_recent=3, reset_recent=100, min_summary_target=2
        )
        comp = Compactor(cfg, FakeSummarizer("RESUMEN-OLD"))
        out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(10_000_000), status="exceeded"
        )
        assert report is not None
        assert report.tail_start == len(h) - 3  # gana la cola vieja (max)
        assert [m.as_dict() for m in out[-3:]] == [m.as_dict() for m in h[-3:]]


def test_render_for_summary_includes_names_and_paths() -> None:
    h = _history(2)
    text = render_for_summary(h)
    assert "read_file" in text and "a.py" in text and "[tool_result" in text


# ---------------------------------------------------------------------------
# Integración con el loop: sesión larga sintética (entregable A-1d del HANDOFF)
# ---------------------------------------------------------------------------


class LoopFakeProvider:
    """Muchos turnos de lectura → fuerza el budget a warn/exceeded varias veces."""

    model = "loop-fake"

    def __init__(self, tool_turns: int) -> None:
        self.turns_left = tool_turns
        self.calls: list[list[Message]] = []

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Event]:
        self.calls.append(list(messages))
        if self.turns_left > 0:
            self.turns_left -= 1
            tid = f"c{len(self.calls)}"
            yield ToolCallStart(id=tid, name="read_file")
            # _tick variable: campo inerte que cambia la firma del turno (el
            # detector de estancamiento E3d ve progreso) SIN alterar la salida
            # de read_file (la intención del test es llenar contexto idéntico).
            yield ToolCallArgsDelta(
                id=tid, args_json=json.dumps({"path": "big.txt", "_tick": len(self.calls)})
            )
            yield MessageEnd(stop_reason="tool_use", usage=Usage(input_tokens=10, output_tokens=5))
        else:
            yield TextDelta(text="TERMINADO")
            yield MessageEnd(stop_reason="end_turn", usage=Usage(input_tokens=10, output_tokens=5))


@pytest.fixture
def big_workdir(tmp_path: Path) -> Path:
    # ~300 tokens por lectura: suficiente para inflar el history en 8 turnos,
    # pero la cola retenida cabe en el budget tras compactar.
    (tmp_path / "big.txt").write_text("\n".join(f"line {i}: {BIG[:100]}" for i in range(10)))
    return tmp_path


class TestLoopCompaction:
    async def test_long_session_compacts_without_breaking_cache(self, big_workdir: Path) -> None:
        p = LoopFakeProvider(tool_turns=8)
        events: list[tuple[str, dict[str, Any]]] = []
        result = await run_loop(
            p,
            system="s",
            user_prompt="lee big.txt varias veces y termina",
            tools=Registry(make_tools(big_workdir)),
            # recalibrado B2/sesión-25: specs de 6 tools = ~598 tok de prefijo
            # (pitfall documentado: prefijo crece → budget se recalibra; la
            # INTENCIÓN del test sigue: M2 no basta → exceeded → resumen).
            # 20-nov: description de terminal declara sh/POSIX + red (+~90 tok).
            # v2 (26-nov): web_fetch añade ~130 tok al prefijo → budget ajustado.
            # P3 (7-dic): analyze_lighting+read_text añaden ~440 tok → +450.
            # P5 (7-dic): diff_lighting añade ~220 tok → +230.
            budget=Budget(2180),
            max_turns=20,
            on_event=lambda k, d: events.append((k, d)),
            compactor=Compactor(
                CompactionConfig(retain_first=2, retain_recent=4, min_chars_to_clear=200),
                FakeSummarizer("RESUMEN: se leyó big.txt varias veces."),
            ),
        )
        assert result.stop_reason == "end_turn"
        compactions = [d for k, d in events if k == "compaction"]
        assert compactions, "el loop nunca disparó compaction en una sesión larga"
        assert any(c["summarized"] > 0 for c in compactions)
        assert any(c["microcompacted"] > 0 for c in compactions)
        assert all(c["tokens_after"] < c["tokens_before"] for c in compactions)

        # REGLA DE ORO: en TODA llamada al proveedor, el prefijo cacheable
        # (system + head anchor) es byte-estable en lo que viaja por la red.
        # Nota: el loop crea un Message(role="system") NUEVO por llamada — su
        # id interno difiere, pero los adapters serializan role+content, así
        # que comparamos sin id (lo que ve el gateway de caché).
        def wire(m: Message) -> dict[str, Any]:
            d = m.as_dict()
            d.pop("id")
            return d

        first_full = next(c for c in p.calls if len(c) >= 3)
        for call in p.calls:
            assert wire(call[0]) == wire(first_full[0])  # system
            assert wire(call[1]) == wire(first_full[1])  # user prompt
            if len(call) >= 3:
                assert wire(call[2]) == wire(first_full[2])  # primera respuesta assistant

        # el resumen entró como marcador visible en alguna llamada posterior
        assert any(m.content.startswith("[CONTEXTO COMPACTADO") for call in p.calls for m in call)
        # los tool results viejos quedaron con placeholder + flag de auditoría
        assert any(
            m.role == "tool"
            and m.tool_result is not None
            and m.tool_result.microcompacted
            and m.tool_result.content == CLEARED_PLACEHOLDER
            for call in p.calls
            for m in call
        )

    async def test_no_compactor_keeps_old_behavior(self, big_workdir: Path) -> None:
        """Sin compactor, budget_exceeded sigue parando el loop (no regresión)."""
        p = LoopFakeProvider(tool_turns=8)
        result = await run_loop(
            p,
            system="s",
            user_prompt="lee big.txt",
            tools=Registry(make_tools(big_workdir)),
            budget=Budget(1_600),
            max_turns=20,
        )
        assert result.stop_reason == "budget_exceeded"


# ---------------------------------------------------------------------------
# KILL-SWITCH (13-dic): compaction.enabled = False → no-op total
# ---------------------------------------------------------------------------


class TestKillSwitch:
    """Decisión fundador: la compactación está rota (pierde el hilo y arranca
    una tarea distinta). enabled=False corta TODO el mecanismo de raíz — ni
    M2, ni resumen, ni reset; la historia pasa intacta y el loop muere en
    budget_exceeded si el contexto se llena."""

    async def test_disabled_is_total_noop(self) -> None:
        h = _history(6)
        fake = FakeSummarizer("RESUMEN-X")
        comp = Compactor(CFG, fake)
        comp.config = CompactionConfig(
            retain_first=2,
            retain_recent=2,
            min_summary_target=2,
            min_chars_to_clear=100,
            enabled=False,
        )
        out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        assert report is None
        assert out == h  # historia byte-intacta
        assert fake.calls == []  # ni un intento de resumen
        assert all(
            m.tool_result is None or CLEARED_PLACEHOLDER not in m.tool_result.content for m in out
        ), "ni M2 corre con el kill-switch activo"

    async def test_resolver_default_is_off(self) -> None:
        """Default de producción = DESACTIVADA; reactivar exige config explícita."""
        from tlamati.cli import resolve_compaction_enabled

        assert resolve_compaction_enabled({}) is False
        assert resolve_compaction_enabled({"compaction": {"enabled": True}}) is True
        assert resolve_compaction_enabled({"compaction": {"enabled": False}}) is False
        assert resolve_compaction_enabled({"compaction": {}}) is False


class TestAnchorMode:
    """MODO ANCLA (fundador 14-dic): el marcador de compactación es el handoff
    LITERAL que el agente escribió sobre la sesión viva (ESTADO-VIVO-*.md).
    Sin modelo: cero paráfrasis y cero números inventados (el resumidor barato
    dijo '23 muebles' donde había 12)."""

    async def test_marker_es_texto_literal_del_ancla(self, tmp_path: Path) -> None:
        anchor = tmp_path / "ESTADO-VIVO.md"
        anchor.write_text("# ANCLA\nDATO DURO: 12 muebles, 28 bbox.\n", encoding="utf-8")
        h = _history(6)
        fake = FakeSummarizer("RESUMEN-QUE-NO-DEBE-USARSE")
        comp = Compactor(CFG, fake)
        comp.config = CompactionConfig(
            retain_first=2,
            retain_recent=2,
            min_summary_target=2,
            min_chars_to_clear=100,
            enabled=True,
            anchor_file=str(anchor),
        )
        out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        assert report is not None
        assert report.summary_failed is False
        assert fake.calls == [], "con ancla NO se llama al modelo de resumen"
        markers = [m for m in out if "ANCLA LITERAL" in m.content]
        assert len(markers) == 1
        assert anchor.read_text(encoding="utf-8").strip() in markers[0].content
        assert "RESUMEN-QUE-NO-DEBE-USARSE" not in markers[0].content

    async def test_ancla_ausente_degrada_a_descarte_honesto(self, tmp_path: Path) -> None:
        """Ancla configurada pero archivo inexistente → descarte con dump,
        NUNCA al resumidor (que inventa números)."""
        h = _history(6)
        fake = FakeSummarizer("RESUMEN-INVENTADO")
        comp = Compactor(CFG, fake, dump_dir=tmp_path)
        comp.config = CompactionConfig(
            retain_first=2,
            retain_recent=2,
            min_summary_target=2,
            min_chars_to_clear=100,
            enabled=True,
            anchor_file=str(tmp_path / "no-existe.md"),
        )
        out, report = await comp.compact(
            h, system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        assert report is not None and report.summary_failed is True
        assert fake.calls == []
        assert any("COMPACTACIÓN DE EMERGENCIA" in m.content for m in out)

    def test_ancla_por_proyecto_convencion(self, tmp_path: Path, monkeypatch) -> None:
        """Sin ruta configurada, el ancla es <cwd>/.tlamati/ANCLA.md."""
        from tlamati.context.compaction import _read_anchor

        monkeypatch.chdir(tmp_path)
        assert _read_anchor("") is None
        (tmp_path / ".tlamati").mkdir()
        (tmp_path / ".tlamati" / "ANCLA.md").write_text("HECHOS: 12\n", encoding="utf-8")
        assert _read_anchor("") == "HECHOS: 12"

    def test_resolver_anchor_file(self) -> None:
        from tlamati.cli import resolve_anchor_file

        assert resolve_anchor_file({}) == ""
        assert resolve_anchor_file({"compaction": {"anchor_file": " /x/y.md "}}) == "/x/y.md"


class TestLoadConfigMerge:
    """BUG MEDIDO 14-dic ("el fix funciona 1-2 sesiones y se desactiva solo"):
    load_config devolvía SOLO el primer archivo existente, así que un
    tlamati.yaml de proyecto (provider+mcp, sin sección compaction) ECLIPSABA
    el config del home y compaction.enabled volvía al default False solo."""

    def test_cwd_hereda_secciones_del_home(self, tmp_path: Path, monkeypatch) -> None:
        from tlamati import cli

        home_cfg = tmp_path / "home.yaml"
        home_cfg.write_text(
            "compaction:\n  enabled: true\n  anchor_file: /ancla.md\nprovider:\n  model: home/m\n",
            encoding="utf-8",
        )
        cwd_cfg = tmp_path / "tlamati.yaml"
        cwd_cfg.write_text("provider:\n  model: cwd/m\n", encoding="utf-8")
        monkeypatch.setattr(cli, "CONFIG_PATHS", (cwd_cfg, home_cfg))
        cfg = cli.load_config()
        assert cfg["provider"]["model"] == "cwd/m", "el cwd GANA en lo que declara"
        assert cfg["compaction"]["enabled"] is True, "sección ausente en el cwd → se hereda"
        assert cfg["compaction"]["anchor_file"] == "/ancla.md"

    def test_merge_es_recursivo_no_reemplaza_bloques(self, tmp_path: Path, monkeypatch) -> None:
        from tlamati import cli

        home_cfg = tmp_path / "home.yaml"
        home_cfg.write_text(
            "provider:\n  model: home/m\n  max_output_tokens: 32768\n", encoding="utf-8"
        )
        cwd_cfg = tmp_path / "tlamati.yaml"
        cwd_cfg.write_text("provider:\n  model: cwd/m\n", encoding="utf-8")
        monkeypatch.setattr(cli, "CONFIG_PATHS", (cwd_cfg, home_cfg))
        cfg = cli.load_config()
        assert cfg["provider"] == {"model": "cwd/m", "max_output_tokens": 32768}
