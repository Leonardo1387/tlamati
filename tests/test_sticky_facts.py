"""Tests for F1 — STICKY FACTS: hechos resueltos que sobreviven TODA
compactación (dogfood 10-dic, sesión 4e75c802).

Caso medido que motivó el fix: el fix del 'mar turquesa' sobrevivía al
resumen de compactación #1 y se evaporaba en 13 de 14 resúmenes; el agente
reabría la deuda tras cada frontera. F1 crea STICKY.md (archivo de hechos
cerrados con caps propios) y el Compactor re-inyecta el bloque LITERAL en
cada marker de compactación — el summarizer nunca lo ve ni lo parafrasea.
Zero network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tlamati.context.budget import Budget
from tlamati.context.compaction import CompactionConfig, Compactor
from tlamati.core.messages import Message, ToolCall, ToolResult, Usage
from tlamati.memory.store import (
    MAX_STICKY_CHARS,
    MAX_STICKY_ENTRIES,
    MemoryError,
    MemoryStore,
    seed_if_empty,
)

BIG = "x" * 600


def _assistant_call(cid: str, name: str, args: dict[str, Any]) -> Message:
    return Message(
        role="assistant",
        content="",
        tool_calls=(ToolCall(id=cid, name=name, arguments=args, raw_arguments=json.dumps(args)),),
    )


def _tool_msg(cid: str, content: str) -> Message:
    return Message(role="tool", tool_result=ToolResult(tool_call_id=cid, content=content))


def _history(n_reads: int) -> list[Message]:
    h = [Message(role="user", content="arregla el bug")]
    for i in range(n_reads):
        h.append(_assistant_call(f"c{i}", "read_file", {"path": "a.py"}))
        h.append(_tool_msg(f"c{i}", f"{i}|{BIG}"))
    return h


CFG = CompactionConfig(
    retain_first=2, retain_recent=2, min_summary_target=2, min_chars_to_clear=100
)


class FakeSummarizer:
    def __init__(self, summary: str | None = "RESUMEN-X") -> None:
        self.summary = summary

    async def summarize(self, transcript: str) -> tuple[str | None, Usage]:
        return self.summary, Usage(input_tokens=10, output_tokens=2)


@pytest.fixture
def mem(tmp_path: Path) -> MemoryStore:
    store = MemoryStore(tmp_path)
    seed_if_empty(store)
    return store


# ---------------------------------------------------------------------------
# Store: STICKY.md como tercer scope
# ---------------------------------------------------------------------------


class TestStickyStore:
    def test_seed_creates_sticky_md(self, mem: MemoryStore) -> None:
        assert (mem.dir / "STICKY.md").is_file()
        assert mem.load("sticky").entries == ()

    def test_add_and_sticky_block_literal(self, mem: MemoryStore) -> None:
        mem.apply_batch(
            "sticky",
            [{"action": "add", "content": "mar turquesa RESUELTO (tapete_primary, juez captura)"}],
        )
        block = mem.sticky_block()
        # el hecho viaja LITERAL, con el marker que prohíbe re-abrir
        assert "mar turquesa RESUELTO (tapete_primary, juez captura)" in block
        assert "STICKY" in block and "NO re-abrir" in block

    def test_sticky_block_empty_when_no_entries(self, mem: MemoryStore) -> None:
        assert mem.sticky_block() == ""

    def test_sticky_caps_are_its_own(self, mem: MemoryStore) -> None:
        mf = mem.load("sticky")
        assert mf.max_entries == MAX_STICKY_ENTRIES
        assert mf.max_chars == MAX_STICKY_CHARS
        stats = mem.load("memory").stats
        assert stats.max_entries > MAX_STICKY_ENTRIES  # MEMORY sigue con sus caps grandes

    def test_sticky_overflow_rejected_honestly(self, mem: MemoryStore) -> None:
        with pytest.raises(MemoryError, match="máx"):
            mem.apply_batch(
                "sticky",
                [
                    {"action": "add", "content": f"hecho cerrado numero {i} con evidencia"}
                    for i in range(MAX_STICKY_ENTRIES + 1)
                ],
            )

    def test_sticky_isolated_from_memory_scope(self, mem: MemoryStore) -> None:
        mem.apply_batch("sticky", [{"action": "add", "content": "HECHO-CERRADO-X"}])
        assert "HECHO-CERRADO-X" not in mem.render_for_prompt()  # no infla el prefijo cacheable


# ---------------------------------------------------------------------------
# Compactor: el bloque sticky sobrevive CADA compactación
# ---------------------------------------------------------------------------


STICKY = "\n\n# HECHOS RESUELTOS (STICKY — NO re-abrir ni re-diagnosticar)\n- mar turquesa RESUELTO"


class TestCompactorSticky:
    async def test_sticky_lands_in_summary_marker(self) -> None:
        comp = Compactor(CFG, FakeSummarizer("RESUMEN-X"), sticky_block=STICKY)
        out, report = await comp.compact(
            _history(6), system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        assert report is not None and report.summarized > 0
        marker = next(m.content for m in out if m.content.startswith("[CONTEXTO COMPACTADO"))
        assert "RESUMEN-X" in marker  # el resumen del modelo sigue ahí…
        assert "mar turquesa RESUELTO" in marker  # …Y el hecho cerrado LITERAL
        # el texto persistido del marker incluye el sticky (on_summary recibe el mismo texto)
        assert report.summary_text is not None and "mar turquesa RESUELTO" in report.summary_text

    async def test_sticky_survives_emergency_drop_too(self, tmp_path: Path) -> None:
        # cadena agotada → descarte de emergencia; el hecho cerrado NO puede
        # morir ahí tampoco (el incidente original mató 210 mensajes aquí)
        comp = Compactor(CFG, FakeSummarizer(None), dump_dir=tmp_path, sticky_block=STICKY)
        out, report = await comp.compact(
            _history(6), system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        assert report is not None and report.summary_failed is True
        marker = next(
            m.content for m in out if m.content.startswith("[COMPACTACIÓN DE EMERGENCIA]")
        )
        assert "mar turquesa RESUELTO" in marker

    async def test_no_sticky_keeps_old_markers(self) -> None:
        comp = Compactor(CFG, FakeSummarizer("RESUMEN-X"))  # sin sticky_block
        out, _ = await comp.compact(
            _history(6), system="s", tools=(), budget=Budget(100_000), status="exceeded"
        )
        marker = next(m.content for m in out if m.content.startswith("[CONTEXTO COMPACTADO"))
        assert "STICKY" not in marker  # nada de ruido cuando no hay hechos

    async def test_repeated_compaction_never_loses_sticky(self) -> None:
        # la propiedad clave: a lo largo de una sesión larga, N compactaciones
        # → N markers, TODOS con el hecho cerrado (regresión directa del mar
        # reabierto 5 veces). Entre pass y pass entra trabajo NUEVO (como en
        # una corrida real: el contexto vuelve a crecer).
        comp = Compactor(CFG, FakeSummarizer("RESUMEN-N"), sticky_block=STICKY)
        history = _history(6)
        for round_n in range(4):
            history, report = await comp.compact(
                history, system="s", tools=(), budget=Budget(100_000), status="exceeded"
            )
            assert report is not None and report.summarized > 0
            markers = [m.content for m in history if m.content.startswith("[CONTEXTO COMPACTADO")]
            assert all("mar turquesa RESUELTO" in m for m in markers)
            # crece el contexto otra vez con trabajo nuevo
            cid = f"r{round_n}"
            history.append(_assistant_call(cid, "read_file", {"path": f"f{round_n}.py"}))
            history.append(_tool_msg(cid, f"round {round_n}|{BIG}"))
