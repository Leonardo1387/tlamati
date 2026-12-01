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

# T1 (handoff 11-dic, auto-carga): tokenización determinística para
# resolve_relevant — sin NLP, sin embeddings, sin dependencias nuevas.
_TOKEN_RE = re.compile(r"[a-z0-9_]{3,}")

# Palabras que aparecen en casi cualquier prompt y no discriminan skills.
# (Las de <3 chars ya caen por la longitud mínima del tokenizador.)
_STOPWORDS = frozenset(
    {
        "los",
        "las",
        "del",
        "una",
        "uno",
        "unos",
        "unas",
        "por",
        "para",
        "con",
        "sin",
        "como",
        "que",
        "este",
        "esta",
        "esto",
        "ese",
        "esa",
        "eso",
        "hay",
        "son",
        "sus",
        "pero",
        "mas",
        "más",
        "muy",
        "todo",
        "toda",
        "todos",
        "todas",
        "cuando",
        "donde",
        "cómo",
        "hacer",
        "hace",
        "haga",
        "quiero",
        "necesito",
        "puedes",
        "puede",
        "favor",
        "gracias",
        "entonces",
        "luego",
        "despues",
        "después",
        "sobre",
        "entre",
        "hasta",
        "desde",
        "the",
        "and",
        "for",
        "with",
        "this",
        "that",
        "from",
        "into",
        "are",
        "was",
        "were",
        "use",
        "using",
        "please",
        "what",
        "how",
        "why",
        "skill",
        "skills",
        "tlamati",
    }
)


def _tokenize(text: str) -> frozenset[str]:
    """Tokens de matching: lowercase, ≥3 chars, sin stopwords. Determinístico
    (frozenset) — resolve_relevant no puede variar entre llamadas iguales."""
    return frozenset(t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path  # SKILL.md
    category: str = ""
    # frontmatter status (C8 judge + Pieza A): "" | unverified | candidate | retired
    status: str = ""
    # T2 (handoff 11-dic): disable-model-invocation en frontmatter. True =
    # la skill SÍ aparece en el catálogo pero SOLO el humano puede invocarla;
    # el modelo no puede cargarla con skill_view ni por trigger ni por
    # auto-carga (resolve_relevant la excluye).
    disable_model_invocation: bool = False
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
    # T2: acepta "disable-model-invocation" (forma canónica hermes/CC) o
    # "disable_model_invocation"; bool YAML nativo o string "true"/"false".
    raw_dmi = fm.get("disable-model-invocation")
    if raw_dmi is None:
        raw_dmi = fm.get("disable_model_invocation")
    if isinstance(raw_dmi, str):
        raw_dmi = raw_dmi.strip().lower() == "true"
    return Skill(
        name=name,
        description=desc,
        path=skill_md,
        category=category,
        status=str(fm.get("status", "")).strip(),
        disable_model_invocation=bool(raw_dmi),
        provenance=prov if isinstance(prov, dict) else {},
        fm_extra={
            k: v
            for k, v in fm.items()
            if k not in ("name", "description", "status", "disable-model-invocation")
        },
    )


class SkillLibrary:
    """Scans skill roots (stable order), dedupes by name (first root wins)."""

    def __init__(self, roots: list[Path]) -> None:
        self.roots = roots
        self._skills: dict[str, Skill] = {}
        self.rescan()

    def rescan(self) -> None:
        skills: dict[str, Skill] = {}
        # Profundidades 1-4 bajo cada raíz: 1-2 = skills planas y por
        # categoría (hermes/usuario/proyecto); 3-4 = skills de dominios (C9,
        # handoff 11-dic): dominios/<dominio>/<workspace>/[tareas/]<skill>/.
        # Cada nivel con sorted() → orden determinístico (prefijo cacheable).
        patterns = (
            "*/SKILL.md",
            "*/*/SKILL.md",
            "*/*/*/SKILL.md",
            "*/*/*/*/SKILL.md",
        )
        for root in self.roots:
            if not root.is_dir():
                continue
            found: list[Path] = []
            for pat in patterns:
                found.extend(sorted(root.glob(pat)))
            for skill_md in found:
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

    def resolve_relevant(
        self,
        query: str,
        limit: int = 3,
        skip: Collection[str] | None = None,
    ) -> list[Skill]:
        """T1 (handoff 11-dic): auto-carga al arranque — el HARNESS decide.

        Tokeniza la query del usuario y puntúa cada skill por intersección de
        tokens con su nombre + descripción (los tokens del nombre pesan doble:
        si el prompt menciona la skill por su nombre, siempre gana). Sin NLP,
        sin embeddings, sin dependencias nuevas.

        Reglas:
        - Skills con ``disable_model_invocation`` quedan EXCLUIDAS (T2): la
          auto-carga es una invocación del harness en nombre del modelo.
        - ``skip``: nombres que ya entran por otra vía (skills del workspace
          activo, preload C6) — no duplicar cuerpos en el prefijo.
        - Score 0 = no relevante. Devuelve top-``limit`` ordenadas por
          (-score, categoría, nombre) — determinístico para una misma
          librería+query (prefijo cacheable byte-estable, regla research/03).
        """
        q_tokens = _tokenize(query)
        if not q_tokens:
            return []
        skipped = {n.lower() for n in skip} if skip else frozenset()
        scored: list[tuple[int, Skill]] = []
        for sk in self.catalog():
            if sk.disable_model_invocation:
                continue
            if sk.name.lower() in skipped:
                continue
            name_tokens = _tokenize(sk.name.replace("-", " "))
            desc_tokens = _tokenize(sk.description)
            score = 2 * len(q_tokens & name_tokens) + len(q_tokens & desc_tokens)
            if score > 0:
                scored.append((score, sk))
        scored.sort(key=lambda t: (-t[0], t[1].category, t[1].name))
        return [sk for _score, sk in scored[:limit]]

    def skills_without_triggers(self) -> list[str]:
        """T3 (handoff 11-dic): skills sin ``triggers:`` declarados — solo
        el catálogo (o la auto-carga T1) las puede descubrir. Orden de
        catálogo (determinístico). Import tardío: skill_triggers importa
        skills (ciclo)."""
        from tlamati.memory.skill_triggers import skill_triggers

        return [s.name for s in self.catalog() if not skill_triggers(s)]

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
            # T2: el humano ve cuáles son de invocación exclusiva del usuario.
            if s.disable_model_invocation:
                mark += " (solo usuario)"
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
        # T2: skill de invocación exclusiva del usuario. El modelo puede VERLA
        # en el catálogo (transparencia) pero NO cargarla: el arnés rechaza la
        # invocación automática y se lo dice al modelo sin ambigüedad. El
        # humano la carga pidiéndola explícitamente (flag --load-skill /
        # pedido directo que el arnés media en el TUI).
        if sk.disable_model_invocation:
            return (
                f"ERROR: la skill {sk.name!r} tiene disable-model-invocation: "
                "solo el usuario humano puede invocarla. Informa al usuario "
                "que existe y qué describe, y NO intentes cargarla de otra "
                "forma."
            )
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


def dominios_skill_root() -> Path:
    """C9 (handoff 11-dic): raíz de skills organizadas por dominio/workspace:
    ~/.local/share/tlamati/dominios/<dominio>/<workspace>/tareas/<skill>/SKILL.md.
    El scanner ya cubre hasta */*/SKILL.md bajo cada raíz, así que esta raíz
    aporta los niveles extra sin tocar el glob (pitfall #2 del handoff)."""
    return Path.home() / ".local" / "share" / "tlamati" / "dominios"


def builtin_skill_root() -> Path:
    """s28: skills empaquetadas con el arnés (raíz del paquete `tlamati/skills`).
    Viven en la instalación, ALWAYS-LAST: cualquier skill de proyecto/usuario/
    extra/hermes con el mismo nombre gana (first-root-wins). Son el último
    recurso del arnés (p.ej. `handoff`: reglas genéricas cuando el proyecto no
    define las suyas)."""
    return Path(__file__).resolve().parent.parent / "skills"


def default_skill_roots(cwd: Path, extra: list[Path] | None = None) -> list[Path]:
    """Project first (overrides), then user, then dominios (C9), then extra
    dirs, then hermes.

    E3d: ``~/.hermes/skills`` is appended ALWAYS-LAST whenever it exists
    (founder decision 19-nov, option A: zero commands — `tlamati` bare sees
    the hermes library). Last position means an explicit project/user/extra
    root still wins on name collisions (first root wins dedupe).

    s28: the BUILTIN package root now occupies the true last seat — the
    harness's own skills are the fallback, never the authority over anything
    the user wrote (hermes library included)."""
    roots = [
        cwd / ".tlamati" / "skills",
        Path.home() / ".local" / "share" / "tlamati" / "skills",
        dominios_skill_root(),
    ]
    if extra:
        roots.extend(extra)
    hermes = hermes_skill_root()
    if hermes.is_dir() and hermes not in roots:
        roots.append(hermes)
    roots.append(builtin_skill_root())
    return roots
