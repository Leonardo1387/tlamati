"""C2 — Durable memory: MEMORY.md + USER.md with HARD CAPS.

Design (GUIA C2 destilada, sources inline):
- Two fixed files per scope, donor: Claude Code memory subsystem (research/05
  §2): MEMORY.md (durable facts/notes) + USER.md (who the user is).
- HARD CAPS (donor: CC events tengu_team_mem_sync_* + team_mem_entries_capped
  → entries are capped): max entries, max lines, max chars per file. When an
  add would overflow, it is REJECTED with honest stats so the agent must
  CONSOLIDATE (replace/remove) instead of accumulating — the same pressure
  model hermes uses.
- Scopes v1: ``user`` (~/.local/share/tlamati/memory/) + ``project``
  (<cwd>/.tlamati/memory/). CC has 4 scopes; the other 2 are v2 (GUIA C2).
- Entries are single-paragraph bullets separated by blank lines. An entry is
  identified for replace/remove by a unique substring (old_text), like the
  hermes memory tool the founder already knows.
- Seed rules (donor: CC Osmani ratchet, research/05 §1) are part of the file
  header, not entries: absolute paths, no recap, no emojis.

Files are the source of truth (plain markdown, user-editable, git-friendly).
No database: memory must survive tool migrations and be readable by a human.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, replace
from pathlib import Path

from tlamati.memory.meta import MemoryMeta

# Hard caps (donor: CC entries-capped sync events). Generous but finite:
# the goal is consolidation pressure, not a shoebox.
MAX_ENTRIES = 100
MAX_CHARS = 24_000
MAX_ENTRY_CHARS = 2_000

HEADER_MEMORY = (
    "# MEMORY — hechos durables del proyecto (límites: "
    f"{MAX_ENTRIES} entradas / {MAX_CHARS} chars)\n"
    "<!-- Reglas (semilla Osmani, research/05): rutas absolutas, sin "
    "recapitulación, sin emojis. Si está lleno: consolida (replace/remove) "
    "en el mismo batch. Guarda hechos NUEVOS y durables (nombres de proyecto, "
    "decisiones, constraints) cuando aparezcan — NO guardes progreso de tarea "
    "ni nada que caduque en días. Escríbelos declarativos ('el proyecto X usa "
    "Y'), nunca imperativos. -->\n"
)
HEADER_USER = (
    "# USER — quién es el usuario (límites: "
    f"{MAX_ENTRIES} entradas / {MAX_CHARS} chars)\n"
    "<!-- Preferencias, correcciones, estilo. Cuando el usuario corrija o "
    "declare una preferencia, guárdala aquí en el mismo turno. Consolidar al "
    "llenarse. -->\n"
)

# F1 (dogfood 10-dic sesión-4e75c802): los HECHOS RESUELTOS morían en la
# compactación — medido: el fix del 'mar turquesa' sobrevivía al resumen #1 y
# se evaporaba en 13 de 14 resúmenes, y el agente reabría la deuda tras cada
# frontera de compactación. STICKY.md es el archivo de hechos CERRADOS que el
# Compactor re-inyecta LITERAL en cada compactación (nunca parafraseados por
# el summarizer). Límites propios: pocos hechos, pero cada uno es oro pagado.
MAX_STICKY_ENTRIES = 60
MAX_STICKY_CHARS = 12_000

HEADER_STICKY = (
    "# STICKY — hechos RESUELTOS/CERRADOS que sobreviven toda compactación "
    f"(límites: {MAX_STICKY_ENTRIES} entradas / {MAX_STICKY_CHARS} chars)\n"
    "<!-- Regla F1: cuando cierres/verifiques una deuda (fix aplicado y juez VERDE), "
    "escríbela aquí EN EL MISMO TURNO con su evidencia mínima (asset/actor, qué se "
    "hizo, juez). La compactación re-inyecta este bloque literal: lo que está aquí "
    "NUNCA se re-abre ni se re-diagnostica. Entradas declarativas, con nombre exacto "
    "de asset. -->\n"
)

ENTRY_SEP = "\n\n"


@dataclass(frozen=True)
class MemoryStats:
    entries: int
    chars: int
    max_entries: int = MAX_ENTRIES
    max_chars: int = MAX_CHARS

    def human(self) -> str:
        return f"{self.entries}/{self.max_entries} entradas, {self.chars}/{self.max_chars} chars"


@dataclass(frozen=True)
class MemoryFile:
    """One parsed memory file: header + entries.

    F1: los caps máximos viajan con el archivo (STICKY.md tiene límites
    propios, más chicos — su valor es la densidad de hechos cerrados, no el
    volumen). Defaults = los caps históricos de MEMORY/USER."""

    path: Path
    header: str
    entries: tuple[str, ...]
    max_entries: int = MAX_ENTRIES
    max_chars: int = MAX_CHARS

    @property
    def stats(self) -> MemoryStats:
        body = ENTRY_SEP.join(self.entries)
        return MemoryStats(
            entries=len(self.entries),
            chars=len(body),
            max_entries=self.max_entries,
            max_chars=self.max_chars,
        )

    def render(self) -> str:
        if not self.entries:
            return self.header
        return self.header + "\n" + ENTRY_SEP.join(self.entries) + "\n"


class MemoryError(ValueError):
    """Honest rejection (cap overflow, entry not found, ambiguous old_text)."""


def _parse(path: Path, default_header: str) -> MemoryFile:
    if not path.is_file():
        return MemoryFile(path=path, header=default_header, entries=())
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    header_lines: list[str] = []
    body_start = 0
    for i, line in enumerate(lines):
        if line.startswith("# ") or line.startswith("<!--") or (not line.strip() and i == 0):
            header_lines.append(line)
            body_start = i + 1
        else:
            break
    header = "\n".join(header_lines) if header_lines else default_header
    body = "\n".join(lines[body_start:]).strip()
    entries = tuple(e.strip() for e in body.split(ENTRY_SEP) if e.strip()) if body else ()
    return MemoryFile(path=path, header=header, entries=entries)


class MemoryStore:
    """Two files per scope, cap-enforced, atomic batches.

    M8a: `meta` opcional (MemoryMeta sidecar). Default None = conducta
    anterior byte-idéntica. Si se pasa, apply_batch registra nacimiento/uso
    tras cada escritura exitosa — y un fallo del sidecar NUNCA aborta el
    batch (la memoria manda; el sidecar es derivado y reconstruible)."""

    def __init__(self, dir_path: str | Path, meta: MemoryMeta | None = None) -> None:
        self.dir = Path(dir_path)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.memory_path = self.dir / "MEMORY.md"
        self.user_path = self.dir / "USER.md"
        self.sticky_path = self.dir / "STICKY.md"
        self.meta = meta

    def load(self, target: str) -> MemoryFile:
        # F1: los caps se estampan AQUÍ desde las constantes del módulo (no
        # desde defaults del dataclass, que se congelan al import) — así un
        # monkeypatch de los caps sigue siendo honored y apply_batch/stats
        # leen UNA sola fuente: el MemoryFile.
        if target == "memory":
            mf = _parse(self.memory_path, HEADER_MEMORY)
            return replace(mf, max_entries=MAX_ENTRIES, max_chars=MAX_CHARS)
        if target == "user":
            mf = _parse(self.user_path, HEADER_USER)
            return replace(mf, max_entries=MAX_ENTRIES, max_chars=MAX_CHARS)
        if target == "sticky":
            # STICKY.md: caps propios (más chicos).
            mf = _parse(self.sticky_path, HEADER_STICKY)
            return replace(mf, max_entries=MAX_STICKY_ENTRIES, max_chars=MAX_STICKY_CHARS)
        raise MemoryError(f"target inválido: {target!r} (usa 'memory', 'user' o 'sticky')")

    def _write(self, mf: MemoryFile) -> None:
        tmp = mf.path.with_suffix(".md.tmp")
        tmp.write_text(mf.render(), encoding="utf-8")
        tmp.replace(mf.path)  # atomic on POSIX

    def apply_batch(self, target: str, operations: list[dict[str, str]]) -> MemoryStats:
        """Apply add/replace/remove ATOMICALLY: validate everything against the
        projected state, then write once. Any failure → MemoryError, file
        untouched (donor: hermes memory batch semantics the founder knows)."""
        if not operations:
            raise MemoryError("batch vacío")
        mf = self.load(target)
        entries = list(mf.entries)
        # F1: los caps viven en el MemoryFile (load ya resolvió el scope —
        # STICKY.md trae límites propios más chicos). Una sola fuente.
        max_entries, max_chars = mf.max_entries, mf.max_chars
        sidecar_ops: list[tuple[str, str, str | None]] = []  # (action, content, old_entry)
        for i, op in enumerate(operations):
            action = op.get("action", "")
            content = (op.get("content") or "").strip()
            old_text = (op.get("old_text") or "").strip()
            if action == "add":
                if not content:
                    raise MemoryError(f"op[{i}]: add sin content")
                if len(content) > MAX_ENTRY_CHARS:
                    raise MemoryError(
                        f"op[{i}]: entrada demasiado larga ({len(content)} > {MAX_ENTRY_CHARS})"
                    )
                entries.append(content)
                sidecar_ops.append(("add", content, None))
            elif action in ("replace", "remove"):
                if not old_text:
                    raise MemoryError(f"op[{i}]: {action} sin old_text")
                matches = [j for j, e in enumerate(entries) if old_text in e]
                if not matches:
                    # T6: candidato más cercano (ratio ≥0.6) en vez de fallo
                    # seco — el modelo transcribe de memoria y se equivoca en
                    # una palabra; la sugerencia le ahorra un memory_list.
                    # La semántica atómica del batch NO cambia: sigue siendo
                    # MemoryError, el archivo queda intacto.
                    close = difflib.get_close_matches(old_text, entries, n=1, cutoff=0.6)
                    hint = (
                        f"; entrada más parecida: {close[0][:120]!r} — corrige old_text"
                        if close
                        else ""
                    )
                    raise MemoryError(f"op[{i}]: old_text no encontrado: {old_text[:60]!r}{hint}")
                if len(matches) > 1:
                    raise MemoryError(
                        f"op[{i}]: old_text ambiguo ({len(matches)} entradas); sé más específico"
                    )
                old_entry = entries[matches[0]]
                if action == "replace":
                    if not content:
                        raise MemoryError(f"op[{i}]: replace sin content")
                    if len(content) > MAX_ENTRY_CHARS:
                        raise MemoryError(f"op[{i}]: entrada demasiado larga")
                    entries[matches[0]] = content
                    sidecar_ops.append(("replace", content, old_entry))
                else:
                    del entries[matches[0]]
                    sidecar_ops.append(("remove", "", old_entry))
            else:
                raise MemoryError(f"op[{i}]: acción inválida {action!r} (add|replace|remove)")

        # Caps are checked on the FINAL projected state (batch can free room
        # and add in one call — the whole point of atomic consolidation).
        body_chars = len(ENTRY_SEP.join(entries))
        if len(entries) > max_entries:
            raise MemoryError(
                f"el batch deja {len(entries)} entradas (máx {max_entries}); "
                "consolida con replace/remove"
            )
        if body_chars > max_chars:
            raise MemoryError(f"el batch deja {body_chars} chars (máx {max_chars}); consolida")
        new_mf = MemoryFile(
            path=mf.path,
            header=mf.header,
            entries=tuple(entries),
            max_entries=mf.max_entries,
            max_chars=mf.max_chars,
        )
        self._write(new_mf)
        self._update_meta(sidecar_ops)
        return new_mf.stats

    def _update_meta(self, sidecar_ops: list[tuple[str, str, str | None]]) -> None:
        """M8a: sidecar tras escritura exitosa. FAIL-SOFT total: cualquier
        fallo del sidecar se traga (la memoria manda; .meta.json es derivado
        y reconstruible — invariante M8a)."""
        if self.meta is None or not sidecar_ops:
            return
        try:
            for action, content, old_entry in sidecar_ops:
                if action == "add":
                    self.meta.touch(content)
                elif action == "replace":
                    if old_entry is not None:
                        self.meta.forget(old_entry)
                    self.meta.touch(content)
                elif action == "remove" and old_entry is not None:
                    self.meta.forget(old_entry)
            self.meta.save()
        except Exception:
            pass

    def render_for_prompt(self) -> str:
        """Both files as ONE stable text block for the cacheable prefix.

        Prefix stability (donor: CC attribution-header trick, research/05):
        the block changes ONLY when memory changes — never per-turn metadata.
        """
        parts: list[str] = []
        for target in ("memory", "user"):
            mf = self.load(target)
            if mf.entries:
                parts.append(mf.render().rstrip())
        return "\n\n".join(parts)

    def touch_marker(self) -> str:
        """Content hash-lite for prefix versioning (C4 will use the same idea)."""
        rendered = self.render_for_prompt()
        return f"{len(rendered)}-{sum(ord(c) for c in rendered[:200])}"

    def sticky_block(self) -> str:
        """F1: los hechos cerrados como UN bloque literal para re-inyección.

        El Compactor lo añade a cada resumen/marker de compactación. Es texto
        LITERAL del archivo (nunca parafraseado por el summarizer): la lección
        medida del 10-dic fue que los resúmenes del modelo evaporan los
        'ya resuelto' — el bloque sticky los hace indestructibles. Vacío si no
        hay entradas (la compactación no gana ruido)."""
        mf = self.load("sticky")
        if not mf.entries:
            return ""
        body = "\n- ".join(mf.entries)
        return f"\n\n# HECHOS RESUELTOS (STICKY — NO re-abrir ni re-diagnosticar)\n- {body}"


def default_memory_dir() -> Path:
    return Path.home() / ".local" / "share" / "tlamati" / "memory"


def project_memory_dir(cwd: Path) -> Path:
    return cwd / ".tlamati" / "memory"


def seed_if_empty(store: MemoryStore) -> None:
    """Create the three files with their headers if absent (first run)."""
    targets = (
        ("memory", HEADER_MEMORY),
        ("user", HEADER_USER),
        ("sticky", HEADER_STICKY),
    )
    for target, _ in targets:
        mf = store.load(target)
        if not mf.path.is_file():
            store._write(
                MemoryFile(
                    path=mf.path,
                    header=mf.header,
                    entries=(),
                    max_entries=mf.max_entries,
                    max_chars=mf.max_chars,
                )
            )
