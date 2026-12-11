"""C9 — Dominios: selección explícita de dominio → workspace al iniciar.

Problema (handoff 11-dic, Parte 3): el catálogo de skills es plano y el
routing C6 (routing.md) solo matchea por texto de tarea. En proyectos con
ramas claras (ArchViz → recorrido 1P / VR / video / renders) el humano
quiere DECLARAR en qué rama trabaja y que el arnés cargue solo lo relevante.

Diseño:
- ``domains.yaml`` declara dominios y sus workspaces. Dos ubicaciones, el
  proyecto pisa/extiende al global:
  - ``~/.config/tlamati/domains.yaml``  (todos los proyectos)
  - ``.tlamati/domains.yaml``           (proyecto actual)
- Selección: menú interactivo al iniciar (TTY sin -p) o flags explícitos
  ``--domain``/``--workspace`` (headless/scripts). La selección explícita
  GANA sobre routing.md (handoff: "si ambos están presentes, el dominio gana").
- Efectos de la selección (wiring en cli.py / tui/app.py):
  1. bloque de contexto del workspace en el system prompt (context_file);
  2. las skills del workspace pasan al allowlist del catálogo + preload de
     destilados (mismo mecanismo C6 — estable por corrida, cache sagrada).

Regla de oro intacta: la selección es configuración de corrida (como
--workspace), así que el prefijo es byte-estable DENTRO de una corrida;
cambia entre corridas con distinta selección, y eso es aceptable
(pitfall #1 del handoff).

Fail-soft total (filosofía M8): yaml roto, archivo ausente o entrada
inválida nunca crashean el arranque — sin dominio = catálogo completo.
"""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


def domains_global_path() -> Path:
    """Función (no constante) para que los tests puedan monkeypatchear
    Path.home sin pisar un valor congelado a nivel de módulo."""
    return Path.home() / ".config" / "tlamati" / "domains.yaml"


DOMAINS_PROJECT = Path(".tlamati") / "domains.yaml"


def dominios_root() -> Path:
    """Raíz de la estructura de dominios (skills por rama + CONTEXTO.md)."""
    return Path.home() / ".local" / "share" / "tlamati" / "dominios"


@dataclass(frozen=True)
class DomainWorkspace:
    name: str
    description: str
    skills: tuple[str, ...]
    context_file: str = ""


@dataclass(frozen=True)
class Domain:
    name: str
    description: str
    workspaces: tuple[DomainWorkspace, ...]


@dataclass(frozen=True)
class DomainSelection:
    domain: Domain
    workspace: DomainWorkspace
    context_block: str  # contenido del context_file ("" si ausente)
    version: str  # sha256[:12] de la selección — estable por corrida


def _parse_workspaces(name: str, raw: Any) -> tuple[DomainWorkspace, ...] | None:
    if not isinstance(raw, dict):
        return None
    out: list[DomainWorkspace] = []
    for ws_name, ws in raw.items():
        if not isinstance(ws, dict):
            ws = {}
        skills_raw = ws.get("skills") or []
        if not isinstance(skills_raw, list):
            skills_raw = []
        out.append(
            DomainWorkspace(
                name=str(ws_name),
                description=str(ws.get("description", "")).strip(),
                skills=tuple(str(s).strip() for s in skills_raw if str(s).strip()),
                context_file=str(ws.get("context_file", "")).strip(),
            )
        )
    # orden de declaración preservado (dict YAML ≥3.7); el menú lo muestra así
    return tuple(out) if out else None


def _parse_file(path: Path) -> dict[str, Domain]:
    """Un domains.yaml → {nombre: Domain}. YAML inválido o estructura ajena
    = diccionario vacío (fail-soft: un yaml roto no brickeo el arranque)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}
    if not isinstance(data, dict):
        return {}
    domains_raw = data.get("domains")
    if not isinstance(domains_raw, dict):
        return {}
    out: dict[str, Domain] = {}
    for d_name, d_raw in domains_raw.items():
        if not isinstance(d_raw, dict):
            continue
        workspaces = _parse_workspaces(str(d_name), d_raw.get("workspaces"))
        if workspaces is None:
            continue  # dominio sin workspaces válidos: se ignora honestamente
        out[str(d_name)] = Domain(
            name=str(d_name),
            description=str(d_raw.get("description", "")).strip(),
            workspaces=workspaces,
        )
    return out


def load_domains(cwd: Path) -> tuple[Domain, ...]:
    """Merge global + proyecto: el dominio del proyecto PISA al global del
    mismo nombre (no merge fino de workspaces — la semántica de override es
    por dominio completo, predecible y fácil de razonar). Orden del tuple:
    global primero, proyecto después (sobrevivientes), ambos en orden de
    declaración → menú determinístico."""
    merged: dict[str, Domain] = {}
    order: list[str] = []
    for path in (domains_global_path(), cwd / DOMAINS_PROJECT):
        for name, dom in _parse_file(path).items():
            if name not in merged:
                order.append(name)
            merged[name] = dom  # proyecto pisa global
    return tuple(merged[n] for n in order)


def resolve_context_file(ws: DomainWorkspace) -> str:
    """Contenido del context_file, fail-soft ("" si no existe/legible).
    Se busca primero bajo la raíz de dominios (estructura canónica del
    handoff: ~/.local/share/tlamati/dominios/<...>/CONTEXTO.md) y luego
    relativo al cwd (proyecto que trae su propio contexto)."""
    if not ws.context_file:
        return ""
    for base in (dominios_root(), Path.cwd()):
        candidate = base / ws.context_file
        try:
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
    return ""


def _select(
    domain: Domain, ws_name: str, context_block: str | None = None
) -> DomainSelection | None:
    ws = next((w for w in domain.workspaces if w.name == ws_name), None)
    if ws is None:
        return None
    block = resolve_context_file(ws) if context_block is None else context_block
    version_src = f"{domain.name}/{ws.name}|{ws.skills}|{block}"
    return DomainSelection(
        domain=domain,
        workspace=ws,
        context_block=block,
        version=hashlib.sha256(version_src.encode("utf-8")).hexdigest()[:12],
    )


def resolve_explicit(
    domains: tuple[Domain, ...], domain_name: str, workspace_name: str
) -> DomainSelection | None:
    """Selección por flags (--domain/--workspace). None si no existe la
    combinación (el llamador avisa al humano; nunca crash)."""
    dom = next((d for d in domains if d.name == domain_name), None)
    if dom is None:
        return None
    return _select(dom, workspace_name)


def interactive_select(
    domains: tuple[Domain, ...],
    *,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] | None = None,
) -> DomainSelection | None:
    """Menú dominio → workspace sobre la terminal real (stderr para no tocar
    stdout, que en --json es exclusivo del stream). Cualquier entrada rara,
    EOF o Ctrl-C = None (sin dominio; el arranque sigue con catálogo
    completo). ``input_fn``/``print_fn`` inyectables para tests sin TTY."""
    emit = print_fn if print_fn is not None else (lambda s: print(s, file=sys.stderr))
    if not domains:
        return None

    def _pick(options: list[tuple[str, str]], title: str) -> int | None:
        emit(title)
        for i, (name, desc) in enumerate(options, start=1):
            suffix = f" — {desc}" if desc else ""
            emit(f"  [{i}] {name}{suffix}")
        emit("  [0] Sin dominio (catálogo completo)")
        try:
            raw = input_fn("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        if raw in ("", "0"):
            return None
        if not raw.isdigit():
            return None
        idx = int(raw)
        if not 1 <= idx <= len(options):
            return None
        return idx - 1

    dom_idx = _pick(
        [(d.name, d.description) for d in domains], "¿En qué dominio trabajas hoy?"
    )
    if dom_idx is None:
        return None
    dom = domains[dom_idx]
    ws_idx = _pick(
        [(w.name, w.description) for w in dom.workspaces],
        f"Workspace dentro de {dom.name}:",
    )
    if ws_idx is None:
        return None
    return _select(dom, dom.workspaces[ws_idx].name)


def render_for_prompt(sel: DomainSelection) -> str:
    """Bloque inyectado al system prompt tras la selección. Estable por
    corrida (misma selección = mismos bytes)."""
    lines = [
        "\n\n# DOMINIO ACTIVO (C9)",
        f"Dominio: {sel.domain.name}"
        + (f" — {sel.domain.description}" if sel.domain.description else ""),
        f"Workspace: {sel.workspace.name}"
        + (f" — {sel.workspace.description}" if sel.workspace.description else ""),
    ]
    if sel.workspace.skills:
        lines.append(
            "Skills del workspace (ya en el allowlist): "
            + ", ".join(sel.workspace.skills)
        )
    else:
        lines.append(
            "Skills del workspace: (ninguna cableada — catálogo según "
            "routing/auto-carga)"
        )
    if sel.context_block:
        lines.append("")
        lines.append(sel.context_block)
    return "\n".join(lines)
