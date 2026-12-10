"""C3 — Skills: SKILL.md discovery + `skill_view` tool.

Format is 100% hermes-compatible BY DESIGN (GUIA C3 destilada): a skill is a
directory with a SKILL.md whose YAML frontmatter carries `name` + `description`
and whose body is markdown. Linked files live in references/, templates/,
scripts/, assets/ subdirs.

The migration promise (founder's "1-click" differentiator): pointing
``SkillLibrary`` at ~/.hermes/skills reads an existing hermes library as-is —
no conversion, no re-export. Tlamati skills dirs default to
~/.local/share/tlamati/skills (user) + .tlamati/skills (project), and extra
dirs can be added by config/flag (that's how hermes compat ships: one flag).

Injection model (donor: hermes skills_list/skill_view split; CC activate-skill
+ gemini skills/ scanning): the system prompt carries ONLY the catalog
(name + description, stable order = cacheable prefix intact). Full bodies are
loaded ON DEMAND through the `skill_view` tool — a skill body never bloats the
prefix until the model decides it needs it. skill_view output is
microcompact-whitelisted: re-fetchable from disk at zero cost.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from tlamati.tools.registry import Tool

MAX_BODY_CHARS = 100_000  # honest truncation at the spout (M1 rule)

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path  # SKILL.md
    category: str = ""
    # frontmatter status (C8 judge + Pieza A): "" | unverified | candidate | retired
    status: str = ""
    provenance: dict[str, Any] = field(default_factory=dict)  # extra keys, preserved
    fm_extra: dict[str, Any] = field(default_factory=dict)

    @property
    def dir(self) -> Path:
        return self.path.parent

    def linked_files(self) -> dict[str, list[str]]:
        """references/templates/scripts/assets inventories (relative paths)."""
        out: dict[str, list[str]] = {}
        for sub in ("references", "templates", "scripts", "assets"):
            d = self.dir / sub
            if d.is_dir():
                files = sorted(str(p.relative_to(self.dir)) for p in d.rglob("*") if p.is_file())
                if files:
                    out[sub] = files
        return out


def parse_skill(skill_md: Path, category: str = "") -> Skill | None:
    """Parse frontmatter; None if missing/invalid (skip honestly, never crash
    the catalog — a broken skill file must not brick the agent)."""
    try:
        text = skill_md.read_text(encoding="utf-8")
    except OSError:
        return None
    m = _FRONTMATTER_RE.match(text)
    if m is None:
        return None
    try:
        fm = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        return None
    if not isinstance(fm, dict):
        return None
    name = str(fm.get("name", "")).strip()
    desc = str(fm.get("description", "")).strip()
    if not name or not desc:
        return None
    prov = fm.get("provenance")
    return Skill(
        name=name,
        description=desc,
        path=skill_md,
        category=category,
        status=str(fm.get("status", "")).strip(),
        provenance=prov if isinstance(prov, dict) else {},
        fm_extra={k: v for k, v in fm.items() if k not in ("name", "description", "status")},
    )


class SkillLibrary:
    """Scans skill roots (stable order), dedupes by name (first root wins)."""

    def __init__(self, roots: list[Path]) -> None:
        self.roots = roots
        self._skills: dict[str, Skill] = {}
        self.rescan()

    def rescan(self) -> None:
        skills: dict[str, Skill] = {}
        for root in self.roots:
            if not root.is_dir():
                continue
            for skill_md in sorted(root.glob("*/SKILL.md")) + sorted(root.glob("*/*/SKILL.md")):
                # hidden dirs (.archive/ in hermes = retired skills) are skipped
                rel = skill_md.parent.relative_to(root)
                if any(part.startswith(".") for part in rel.parts):
                    continue
                category = str(rel.parent) if len(rel.parts) > 1 else ""
                sk = parse_skill(skill_md, category=category)
                if sk is not None and sk.name not in skills:
                    skills[sk.name] = sk
        self._skills = skills

    def catalog(self) -> list[Skill]:
        return sorted(self._skills.values(), key=lambda s: (s.category, s.name))

    def get(self, name: str) -> Skill | None:
        """Acepta el nombre pelado Y la forma publicada por catalog_text
        ("categoria/nombre") — bug real dogfooding #2: el catálogo mostraba
        el prefijo pero get() lo rechazaba (4 errores is_error en sesión).

        T6 (50% de los errores reales de dogfooding venían de skill_view):
        además resuelve la forma "categoría/nombre" contra la forma canónica
        publicada (prefijo de categoría completo, no solo el último segmento)
        y es case-insensitive como último recurso — el modelo transcribe
        nombres del catálogo a mano y se equivoca en mayúsculas."""
        sk = self._skills.get(name)
        if sk is not None:
            return sk
        if "/" in name:
            sk = self._skills.get(name.rpartition("/")[2])
            if sk is not None:
                return sk
            # T6: "cat/nombre" exacto contra la forma publicada (category/name).
            low = name.lower()
            for cand in self._skills.values():
                if cand.category and f"{cand.category}/{cand.name}".lower() == low:
                    return cand
        # T6 último recurso: case-insensitive sobre el nombre pelado.
        low_name = name.lower().rpartition("/")[2]
        for cand in self._skills.values():
            if cand.name.lower() == low_name:
                return cand
        return None

    def suggestions(self, name: str, limit: int = 3) -> list[str]:
        """T6: candidatos cercanos al nombre pedido (difflib sobre nombre
        pelado Y forma publicada). Para el mensaje de error: "no existe X;
        ¿quisiste Y?" — el modelo se autocorrige en 1 turno en vez de 4."""
        low = name.lower().rpartition("/")[2]
        published: dict[str, str] = {}
        for cand in self._skills.values():
            prefix = f"{cand.category}/" if cand.category else ""
            published[prefix + cand.name] = cand.name
            published[cand.name] = cand.name
        close = difflib.get_close_matches(low, list(published), n=limit, cutoff=0.5)
        # Dedupe preservando orden de cercanía (nombre canónico como etiqueta).
        out: list[str] = []
        for c in close:
            canonical = published[c]
            if canonical not in out:
                out.append(canonical)
        return out[:limit]

    def catalog_text(self, only: Collection[str] | None = None) -> str:
        """The block injected into the system prompt. Stable order → the
        cacheable prefix only changes when the library changes. `only` (C6
        routing): restrict to a name allowlist — callers must pass a STABLE
        allowlist per run (workspace-level), never per turn (cache sacred)."""
        lines = [
            "Skills disponibles (procedimientos reutilizables). Para usar una:",
            "skill_view(name). Solo carga las relevantes para la tarea actual.",
        ]
        allowed = {n.lower() for n in only} if only is not None else None
        for s in self.catalog():
            if allowed is not None and s.name.lower() not in allowed:
                continue
            prefix = f"{s.category}/" if s.category else ""
            mark = ""
            if s.status == "candidate":
                mark = " (candidate)"
            elif s.status == "unverified":
                mark = " (unverified)"
            lines.append(f"- {prefix}{s.name}: {s.description}{mark}")
        return "\n".join(lines)


def make_skill_tools(library: SkillLibrary) -> list[Tool]:
    async def skill_list_run(args: dict[str, Any]) -> str:
        cat = library.catalog()
        if not cat:
            return "(sin skills instaladas)"
        return library.catalog_text() + f"\n\n({len(cat)} skills)"

    async def skill_view_run(args: dict[str, Any]) -> str:
        name = str(args.get("name", "")).strip()
        sk = library.get(name)
        if sk is None:
            # T6: sugerencias difflib antes del listado plano — el modelo se
            # autocorrige en 1 turno ("no existe X; ¿quisiste Y?") en vez de
            # escanear 20 nombres a ojo (50% de los errores reales de dogfood).
            sugg = library.suggestions(name)
            hint = f" ¿quisiste decir: {', '.join(sugg)}?" if sugg else ""
            known = ", ".join(s.name for s in library.catalog()[:20])
            if not known:
                return (
                    f"ERROR: skill {name!r} no existe y NO hay ninguna skill "
                    "cargada. Las raíces de skills están vacías — verifica el "
                    "flag --skills-dir (ej. --skills-dir ~/.hermes/skills) o "
                    "config skills.extra_dirs."
                )
            return f"ERROR: skill {name!r} no existe.{hint} Disponibles: {known}"
        file_path = str(args.get("file_path", "")).strip()
        if file_path:
            target = (sk.dir / file_path).resolve()
            # Path-escape guard: linked files only, inside the skill dir.
            if not str(target).startswith(str(sk.dir.resolve())):
                return "ERROR: file_path fuera del directorio del skill"
            if not target.is_file():
                return f"ERROR: {file_path} no existe en {sk.name}"
            return target.read_text(encoding="utf-8", errors="replace")[:MAX_BODY_CHARS]
        body = sk.path.read_text(encoding="utf-8", errors="replace")
        out = body[:MAX_BODY_CHARS]
        if len(body) > MAX_BODY_CHARS:
            out += "\n... [truncated]"
        linked = sk.linked_files()
        if linked:
            out += "\n\nLinked files (skill_view con file_path para leerlos):"
            for files in linked.values():
                for f in files:
                    out += f"\n- {f}"
        return out

    return [
        Tool(
            name="skill_view",
            description=(
                "Cargar el contenido completo de una skill (SKILL.md) o un archivo "
                "vinculado (file_path: references/…, templates/…, scripts/…). "
                "Resultado re-obtenible del disco."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "file_path": {
                        "type": "string",
                        "description": "opcional: archivo vinculado dentro del skill",
                    },
                },
                "required": ["name"],
            },
            run=skill_view_run,
        ),
        Tool(
            name="skill_list",
            description="Listar skills instaladas (nombre + descripción).",
            input_schema={"type": "object", "properties": {}},
            run=skill_list_run,
        ),
    ]


def hermes_skill_root() -> Path:
    """The hermes library location (E3d P1: zero-ceremony migration — an
    existing hermes install is reused as-is, no flag, no copy)."""
    return Path.home() / ".hermes" / "skills"


def default_skill_roots(cwd: Path, extra: list[Path] | None = None) -> list[Path]:
    """Project first (overrides), then user, then extra dirs, then hermes.

    E3d: ``~/.hermes/skills`` is appended ALWAYS-LAST whenever it exists
    (founder decision 19-nov, option A: zero commands — `tlamati` bare sees
    the hermes library). Last position means an explicit project/user/extra
    root still wins on name collisions (first root wins dedupe)."""
    roots = [
        cwd / ".tlamati" / "skills",
        Path.home() / ".local" / "share" / "tlamati" / "skills",
    ]
    if extra:
        roots.extend(extra)
    hermes = hermes_skill_root()
    if hermes.is_dir() and hermes not in roots:
        roots.append(hermes)
    return roots
