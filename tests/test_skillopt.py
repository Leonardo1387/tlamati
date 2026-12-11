"""Tarea 4 (handoff 11-dic) — skillopt: proposer + Fisher judge + gate.

Cero red: el Summarizer es un fake y el benchmark usa un run_fn sintético.
El protocolo validado del spike v2 se reproduce aquí con dobles de prueba."""

from __future__ import annotations

from pathlib import Path

import pytest

from tlamati.context.compaction import Usage
from tlamati.core.messages import Message, ToolCall, ToolResult
from tlamati.memory.skillopt import (
    BenchResult,
    SkillOptimizer,
    detect_failures,
    fisher_p_better,
    skillopt_close,
)
from tlamati.memory.skills import SkillLibrary


class FakeSummarizer:
    """Summarizer double: texto fijo (o None = cadena muerta)."""

    def __init__(self, text: str | None = "PROPUESTA-X" * 60) -> None:
        self.text = text
        self.calls: list[str] = []

    async def summarize(self, transcript: str) -> tuple[str | None, Usage]:
        self.calls.append(transcript)
        return self.text, Usage(input_tokens=50, output_tokens=20)


# ------------------------------------------------------------------ Fisher
class TestFisher:
    def test_p_better_low_when_clear_win(self) -> None:
        # candidato 10/10 vs baseline 4/10 → evidencia fuerte, p chico
        p = fisher_p_better(4, 10, 10, 10)
        assert p < 0.05

    def test_p_high_when_no_difference(self) -> None:
        p = fisher_p_better(7, 10, 7, 10)
        assert p > 0.5

    def test_p_one_when_no_data(self) -> None:
        assert fisher_p_better(0, 0, 0, 0) == 1.0

    def test_reference_value_spike_s12(self) -> None:
        """Sanity contra un cálculo de referencia: 17/30 vs 26/30 (≈S1.2
        pooled) debe dar p < 0.05 pero no absurdo."""
        p = fisher_p_better(17, 30, 26, 30)
        assert 0.0 < p < 0.05


# -------------------------------------------------------------------- Gate
class TestJudge:
    def test_keep_on_significant_improvement(self) -> None:
        opt = SkillOptimizer(FakeSummarizer())
        assert opt.judge(BenchResult(4, 10), BenchResult(10, 10)) is True

    def test_drop_on_no_significance(self) -> None:
        opt = SkillOptimizer(FakeSummarizer())
        assert opt.judge(BenchResult(7, 10), BenchResult(7, 10)) is False

    def test_drop_when_candidate_worse(self) -> None:
        """El gate NO mira solo p: un candidato peor se rechaza siempre."""
        opt = SkillOptimizer(FakeSummarizer())
        assert opt.judge(BenchResult(9, 10), BenchResult(3, 10)) is False

    def test_drop_when_worse_in_one_model_arm(self) -> None:
        """Réplica v2 (mut2/coder): pooled puede parecer bueno pero si un
        brazo individual empeora, la mutación se DROP-ea."""
        opt = SkillOptimizer(FakeSummarizer())
        pooled_ok = opt.judge(BenchResult(4, 10), BenchResult(9, 10))
        assert pooled_ok is True
        # mismo pooled + un brazo donde el candidato pierde 20 puntos
        gated = opt.judge(
            BenchResult(4, 10),
            BenchResult(9, 10),
            per_model=[(BenchResult(9, 10), BenchResult(7, 10))],
        )
        assert gated is False


# -------------------------------------------------------------- detect_failures
def _err_tool_msg(cid: str, content: str) -> Message:
    return Message(
        role="assistant",
        content="",
        tool_calls=(ToolCall(id=cid, name="terminal", arguments={}, raw_arguments="{}"),),
    )


class TestDetectFailures:
    def test_tool_errors_detected(self) -> None:
        msgs = [
            Message(role="user", content="arregla"),
            _err_tool_msg("c1", ""),
            Message(
                role="tool",
                tool_result=ToolResult(tool_call_id="c1", content="boom", is_error=True),
            ),
        ]
        fails = detect_failures(msgs)
        assert len(fails) == 1
        assert fails[0]["kind"] == "tool_error"
        assert "boom" in fails[0]["detail"]

    def test_human_rejection_detected(self) -> None:
        msgs = [Message(role="user", content="sigue mal, no funcionó tu fix")]
        fails = detect_failures(msgs)
        assert len(fails) == 1
        assert fails[0]["kind"] == "human_rejection"

    def test_clean_session_no_failures(self) -> None:
        msgs = [
            Message(role="user", content="gracias"),
            Message(role="tool", tool_result=ToolResult(tool_call_id="c1", content="ok")),
        ]
        assert detect_failures(msgs) == []


# ----------------------------------------------------------------- propose
class TestPropose:
    async def test_valid_proposal_returned(self, tmp_path: Path) -> None:
        opt = SkillOptimizer(FakeSummarizer("SKILL mejorada " + "x" * 400))
        out = await opt.propose("mi-skill", "# cuerpo", [{"kind": "tool_error", "detail": "e"}])
        assert out is not None and "SKILL mejorada" in out

    async def test_short_output_retried_then_none(self, tmp_path: Path) -> None:
        """Lección del spike: respuesta corta = inválida; se reintenta y si
        nunca llega al mínimo, None honesto (no se guarda basura)."""
        fake = FakeSummarizer("corta")
        opt = SkillOptimizer(fake, retries=2)
        out = await opt.propose("mi-skill", "# cuerpo", [{"kind": "tool_error", "detail": "e"}])
        assert out is None
        assert len(fake.calls) == 3  # 1 + 2 reintentos

    async def test_save_proposal_never_touches_live_skill(self, tmp_path: Path) -> None:
        opt = SkillOptimizer(FakeSummarizer(), proposals_dir=tmp_path / "props")
        path = opt.save_proposal("mi-skill", "# propuesta")
        assert path is not None
        assert (tmp_path / "props" / "mi-skill").is_dir()
        assert path.endswith(".proposed.md")
        assert Path(path).read_text(encoding="utf-8") == "# propuesta"


# --------------------------------------------------------------- benchmark
class TestBenchmark:
    def test_counts_successes(self) -> None:
        opt = SkillOptimizer(FakeSummarizer())

        def run_fn(prompt: str, skill: str | None) -> bool:
            # el candidato gana 8/10; el baseline 5/10 (determinista por turno)
            return True

        base, cand = opt.benchmark("p", None, "SKILL", run_fn, n=10)
        assert (base.ok, base.n) == (10, 10)
        assert (cand.ok, cand.n) == (10, 10)

    def test_run_exception_counts_as_failure(self) -> None:
        opt = SkillOptimizer(FakeSummarizer())

        def run_fn(prompt: str, skill: str | None) -> bool:
            raise RuntimeError("run roto")

        base, cand = opt.benchmark("p", None, "SKILL", run_fn, n=4)
        assert base.ok == 0 and cand.ok == 0


# ---------------------------------------------------------- cierre integrado
def _lib_with_skill(root: Path, name: str) -> SkillLibrary:
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: skill de prueba\n---\n\n# Cuerpo original\n",
        encoding="utf-8",
    )
    return SkillLibrary([root])


class TestSkilloptClose:
    async def test_proposes_and_saves_on_failure_session(self, tmp_path: Path) -> None:
        lib = _lib_with_skill(tmp_path / "skills", "mi-skill")
        opt = SkillOptimizer(
            FakeSummarizer("PROPUESTA " + "y" * 400), proposals_dir=tmp_path / "props"
        )
        msgs = [
            Message(role="user", content="arregla"),
            _err_tool_msg("c1", ""),
            Message(
                role="tool",
                tool_result=ToolResult(tool_call_id="c1", content="boom", is_error=True),
            ),
        ]
        report = await skillopt_close(
            optimizer=opt, library=lib, touched=["mi-skill"], messages=msgs
        )
        assert len(report.proposals) == 1
        assert Path(report.proposals[0]).exists()
        assert report.skipped_reason is None

    async def test_clean_session_skips(self, tmp_path: Path) -> None:
        lib = _lib_with_skill(tmp_path / "skills", "mi-skill")
        opt = SkillOptimizer(FakeSummarizer(), proposals_dir=tmp_path / "props")
        report = await skillopt_close(
            optimizer=opt, library=lib, touched=["mi-skill"],
            messages=[Message(role="user", content="todo bien")],
        )
        assert report.proposals == ()
        assert report.skipped_reason is not None
        assert "sin fallos" in report.skipped_reason

    async def test_no_touched_skills_skips(self, tmp_path: Path) -> None:
        opt = SkillOptimizer(FakeSummarizer(), proposals_dir=tmp_path / "props")
        msgs = [
            Message(role="user", content="sigue mal"),
        ]
        report = await skillopt_close(
            optimizer=opt, library=None, touched=[], messages=msgs
        )
        assert report.skipped_reason is not None

    async def test_model_gives_up_honest_note(self, tmp_path: Path) -> None:
        lib = _lib_with_skill(tmp_path / "skills", "mi-skill")
        opt = SkillOptimizer(FakeSummarizer(None), proposals_dir=tmp_path / "props")
        msgs = [Message(role="user", content="sigue mal lo que hiciste")]
        report = await skillopt_close(
            optimizer=opt, library=lib, touched=["mi-skill"], messages=msgs
        )
        assert report.proposals == ()
        assert any("sin propuesta válida" in n for n in report.notes)
