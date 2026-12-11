"""C8 — session close: auto-dream + skill judge + provenance (one routine).

Why this exists (08-dic audit): C2 auto-dream was wired ONLY to headless and
only behind --dream, while nearly every real session (founder + experts) runs
in the TUI — the consolidation the product promises never actually slept.
C7 added the write path but no quality gate between "created" and "accepted".

close_session() runs AFTER the loop, never in the hot turn (C2 invariant),
with the cheap compact-model chain:

1. dream()      — memory consolidation (unchanged contract, still never
                  raises; report returned to the caller for display).
2. skill judge  — ONE call, only if the session created/patched skills
                  (detected from the real Message.tool_calls, not the model's
                  memory of them). Verdicts: keep (status cleared -> stays),
                  candidate (status: candidate in frontmatter), discard
                  (dir -> .archive/, invisible to the scanner, restorable).
3. provenance   — every skill the session touched gets provenance.stamped_by
                  appended if missing (belt for ctx-less writes / manual edits).

Judge failure (model down, bad JSON) = honest skip: skills stay as written,
report says so. Never destroy data on a judge hiccup — discard only happens
on an explicit, parsed "discard" verdict for a skill we verified exists.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from tlamati.context.compaction import Summarizer
from tlamati.core.messages import Message
from tlamati.memory.dream import DreamReport, dream
from tlamati.memory.skill_author import _stamp_touched
from tlamati.memory.skills import SkillLibrary

JUDGE_SYSTEM = (
    "Eres el juez de calidad de una librería de skills. Recibes: (a) la "
    "lista de skills creadas o parcheadas en esta sesión, (b) un extracto "
    "del transcript. Para CADA skill, veredicto:\n"
    "- keep: pasos concretos y probados en la sesión (comandos/output reales), "
    "reutilizable fuera de esta tarea exacta, no trivial ni genérica.\n"
    "- candidate: útil pero incompleta (falta trampa clave, comando sin "
    "verificar, o alcance dudoso). Se queda en catálogo marcada candidate.\n"
    "- discard: trivial, fabricada sin evidencia en el transcript, "
    "irrecuperablemente específica de esta sesión, o duplicado de una skill "
    "existente sin añadir nada.\n"
    "Criterio de evidencia: si el transcript NO muestra que los pasos "
    "funcionaron (solo que el agente los afirmó), como máximo candidate.\n"
    "REGLA DE RE-APERTURA (09-dic): si el transcript muestra RECHAZO HUMANO "
    "de una solución anterior ('sigue mal', 'no funcionó', 'no hizo nada', "
    "nombre de actor pegado desde el motor) Y esta sesión creó una skill "
    "NUEVA del mismo dominio en vez de corregir la existente → verdict "
    "discard para la NUEVA, y añade el nombre de la skill ORIGINAL culpable "
    "a revert_unverified (su corrección/experta debe fusionarse ahí, no en "
    "una paralela). Una corrección de experto en el transcript (p.ej. "
    "'borra el actor, re-impórtalo, re-asigna meshes/texturas') es señal "
    "ALTA de que el patch a la skill original era obligatorio.\n"
    "Responde EXCLUSIVAMENTE JSON: {\"verdicts\": [{\"name\": \"...\", "
    "\"verdict\": \"keep|candidate|discard\", \"reason\": \"1 frase\"}], "
    "\"revert_unverified\": [\"nombre-skill-original\"]}"
)

MAX_EXTRACT_CHARS = 12_000
_JUDGE_ACTIONS = ("create", "patch", "edit")


@dataclass(frozen=True)
class SkillVerdict:
    name: str
    verdict: str  # keep | candidate | discard
    reason: str = ""


@dataclass(frozen=True)
class CloseReport:
    dream: DreamReport | None = None
    touched: tuple[str, ...] = ()  # skills created/patched this session
    verdicts: tuple[SkillVerdict, ...] = ()
    archived: tuple[str, ...] = ()
    skipped_reason: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def human(self) -> str:
        bits = []
        if self.dream is not None:
            bits.append(self.dream.human())
        if self.skipped_reason:
            bits.append(f"[judge] sin jueceo: {self.skipped_reason}")
        elif self.touched:
            vmap = {v.name: v.verdict for v in self.verdicts}
            bits.append(
                "[judge] "
                + ", ".join(f"{n}:{vmap.get(n, 'sin-veredicto')}" for n in self.touched)
                + (f" — archivadas: {len(self.archived)}" if self.archived else "")
            )
        bits.extend(self.notes)
        return "\n".join(bits) if bits else "[cierre] nada que consolidar"


def skills_touched_this_session(
    messages: list[Message], user_root: Path
) -> list[str]:
    """Names of user-root skills this session created/patched/edited.

    Ground truth = the actual tool-call stream (what the registry executed),
    not the model's narration. Only names whose SKILL.md currently lives under
    user_root qualify (same read-only-roots rule as C7); deleted skills drop
    out naturally because the file is gone."""
    root = user_root.resolve()
    seen: set[str] = set()
    out: list[str] = []
    for m in messages:
        if m.role != "assistant":
            continue
        for tc in m.tool_calls:
            if tc.name == "skill_manage":
                if str(tc.arguments.get("action", "")) not in _JUDGE_ACTIONS:
                    continue
                nm = str(tc.arguments.get("name", ""))
            elif tc.name in ("skill_write_file", "skill_remove_file"):
                nm = str(tc.arguments.get("name", ""))
            else:
                continue
            if not nm or nm in seen or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", nm):
                continue
            cat = str(tc.arguments.get("category", "")).strip("/")
            for d in (user_root / cat / nm if cat else None, user_root / nm):
                md = d / "SKILL.md" if d is not None else None
                if md is not None and md.is_file():
                    try:
                        if md.resolve().is_relative_to(root):
                            seen.add(nm)
                            out.append(nm)
                            break
                    except OSError:
                        break
    return out


def _judge_extract(messages: list[Message]) -> str:
    lines: list[str] = []
    for m in messages:
        if m.role == "user":
            # Pieza B (09-dic): el rechazo humano y la receta del experto
            # viven en mensajes de USER — el juez no puede juzgar reopen si
            # no los ve. Cap por mensaje para no comerse el presupuesto.
            if m.content:
                lines.append(f"humano: {m.content[:400]}")
        elif m.role == "assistant":
            if m.content:
                lines.append(f"asistente: {m.content[:400]}")
            for tc in m.tool_calls:
                if tc.name.startswith("skill_"):
                    keep = {
                        k: str(v)[:120]
                        for k, v in tc.arguments.items()
                        if k in ("action", "name", "category", "description")
                    }
                    lines.append(f"asistente usó {tc.name}: {keep}")
        elif m.role == "tool" and m.tool_result is not None:
            tag = " (error)" if m.tool_result.is_error else ""
            lines.append(f"tool_result{tag}: {m.tool_result.content[:160]}")
    text = "\n".join(lines)
    return text[-MAX_EXTRACT_CHARS:]


def parse_judge_output(raw: str) -> tuple[list[SkillVerdict], list[str]]:
    """Devuelve (verdicts, revert_unverified). Pieza B: revert_unverified son
    nombres de skills ORIGINALES que el juez manda de vuelta a unverified
    (rechazo humano detectado en el transcript). Lista ausente/inválida = []
    (backward-compatible con respuestas del juez viejo)."""
    text = raw.strip()
    if text.startswith("```"):
        parts = text.split("\n")
        text = "\n".join(p for p in parts if not p.strip().startswith("```")).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("respuesta sin JSON")
    data = json.loads(text[start : end + 1])
    vs = data.get("verdicts")
    if not isinstance(vs, list):
        raise ValueError("JSON sin 'verdicts' lista")
    out: list[SkillVerdict] = []
    for v in vs:
        if not isinstance(v, dict):
            continue
        nm = str(v.get("name", "")).strip()
        vd = str(v.get("verdict", "")).strip()
        if nm and vd in ("keep", "candidate", "discard"):
            out.append(SkillVerdict(name=nm, verdict=vd, reason=str(v.get("reason", ""))[:300]))
    revert: list[str] = []
    rv = data.get("revert_unverified")
    if isinstance(rv, list):
        for item in rv:
            s = str(item).strip()
            if s and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", s):
                revert.append(s)
    return out, revert


def _set_status(skill_md: Path, status: str) -> None:
    """Rewrite frontmatter status (best-effort, same contract as _stamp_touched)."""
    try:
        text = skill_md.read_text(encoding="utf-8")
        m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.DOTALL)
        if m is None:
            return
        fm = yaml.safe_load(m.group(1))
        if not isinstance(fm, dict):
            return
        if status:
            fm["status"] = status
        else:
            fm.pop("status", None)
        new_fm = yaml.safe_dump(fm, sort_keys=False, width=10_000).strip()
        skill_md.write_text(f"---\n{new_fm}\n---\n" + text[m.end():], encoding="utf-8")
    except (OSError, yaml.YAMLError):
        return


def _archive(skill_dir: Path, user_root: Path) -> str | None:
    """Move skill dir into user_root/.archive/ (scanner skips dot-dirs)."""
    name = skill_dir.name
    dest = user_root / ".archive" / name
    try:
        (user_root / ".archive").mkdir(exist_ok=True)
        if dest.exists():
            dest = user_root / ".archive" / f"{name}-{time.strftime('%H%M%S')}"
        shutil.move(str(skill_dir), str(dest))
        return str(dest)
    except OSError:
        return None


def find_skill_in_root(library: SkillLibrary, name: str, user_root: Path) -> Path | None:
    sk = library.get(name)
    if sk is None:
        return None
    try:
        if sk.path.resolve().is_relative_to(user_root.resolve()):
            return sk.path.parent
    except OSError:
        pass
    return None


async def judge_skills(
    summarizer: Summarizer,
    library: SkillLibrary,
    user_root: Path,
    messages: list[Message],
) -> tuple[tuple[SkillVerdict, ...], tuple[str, ...], str | None]:
    """Run the judge pass. Returns (verdicts, archived_paths, skipped_reason)."""
    touched = skills_touched_this_session(messages, user_root)
    if not touched:
        return (), (), None
    extract = _judge_extract(messages)
    names_block = "\n".join(f"- {n}" for n in touched)
    prompt = (
        f"{JUDGE_SYSTEM}\n\nSkills tocadas en esta sesión:\n{names_block}\n\n"
        f"Extracto del transcript:\n\n{extract}"
    )
    try:
        text, _usage = await summarizer.summarize(prompt)
    except Exception as e:
        return (), (), f"modelo falló: {e}"
    if not text:
        return (), (), "modelo devolvió vacío"
    try:
        verdicts, revert = parse_judge_output(text)
    except (ValueError, json.JSONDecodeError) as e:
        return (), (), f"respuesta no es JSON válido: {e}"
    vmap = {v.name: v for v in verdicts}
    archived: list[str] = []
    for name in touched:
        base = find_skill_in_root(library, name, user_root)
        v = vmap.get(name)
        if base is None:
            # maybe deleted later in the session by skill_manage(delete) — skip honestly
            continue
        if v is None:
            continue  # no verdict for this skill: leave as written
        md = base / "SKILL.md"
        if v.verdict == "keep":
            _set_status(md, "")
        elif v.verdict == "candidate":
            _set_status(md, "candidate")
        else:  # discard — ONLY explicit parsed verdict reaches here
            p = _archive(base, user_root)
            if p:
                archived.append(p)
    # Pieza B: revert-status — skills ORIGINALES (no necesariamente tocadas
    # esta sesión) que el juez manda de vuelta a unverified porque el humano
    # rechazó la solución que destilaron. Solo user_root; solo si existe.
    for name in revert:
        base = find_skill_in_root(library, name, user_root)
        if base is None:
            continue
        _set_status(base / "SKILL.md", "unverified")
    library.rescan()
    return tuple(verdicts), tuple(archived), None


async def close_session(
    *,
    library: SkillLibrary | None,
    user_root: Path | None,
    mem_store: Any,
    summarizer: Summarizer,
    messages: list[Message],
    session_id: str,
    run_dream: bool = True,
    run_skillopt: bool = False,
    skillopt_dir: str | Path | None = None,
) -> CloseReport:
    """Full session-close pipeline. All passes are independent: dream failure
    never blocks judging, and vice versa. NEVER raises (C2 rule extended).

    Tarea 4 (handoff 11-dic): ``run_skillopt`` añade el paso de auto-mejora
    de skills (skillopt) — propone mejoras para las skills tocadas cuando la
    sesión tuvo fallos, y las guarda como propuestas en ``skillopt_dir``
    (nunca pisa skills vivas; la promoción requiere benchmark explícito)."""
    dream_report: DreamReport | None = None
    if mem_store is not None and run_dream:
        try:
            dream_report = await dream(mem_store, summarizer, messages)
        except Exception as e:  # belt: dream never raises, but keep the promise locally
            dream_report = DreamReport(skipped_reason=f"error interno: {e}")

    verdicts: tuple[SkillVerdict, ...] = ()
    archived: tuple[str, ...] = ()
    skipped: str | None = None
    notes: list[str] = []
    touched: tuple[str, ...] = ()
    if library is not None and user_root is not None:
        try:
            # belt: stamp touched_by on everything the session touched, even
            # if the write happened before ctx plumbing (manual edits included
            # only if they are detectable — tool stream is the source).
            names = skills_touched_this_session(messages, user_root)
            for nm in names:
                base = find_skill_in_root(library, nm, user_root)
                if base is not None:
                    _stamp_touched(base / "SKILL.md", session_id)
            touched = tuple(names)
            if touched:
                verdicts, archived, skipped = await judge_skills(
                    summarizer, library, user_root, messages
                )
            if archived:
                notes.append(
                    f"[judge] {len(archived)} skill(s) a {user_root / '.archive'} "
                    "(restaurable)"
                )
        except Exception as e:
            skipped = f"excepción: {type(e).__name__}: {e}"
    # Tarea 4: skillopt corre ASÍNCRONO al cierre (como dream), tras el juez —
    # las propuestas usan las skills ya juzgadas/selladas de esta sesión.
    if run_skillopt and library is not None:
        from tlamati.memory.skillopt import SkillOptimizer, skillopt_close

        try:
            optimizer = SkillOptimizer(summarizer, proposals_dir=skillopt_dir)
            sk_report = await skillopt_close(
                optimizer=optimizer,
                library=library,
                touched=touched,
                messages=messages,
            )
            for line in sk_report.human().splitlines():
                notes.append(line)
        except Exception as e:
            notes.append(f"[skillopt] sin propuestas: excepción {type(e).__name__}: {e}")
    return CloseReport(
        dream=dream_report,
        touched=touched,
        verdicts=verdicts,
        archived=archived,
        skipped_reason=skipped,
        notes=tuple(notes),
    )
