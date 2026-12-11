"""SkillTrigger — inyección forzada por gatillo de destilados de skills (08-dic).

Causa raíz (auditoría dogfood ryders 08-dic, pedido explícito del fundador):
las skills SÍ se catalogan en el prefijo (C3: nombre+descripción), pero el
CUERPO depende de que el modelo llame skill_view voluntariamente. Qwen no lo
hace (26 skill_view en 57 sesiones; sesiones de 400 turnos con 0). Resultado
medido: las mismas trampas MCP se re-pagan en 6+ sesiones distintas aunque la
firma correcta esté escrita en la skill — el conocimiento destilado crece, el
ACCESO al conocimiento no. "Que siempre que vaya a realizar una tarea no tenga
que hacerla para darse cuenta que no la sabe hacer... resulta que ya tenía el
skill para hacerla."

Fix (donor: context/late_instructions.py, NIVEL 1a): inyección forzada por
gatillo, NO voluntaria. Al ejecutar un tool cuyo nombre o args contienen un
trigger de una skill no cargada aún en la sesión, se inyecta el DESTILADO de
esa skill como recordatorio adjunto al tool result — mensaje NUEVO en la
conversación, el prefijo cacheable NO se toca (STABILITY.md: byte-estable).

Reglas:
- ``triggers:`` vive en el frontmatter del SKILL.md (lista de keywords;
  substring case-insensitive contra tool_name + args serializados).
- Destilado: bloque ``<!-- destilado --> … <!-- /destilado -->`` del cuerpo;
  fallback honesto = primeras líneas tras el frontmatter. Cap ≤ DESTILADO_MAX.
- Dedup por (skill, versión sha256[:12]) por corrida — una vez por sesión; si
  el SKILL.md cambia, la versión cambia y se re-inyecta (mismo contrato que
  LateInstructions).
- skill_view(name) marca la skill como CARGADA: el modelo ya tiene el cuerpo
  completo, inyectar el destilado después sería ruido.
- El recordatorio SUGIERE la carga completa ("skill_view(name)"), nunca la
  fuerza: lo vital ya está en contexto; el modelo decide profundizar.
- Advisory total: cualquier error → None (nunca romper el loop por un
  recordatorio — filosofía M8, igual que late_instructions).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from tlamati.memory.skills import Skill, SkillLibrary

# Tamaño objetivo del destilado inyectado (handoff §2: ≤2KB).
DESTILADO_MAX = 2048

# Líneas del fallback (cuerpo sin bloque destilado): las primeras tras el
# frontmatter, truncadas al cap.
_FALLBACK_LINES = 40

_DESTILADO_RE = re.compile(
    r"<!--\s*destilado\s*-->\n?(.*?)\n?<!--\s*/destilado\s*-->", re.DOTALL
)
_FRONTMATTER_RE = re.compile(r"^---\s*\n.*?\n---\s*\n?", re.DOTALL)


@dataclass(frozen=True)
class TriggerSpec:
    """Una skill con triggers declarados, lista para el matcher."""

    name: str
    triggers: tuple[str, ...]
    version: str  # sha256[:12] del SKILL.md (dedup por contenido)
    destilado: str  # texto a inyectar (ya capado)
    status: str = ""  # frontmatter status ("" | unverified | candidate | retired)
    source_session: str = ""  # provenance.source_session (puente de auditoría)


# Pieza A (handoff 09-dic): advisory de honestidad para skills destiladas de
# auto-reporte. Viaja en el tool result / mensaje nuevo — prefijo intacto.
UNVERIFIED_ADVISORY = (
    "[skill unverified — destilada de auto-reporte, NO validada por humano; "
    "verifica en el motor antes de confiar]\n"
)

# Pieza B: lista chica y honesta de rechazo humano (NO inventar NLP — handoff).
# Falsos positivos = advisory de más (inofensivo); falsos negativos = status quo.
REJECTION_PHRASES: tuple[str, ...] = (
    "sigue mal",
    "sigue roto",
    "sigue rota",
    "no funcionó",
    "no funciono",
    "no hizo nada",
    "está mal",
    "esta mal",
    "quedó mal",
    "quedo mal",
    "no lo arreglaste",
    "no lo hiciste",
    "still broken",
    "still wrong",
    "didn't work",
    "did not work",
    "did nothing",
)


def has_rejection(text_lower: str) -> bool:
    """¿El mensaje (ya en minúsculas) contiene una frase de rechazo humano?"""
    return any(p in text_lower for p in REJECTION_PHRASES)


def _skill_version(skill: Skill) -> str:
    try:
        raw = skill.path.read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(raw).hexdigest()[:12]


def skill_triggers(skill: Skill) -> tuple[str, ...]:
    """Triggers declarados en el frontmatter (``triggers: [...]``).

    parse_skill ya preserva las claves extra en fm_extra. Lista inválida o
    ausente = skill silenciosa (nunca crash del catálogo)."""
    raw = skill.fm_extra.get("triggers")
    if raw is None:
        return ()
    if isinstance(raw, str):
        raw = [p.strip() for p in raw.split(",")]
    if not isinstance(raw, (list, tuple)):
        return ()
    out = []
    for item in raw:
        s = str(item).strip()
        if s:
            out.append(s)
    return tuple(out)


def distill(skill: Skill) -> str:
    """Destilado de la skill: bloque marcado, o fallback = primeras líneas.

    El bloque ``<!-- destilado -->`` es la vía preferida (el autor decide qué
    es vital). Sin bloque, fallback honesto: las primeras _FALLBACK_LINES del
    cuerpo tras el frontmatter. Siempre capado a DESTILADO_MAX con marcador
    de truncamiento honesto (regla M1)."""
    try:
        text = skill.path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = _DESTILADO_RE.search(text)
    if m is not None:
        body = m.group(1).strip()
    else:
        body = _FRONTMATTER_RE.sub("", text, count=1).strip()
        body = "\n".join(body.splitlines()[:_FALLBACK_LINES])
    if len(body) > DESTILADO_MAX:
        body = body[:DESTILADO_MAX].rstrip() + "\n… [destilado truncado]"
    return body


class SkillTriggerInjector:
    """Matcher de triggers + dedup por corrida. Uno por run, se pasa al
    Registry (mismo slot y momento que LateInstructions)."""

    def __init__(self, library: SkillLibrary | None) -> None:
        self._library = library
        self._injected: set[tuple[str, str]] = set()  # (name, version)
        self._user_injected: set[tuple[str, str]] = set()  # (name, "reopen")
        self._specs: list[TriggerSpec] | None = None  # caché perezosa

    # ---------------------------------------------------------------- API
    def preload(self, names: list[str] | tuple[str, ...]) -> str:
        """C6+: skills cableadas al workspace activo se AUTO-INYECTAN al
        arranque (cuerpo destilado), no solo filtran el catálogo. Devuelve el
        bloque para el prefijo (estable por corrida — cache sagrada intacta) y
        marca las skills como ya vistas (el trigger no las repite)."""
        if self._library is None or not names:
            return ""
        blocks: list[str] = []
        for name in names:
            sk = self._library.get(name)
            if sk is None:
                continue
            if sk.disable_model_invocation:
                continue  # T2: ni el workspace puede forzar una skill del humano
            d = distill(sk)
            if not d:
                continue
            self._injected.add((sk.name, _skill_version(sk)))
            blocks.append(f"## Skill auto-cargada (workspace): {sk.name}\n{d}")
        if not blocks:
            return ""
        return (
            "\n\n# SKILLS AUTO-CARGADAS (destilados del workspace activo)\n"
            + "\n\n".join(blocks)
        )

    def mark_loaded(self, name: str) -> None:
        """El modelo cargó la skill completa (skill_view) → no re-inyectar."""
        if self._library is None:
            return
        sk = self._library.get(name)
        if sk is not None:
            self._injected.add((sk.name, _skill_version(sk)))

    def maybe_inject(self, tool_name: str, args: dict[str, Any]) -> str | None:
        """Recordatorio a adjuntar al tool result, o None (silencio).

        El Registry lo llama TRAS ejecutar el tool. Nunca lanza: cualquier
        error → None honesto (advisory no rompe la corrida)."""
        if self._library is None:
            return None
        try:
            if tool_name == "skill_view":
                self.mark_loaded(str(args.get("name", "")))
                return None
            specs = self._build_specs()
            if not specs:
                return None
            haystack = self._haystack(tool_name, args)
            parts: list[str] = []
            for spec in specs:
                if (spec.name, spec.version) in self._injected:
                    continue
                hit = next((t for t in spec.triggers if t.lower() in haystack), None)
                if hit is None:
                    continue
                self._injected.add((spec.name, spec.version))
                if not spec.destilado:
                    continue  # skill sin destilado legible: silencio honesto
                advisory = (
                    UNVERIFIED_ADVISORY if spec.status == "unverified" else ""
                )
                parts.append(
                    "\n\n[system-reminder — SKILL DETONADA] Esta operación toca "
                    f"{hit!r}: existe la skill {spec.name!r} con conocimiento "
                    "medido para esta tarea. "
                    + advisory
                    + "Destilado (cuerpo completo con "
                    f"skill_view(name=\"{spec.name}\")):\n{spec.destilado}"
                )
            return "".join(parts) if parts else None
        except Exception:
            return None  # advisory: jamás romper el loop por un recordatorio

    def scan_user_message(self, text: str) -> str | None:
        """Pieza B (handoff 09-dic): los nombres que el humano pega desde el
        motor (actors, refPaths /Game/...) llegan en el PROMPT, no en args de
        tool → maybe_inject no los ve. Este scan corre sobre el mensaje del
        usuario con el MISMO matcher de triggers, y añade la señal de
        RECHAZO HUMANO: si el mensaje rechaza ("sigue mal", …) y la skill
        gatillada es unverified, el advisory es FUERTE: re-abrir la skill
        original con patch/edit, NO crear una paralela.

        Advisory puro: nunca lanza, nunca muta el prefijo (se entrega como
        mensaje nuevo en la conversación, igual que late_instructions)."""
        if self._library is None or not text:
            return None
        try:
            specs = self._build_specs()
            if not specs:
                return None
            low = text.lower()
            rejected = has_rejection(low)
            parts: list[str] = []
            for spec in specs:
                hit = next((t for t in spec.triggers if t.lower() in low), None)
                if hit is None:
                    continue
                if rejected and spec.status == "unverified":
                    if (spec.name, "reopen") in self._user_injected:
                        continue
                    self._user_injected.add((spec.name, "reopen"))
                    src = (
                        f" (sesión original: {spec.source_session} — auditable"
                        " en sessions.db)"
                        if spec.source_session
                        else ""
                    )
                    parts.append(
                        "\n\n[RECHAZO HUMANO sobre skill "
                        f"{spec.name!r} (unverified){src}: la solución que "
                        "destiló NO funcionó en el motor. REGLA: NO crees una "
                        "skill nueva para esto — tu tarea al cerrar es "
                        "skill_manage action=patch/edit sobre "
                        f"{spec.name!r} con la corrección del experto (p.ej. "
                        "borrar actor + re-importar + meshes/texturas), y "
                        "dejar status: unverified hasta validación humana. "
                        "Destilado de la skill culpable:\n" + spec.destilado
                    )
                else:
                    if (spec.name, spec.version) in self._injected:
                        continue
                    self._injected.add((spec.name, spec.version))
                    if not spec.destilado:
                        continue
                    advisory = (
                        UNVERIFIED_ADVISORY if spec.status == "unverified" else ""
                    )
                    parts.append(
                        "\n\n[system-reminder — SKILL DETONADA por mensaje del "
                        f"usuario] El humano menciona {hit!r}: existe la skill "
                        f"{spec.name!r} para este dominio. "
                        + advisory
                        + "Destilado (cuerpo completo con "
                        f"skill_view(name=\"{spec.name}\")):\n{spec.destilado}"
                    )
            return "".join(parts) if parts else None
        except Exception:
            return None  # advisory: jamás romper el loop

    # ------------------------------------------------------------- interno
    def _build_specs(self) -> list[TriggerSpec]:
        """Snapshot perezoso de la librería (la librería no muta en corrida;
        C7 authoring escribe en disco pero el rescan es explícito).

        T2 (handoff 11-dic): las skills con disable-model-invocation quedan
        FUERA del matcher — un trigger jamás puede disparar una skill que el
        humano reservó para sí (el destilado no se inyecta ni por tool ni por
        mensaje de usuario)."""
        if self._specs is None:
            specs: list[TriggerSpec] = []
            assert self._library is not None
            for sk in self._library.catalog():
                if sk.disable_model_invocation:
                    continue  # T2: invocación exclusiva del humano
                triggers = skill_triggers(sk)
                if not triggers:
                    continue  # skill sin triggers = silencio (nunca detona)
                specs.append(
                    TriggerSpec(
                        name=sk.name,
                        triggers=triggers,
                        version=_skill_version(sk),
                        destilado=distill(sk),
                        status=sk.status,
                        source_session=str(
                            sk.provenance.get("source_session") or ""
                        ),
                    )
                )
            self._specs = specs
        return self._specs

    @staticmethod
    def _haystack(tool_name: str, args: dict[str, Any]) -> str:
        try:
            serialized = json.dumps(args, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            serialized = str(args)
        return (tool_name + " " + serialized).lower()
