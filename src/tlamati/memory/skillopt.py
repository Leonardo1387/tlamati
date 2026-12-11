"""Tarea 4 (handoff 11-dic) — skillopt: auto-mejora de skills con gate estadístico.

Origen: rama ``spike/skillopt-v2`` (135 runs, $1.44). El spike original (S1.2)
midió +12-14 puntos (Fisher p=0.0085); la réplica v2 mostró que el EFECTO no
replica cuando la base ya es buena — pero el MECANISMO que importa (proposer +
juez estadístico + gate KEEP/DROP) frenó DOS veces una mutación que habría
degradado el rendimiento (20 puntos en coder). Sin juez estadístico, un arnés
que se "automejora" se autodegrada — esa es la tesis validada.

Lecciones del spike incrustadas aquí (NO se mergeó el árbol del spike — se
extrajo la lógica, mandato del handoff):
1. ``fisher_p_better``: exact test unilateral con stdlib math.comb (sin scipy).
2. Proposer: el modelo barato de razonamiento gasta max_tokens chicos PENSANDO
   y devuelve vacío → max_tokens alto + mínimo de chars + reintento.
3. Gate: KEEP solo si p<0.05 Y el candidato no es peor en NINGÚN brazo.
4. Nunca sobreescribir una skill viva con una propuesta no-benchmarkeada:
   las propuestas van a disco (``skillopt_dir``), la promoción requiere el
   benchmark explícito (el cierre de sesión solo PROPONE).

Flujo en producción:
- Cierre de sesión con ``--skillopt`` / ``skills.skillopt: true``: si la
  sesión tuvo fallos (tool errors / rechazo humano) y tocó skills, se propone
  una mejora por skill tocada (modelo barato) y se guarda como propuesta.
- ``benchmark()`` + ``judge()``: validación explícita con una fixture
  (como el protocolo del spike: juez = validador externo, nunca self-report).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tlamati.context.compaction import Summarizer
from tlamati.core.messages import Message
from tlamati.memory.skill_triggers import has_rejection

# Mínimo de chars para dar una propuesta por válida (spike bug #3: mut2 salió
# truncada a 181 chars en el primer intento; el modelo reasoning gasta el
# presupuesto pensando y devuelve poco o nada).
MIN_PROPOSAL_CHARS = 300

# Alfa del gate Fisher (el del spike: 0.05 unilateral).
FISHER_ALPHA = 0.05

PROPOSE_SYSTEM = (
    "Eres un optimizador de skills para un agente de terminal. Recibirás: el "
    "nombre de una skill existente, su contenido actual y transcripciones de "
    "fallos de sesiones donde el agente tropezó en su dominio. Escribe UNA "
    "SKILL.md MEJORADA (YAML frontmatter con name+description, cuerpo "
    "markdown) que, si el agente la consulta ANTES de trabajar, maximiza el "
    "éxito. Conserva lo que ya funciona; añade SOLO lo que los fallos "
    "demuestran que faltaba (trampas, comandos, orden de verificación). "
    "Cuerpo denso, accionable, <=300 palabras. Responde SOLO con el "
    "contenido del archivo, sin cercas de código."
)


def fisher_p_better(a_ok: int, a_n: int, b_ok: int, b_n: int) -> float:
    """Fisher exacto unilateral: P(B al menos tan bueno como lo observado vs A).

    Idéntico al del spike validado (stdlib math.comb, sin scipy). a = brazo
    baseline, b = candidato. p chico = evidencia de que b supera a a."""
    na, nb = a_n, b_n
    tot_ok = a_ok + b_ok
    n = na + nb
    if n == 0 or tot_ok == 0:
        return 1.0  # sin datos no hay evidencia: gate conservador
    lo = max(0, tot_ok - nb)

    def pmf(k: int) -> float:
        return math.comb(na, k) * math.comb(nb, tot_ok - k) / math.comb(n, tot_ok)

    return sum(pmf(k) for k in range(lo, a_ok + 1))


def detect_failures(messages: Sequence[Message]) -> list[dict[str, str]]:
    """Señales de fallo en el transcript (ground truth del tool stream +
    mensajes del humano, no la narración del modelo):
    - tool_results con is_error;
    - rechazo humano ("sigue mal", "no funcionó", …) en mensajes de usuario.
    Cada señal: {"kind": ..., "detail": ...} con detail capado."""
    out: list[dict[str, str]] = []
    for m in messages:
        if m.role == "tool" and m.tool_result is not None and m.tool_result.is_error:
            out.append({"kind": "tool_error", "detail": m.tool_result.content[:600]})
        elif m.role == "user" and m.content and has_rejection(m.content.lower()):
            out.append({"kind": "human_rejection", "detail": m.content[:600]})
    return out


@dataclass(frozen=True)
class SkilloptReport:
    """Qué hizo skillopt en el cierre (para el reporte humano)."""

    proposals: tuple[str, ...] = ()  # rutas de propuestas guardadas
    skipped_reason: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def human(self) -> str:
        bits: list[str] = []
        if self.skipped_reason:
            bits.append(f"[skillopt] sin propuestas: {self.skipped_reason}")
        for p in self.proposals:
            bits.append(f"[skillopt] propuesta: {p}")
        bits.extend(self.notes)
        return "\n".join(bits)


@dataclass(frozen=True)
class BenchResult:
    """Resultado de un brazo de benchmark: éxitos sobre n runs."""

    ok: int
    n: int

    @property
    def rate(self) -> float:
        return self.ok / self.n if self.n else 0.0


# Un run de benchmark: recibe (prompt, skill_text | None) y devuelve True si
# la corrida fue EXITOSA según el juez externo (nunca self-report del agente).
RunFn = Callable[[str, str | None], bool]


class SkillOptimizer:
    """Proposer + benchmark + juez estadístico (el mecanismo validado)."""

    def __init__(
        self,
        summarizer: Summarizer,
        proposals_dir: str | Path | None = None,
        retries: int = 2,
    ) -> None:
        self.summarizer = summarizer
        self.proposals_dir = Path(proposals_dir) if proposals_dir is not None else None
        self.retries = retries

    # ------------------------------------------------------------- propose
    async def propose(
        self,
        skill_name: str,
        current_body: str,
        failures: list[dict[str, str]],
    ) -> str | None:
        """Propone una SKILL.md mejorada. None si el modelo no produce nada
        válido tras los reintentos (fail-soft: sin propuesta honesta, nada).

        Lección del spike: el modelo barato reasoning puede devolver texto
        corto/vacio; se reintenta hasta ``retries`` veces y se exige un
        mínimo de chars."""
        payload = json.dumps(
            {
                "skill": skill_name,
                "contenido_actual": current_body[:8000],
                "fallos": failures[:6],
            },
            ensure_ascii=False,
        )
        prompt = f"{PROPOSE_SYSTEM}\n\n{payload}"
        for _attempt in range(self.retries + 1):
            try:
                text, _usage = await self.summarizer.summarize(prompt)
            except Exception:
                text = None  # advisory: jamás romper el cierre por skillopt
            if text and len(text.strip()) >= MIN_PROPOSAL_CHARS:
                return text.strip()
        return None

    def save_proposal(self, skill_name: str, proposal: str, tag: str = "") -> str | None:
        """Guarda la propuesta en el directorio de skillopt (NUNCA pisa la
        skill viva). Fail-soft: error de disco → None."""
        base = self.proposals_dir
        if base is None:
            base = Path.home() / ".local" / "share" / "tlamati" / "skillopt"
        try:
            dest = base / skill_name
            dest.mkdir(parents=True, exist_ok=True)
            import time

            ts = time.strftime("%Y%m%d_%H%M%S")
            name = f"{ts}{('_' + tag) if tag else ''}.proposed.md"
            path = dest / name
            n = 1
            while path.exists():
                path = dest / f"{ts}_{n}.proposed.md"
                n += 1
            path.write_text(proposal, encoding="utf-8")
            return str(path)
        except OSError:
            return None

    # ----------------------------------------------------------- benchmark
    def benchmark(
        self,
        prompt: str,
        baseline_skill: str | None,
        candidate_skill: str,
        run_fn: RunFn,
        n: int = 10,
    ) -> tuple[BenchResult, BenchResult]:
        """Corre n runs por brazo con ``run_fn`` (el harness real o un fake
        en tests). El juez de éxito es EXTERNO (run_fn) — nunca el
        self-report del agente (protocolo del spike: verify.py, no
        'lo hice')."""
        base_ok = 0
        cand_ok = 0
        for _i in range(n):
            try:
                if run_fn(prompt, baseline_skill):
                    base_ok += 1
            except Exception:
                pass  # run roto = fallo del brazo (honesto)
            try:
                if run_fn(prompt, candidate_skill):
                    cand_ok += 1
            except Exception:
                pass
        return BenchResult(base_ok, n), BenchResult(cand_ok, n)

    # --------------------------------------------------------------- judge
    @staticmethod
    def judge(
        baseline: BenchResult,
        candidate: BenchResult,
        per_model: Sequence[tuple[BenchResult, BenchResult]] = (),
        alpha: float = FISHER_ALPHA,
    ) -> bool:
        """Gate del spike: KEEP solo si el candidato es significativamente
        mejor (Fisher pooled p<alpha) Y no es peor que el baseline en
        NINGÚN brazo/modelo individual (la mutación que degrada un modelo
        se rechaza aunque el pooled gane)."""
        p = fisher_p_better(baseline.ok, baseline.n, candidate.ok, candidate.n)
        if p >= alpha:
            return False
        if candidate.rate < baseline.rate:
            return False
        return all(c.rate >= b.rate for b, c in per_model)


async def skillopt_close(
    *,
    optimizer: SkillOptimizer,
    library: Any,  # SkillLibrary (evita ciclo de import en session_close)
    touched: Sequence[str],
    messages: list[Message],
) -> SkilloptReport:
    """Paso skillopt del cierre de sesión: detecta fallos, propone mejoras
    para las skills tocadas y las guarda como propuestas. Nunca lanza
    (advisory como dream): cualquier error → skipped_reason honesto."""
    try:
        failures = detect_failures(messages)
        if not failures:
            return SkilloptReport(skipped_reason="sesión sin fallos detectados")
        if not touched:
            return SkilloptReport(skipped_reason="la sesión no tocó skills")
        proposals: list[str] = []
        notes: list[str] = []
        for name in touched:
            sk = library.get(name) if library is not None else None
            if sk is None:
                continue
            try:
                body = sk.path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            proposal = await optimizer.propose(name, body, failures)
            if proposal is None:
                notes.append(f"[skillopt] {name}: sin propuesta válida del modelo")
                continue
            path = optimizer.save_proposal(name, proposal)
            if path:
                proposals.append(path)
            else:
                notes.append(f"[skillopt] {name}: propuesta generada pero no guardable")
        return SkilloptReport(
            proposals=tuple(proposals), notes=tuple(notes)
        )
    except Exception as e:
        return SkilloptReport(skipped_reason=f"error interno: {type(e).__name__}: {e}")
