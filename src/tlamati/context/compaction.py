"""A6 — Context compaction: M2 microcompaction + cheap-model summary.

Token-saving map (research/04, 5 layers, cheapest first): truncate at the
spout (M1, tools/builtin) → MICROCOMPACT (M2, this module) → budget check
(context/budget.py) → SUMMARY with a cheap model (this module) → fresh window
(last resort, honest marker).

GOLDEN RULE ("caching is sacred", PRD invariant #1): compaction rebuilds the
history SUFFIX only. The cacheable prefix — system prompt, tools, and the
anchored head of the conversation — is NEVER mutated. On Anthropic the cache
breakpoints live on the last system block + last tool, so every edit here
happens behind them; on prefix-caching gateways (OpenRouter) the head anchor
keeps the earliest messages byte-stable.

M2 microcompaction (donor: qwen-code microcompact.ts, Apache-2.0):
- Only RE-FETCHABLE tool outputs are cleared (COMPACTABLE_TOOLS whitelist).
  PITFALL from the donor (their issue #4239): any new file-touching tool MUST
  be added to the whitelist or its output gets blanked without eviction
  report — so the eviction sets ToolResult.microcompacted=True permanently.
- Placeholder + anti-collision: a result is "already cleared" ONLY on exact
  match of the placeholder constant; user text that merely starts with the
  prefix is never misclassified.
- Errors are never cleared (small, and they carry lessons).
- Recent tool outputs are retained (donor: codex compact_retained_tool_outputs
  — retain_across_windows): the last ``retain_recent`` messages are untouchable.

Summary compaction: middle of the history (between head anchor and recent
window) is rendered to text and summarized by a CHEAP model with a fallback
chain. If every model in the chain fails, we degrade to a budget-compaction
window drop (donor: codex compact_token_budget.rs — sometimes a fresh window
is cheaper than summarizing) with an HONEST marker, never a silent loss.

WINDOW RESET (reset-ventana 12-dic, handoff HANDOFF_RESET_VENTANA): when the
summary SUCCEEDS, the next window is rebuilt to ANCHOR + marker + the last
``reset_recent`` messages (clean boundary: a cut never orphans tool results
from the assistant call that produced them). Before the reset, a 271-turn
session died with budget_exceeded because retain_recent=50 kept 50 untouchable
messages in every compaction: the middle ran out to summarize and the
untouchable tail filled the window (the TUI showed 102000→102000). The reset
only applies on summary success; the failure path (emergency dump + honest
window drop) is untouched.

SAFETY NET (FASE 3): after a successful reset, if the budget is STILL
exceeded (a monster tool result INSIDE the retained tail), the tool results
in the tail are truncated to a char cap with a loud marker — the loop must
never die with budget_exceeded because of one giant result.

EMERGENCY DUMP (10-dic, incidente real: sesión Ryders perdió el hilo porque
la cadena de resumen falló y el descarte no dejó copia): antes de descartar
el rango medio SIN resumen, su contenido completo se vuelca a un archivo en
disco (``dump_dir``; default el cwd del momento) y el marker le dice al
agente exactamente dónde leerlo. El hilo sobrevive aunque el modelo muera.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol, runtime_checkable

from tlamati.context.budget import Budget
from tlamati.core.messages import Message, MessageEnd, TextDelta, ToolResult, Usage
from tlamati.providers.base import Provider, ProviderError, ToolSpec

# Donor constant (qwen MICROCOMPACT_CLEARED_MESSAGE). Model-facing; English on
# purpose so it reads as system vocabulary, not user text.
CLEARED_PLACEHOLDER = "[Old tool result content cleared]"

# Tools whose output can be re-obtained by calling the tool again. tools/builtin
# today; Fase B registry must keep this list in sync (donor pitfall #4239).
DEFAULT_COMPACTABLE_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "write_file",
        "terminal",
        "grep",
        "glob",
        "web_fetch",
        "search_memory",
        "skill_view",  # C3: re-fetchable from disk (GUIA C3 destilada)
        "skill_list",
    }
)

SUMMARY_SYSTEM = (
    "Eres el mecanismo de handoff de contexto de un agente de terminal. El "
    "agente que lee tu handoff NO tiene acceso a la conversación cruda: debe "
    "continuar el trabajo SOLO con tu texto. Genera un HANDOFF con estas "
    "secciones EXACTAS, en este orden:\n"
    "1. OBJETIVO GENERAL: qué se está construyendo, para qué cliente/"
    "proyecto, fase actual.\n"
    "2. ESTADO: qué quedó HECHO y VERIFICADO (rutas, comandos, resultados) "
    "y qué quedó ABIERTO.\n"
    "3. DATOS DUROS: medidas, números, nombres de assets/archivos, rutas "
    "exactas, IDs de sesión, valores de config — LITERALES, NUNCA "
    "parafraseados (parafrasear una medida la destruye).\n"
    "4. HIPÓTESIS REFUTADAS: qué se intentó y NO funcionó, y por qué (el "
    "agente no debe repetir esos caminos).\n"
    "5. REGLAS VIGENTES: instrucciones del usuario dadas a mitad de corrida "
    "(tono, restricciones, aprobaciones amplias) que siguen aplicando.\n"
    "6. SIGUIENTE ACCIÓN CONCRETA: el próximo comando o archivo exacto a "
    "editar.\n"
    "7. SKILLS ACTIVAS: qué skills están cargadas y por qué.\n"
    "Sé denso y factual; sin saludos ni relleno. Extensión objetivo: "
    "1500-2000 palabras; prioriza conservar los puntos 3 y 4 aunque "
    "recortes los demás. Si un dato no lo sabes, omítelo; NUNCA lo "
    "inventes. Los números y rutas deben ser COPIADOS literalmente de la "
    "transcripción."
)


@dataclass(frozen=True)
class CompactionConfig:
    """Knobs for both M2 and summary compaction."""

    # KILL-SWITCH (13-dic, decisión fundador): la compactación está ROTA en
    # producción — tras compactar el agente pierde el hilo y arranca una tarea
    # distinta a la que hacía. Default True mantiene la suite existente intacta;
    # headless y TUI cablean enabled=False desde config (resolver
    # cli.resolve_compaction_enabled). Reactivar: compaction.enabled: true en
    # ~/.config/tlamati/config.yaml (la investigación del bug va en otra sesión).
    enabled: bool = True
    retain_first: int = 2  # head anchor: first user prompt + first assistant reply
    retain_recent: int = 50  # untouchable tail (codex retain_across_windows)
    min_summary_target: int = 4  # don't summarize fewer middle messages than this
    min_chars_to_clear: int = 200  # clearing tiny outputs isn't worth the churn
    compactable_tools: frozenset[str] = DEFAULT_COMPACTABLE_TOOLS
    # s23 (fundador): disparador ABSOLUTO de resumen en tokens de contexto,
    # independiente del ratio de la ventana (95k en 128k son solo 74% — el
    # warn/hard por ratio llegaba tarde). 0 = desactivado (solo ratios).
    summary_at_tokens: int = 120_000
    # s27 (auditoría dogfooding 30-nov): checkpoint de handoff cada N turnos,
    # AUNQUE el presupuesto no lo pida. Medición: la sesión 26 compactó 291
    # mensajes (seq 128→400) en 821 caracteres — el estado fino se evaporaba y
    # el fundador percibía "se pierde". El resumen periódico con instrucciones
    # (SUMMARY_INSTRUCTION) convierte la compactación en handoff incremental.
    # 90 ≈ el punto donde una corrida típica toca 95-100k tokens. 0 = off.
    checkpoint_turns: int = 0  # desactivado: handoffs forzados ejecutaban instrucciones viejas
    # Reset de ventana (handoff 12-dic): tras un resumen EXITOSO, la nueva
    # ventana = ancla + marker + últimos reset_recent mensajes (frontera
    # limpia). Antes, retain_recent=50 dejaba la cola intocable llenando la
    # ventana (sesión 20261212-105039: 102000→102000, budget_exceeded).
    # 0 = reset desactivado (comportamiento viejo: cola = retain_recent).
    reset_recent: int = 5
    # MODO ANCLA (fundador 14-dic): el marcador de compactación es el handoff
    # LITERAL que el agente escribió en disco (ESTADO-VIVO-*.md). Sin modelo
    # de resumen: cero parafraseo, cero números inventados. Cuando está
    # configurado, es la ÚNICA fuente del marcador; si el archivo falta se
    # degrada al descarte honesto (nunca al resumidor).
    anchor_file: str = ""
    # MODO ANCLA ESTRICTO: si hay ancla configurada pero el archivo falta, se
    # degrada al descarte HONESTO con dump en disco. Nunca al resumidor barato
    # (que inventa números: dijo 23 muebles donde había 12). Con False y sin
    # ancla se mantiene el camino viejo (resumidor) — compatibilidad de tests.
    anchor_only: bool = False
    # FASE 3: red de seguridad — si tras el reset el presupuesto SIGUE
    # excedido (un resultado monstruoso dentro de la cola), el contenido de
    # los tool_result de la cola se trunca a este tope de chars.
    truncate_result_chars: int = 2000
    # MODO HANDOFF-RESET (fundador 14-dic): al cruzar el umbral, el MISMO
    # modelo de la sesión escribe el handoff completo en disco (instrucción
    # inyectada en frontera de turno) y SOLO entonces el loop compacta a
    # CERO: prefijo sagrado + [lee el handoff y continúa]. Sin resumidor
    # barato, sin ancla congelada (la causa de "empiezas otra tarea": el
    # ESTADO-VIVO describía una fase vieja). handoff_reset=false = camino
    # viejo intacto (compatibilidad de tests).
    handoff_reset: bool = False
    # Fracción de la ventana que dispara el aviso. 0.80 = confirmado por el
    # fundador 14-dic noche: "se dispara cuando se usa el 80% de la ventana";
    # el 0.20 anterior era una lectura ambigua del pedido original. El trigger
    # REAL usa max(tokens del provider, estimate local) para cerrar la brecha
    # tiktoken-vs-provider medida en s23.
    handoff_at_ratio: float = 0.80
    # Cola mínima (frontera limpia) que sobrevive al reset: el turno de
    # escritura del handoff (assistant + tool results) para que el modelo
    # vea su propia confirmación. El contexto de trabajo vive en el archivo.
    handoff_keep_recent: int = 4
    # Directorio donde el agente debe escribir el handoff (absoluto). El
    # default del wiring es <cwd>/handoffs/; el marker lleva la ruta EXACTA.
    handoff_dir: str = ""


@dataclass(frozen=True)
class CompactionReport:
    """What one compaction pass did — feeds the audit trail and evals.

    T2 (persistencia de compactación): cuando ``summarized > 0``, el rango
    ``[head_end, tail_start)`` de la history DE ENTRADA fue reemplazado por un
    único mensaje cuyo contenido completo viaja en ``summary_text`` (ya con su
    marker). El llamador que persista (loop → store.record_summary) usa el
    rango para mapear posiciones a seqs de DB; el texto permite reconstruir la
    MISMA history al retomar (append-only: los mensajes crudos nunca se borran
    de la tabla messages).
    """

    microcompacted: int = 0  # tool results cleared to placeholder
    summarized: int = 0  # middle messages replaced by the summary
    summary_failed: bool = False  # fell back to honest window drop
    tokens_before: int = 0
    tokens_after: int = 0
    usage: Usage = field(default_factory=Usage)  # summarizer spend, folded into loop
    head_end: int = -1  # inicio del rango reemplazado (exclusive head anchor)
    tail_start: int = -1  # fin del rango reemplazado (inicio de la cola reciente)
    summary_text: str | None = None  # contenido COMPLETO del mensaje insertado
    dump_path: str | None = None  # EMERGENCY DUMP: archivo con el rango descartado
    # Parte 2 (handoff 11-dic): el handoff estructurado se guarda SIEMPRE que
    # el resumen tiene éxito (no solo en emergencia) — copia durable en disco
    # del mismo texto que viaja en el marker.
    handoff_path: str | None = None
    # FASE 3 (reset-ventana 12-dic): tool_result de la cola truncados por la
    # red de seguridad (presupuesto seguía excedido tras el reset).
    truncated: int = 0


@runtime_checkable
class Summarizer(Protocol):
    """Returns (summary_text | None, usage). None = whole chain failed."""

    async def summarize(self, transcript: str) -> tuple[str | None, Usage]: ...


class ModelSummarizer:
    """Summarizer backed by a CHEAP model with fallback chain (GUIA A6).

    Each provider is tried in order; a ProviderError, an error MessageEnd, or
    an empty summary advances to the next model. Usage from the successful
    call is returned so the loop can account for it.

    s27 (auditoría 30-nov): ANTES se mandaba la transcripción SIN ninguna
    instrucción — el modelo devolvía lo que quería (medido: 291 mensajes →
    821 chars). SUMMARY_INSTRUCTION fija el contrato: el resumen es un
    HANDOFF incremental para que el mismo agente continúe sin el crudo.

    F2 (dogfood 10-dic sesión-4e75c802): la cadena era de UN solo modelo en
    la práctica (default = 'qwen/qwen3-coder' sin coma) y un error
    TRANSITORIO (429/5xx) volaba directo al descarte de emergencia: 3 de 14
    compactaciones de esa sesión perdieron el medio de la historia. Ahora:
    (a) el error retryable reintenta en el MISMO modelo antes de avanzar de
    eslabón, (b) el default de fábrica trae dos eslabones (cli.py). Un
    rate-limit cuesta latencia, no el hilo de la tarea.
    """

    def __init__(
        self,
        providers: Sequence[Provider],
        max_transcript_chars: int = 60_000,
        transient_retries: int = 1,
        retry_delay: float = 1.5,
    ) -> None:
        self.providers = providers
        self.max_transcript_chars = max_transcript_chars
        self.transient_retries = transient_retries
        self.retry_delay = retry_delay

    async def summarize(self, transcript: str) -> tuple[str | None, Usage]:
        text = transcript[: self.max_transcript_chars]
        last_usage = Usage()
        for provider in self.providers:
            for attempt in range(self.transient_retries + 1):
                try:
                    out_parts: list[str] = []
                    usage = Usage()
                    failed = False
                    messages = [Message(role="user", content=SUMMARY_SYSTEM + "\n\n" + text)]
                    async for ev in provider.stream(messages, ()):
                        if isinstance(ev, TextDelta):
                            out_parts.append(ev.text)
                        elif isinstance(ev, MessageEnd):
                            usage = usage + ev.usage
                            if ev.stop_reason == "error":
                                failed = True
                    summary = "".join(out_parts).strip()
                    if summary and not failed:
                        return summary, usage
                    last_usage = last_usage + usage
                    break  # stream completó pero vacío/error: siguiente modelo
                except ProviderError as e:
                    if e.retryable and attempt < self.transient_retries:
                        await asyncio.sleep(self.retry_delay)
                        continue  # transitorio (429/5xx): reintenta el mismo eslabón
                    break  # fatal o agotado: siguiente modelo de la cadena
        return None, last_usage


def _tool_name_by_call_id(history: Sequence[Message]) -> dict[str, str]:
    names: dict[str, str] = {}
    for m in history:
        for tc in m.tool_calls:
            names[tc.id] = tc.name
    return names


def _is_cleared(content: str) -> bool:
    """Anti-collision predicate: EXACT match only (donor regex lesson — text
    that merely starts with the placeholder is user content, never a marker)."""
    return content.strip() == CLEARED_PLACEHOLDER


def microcompact(history: Sequence[Message], config: CompactionConfig) -> tuple[list[Message], int]:
    """M2: clear old re-fetchable tool outputs. Returns (new history, cleared).

    Only touches messages OUTSIDE the head anchor and the recent tail. Never
    clears errors, never clears untrusted-flagged results twice, never clears
    outputs that are already placeholders (idempotent — safe to call every turn).
    """
    n = len(history)
    cutoff = max(config.retain_first, n - config.retain_recent)
    names = _tool_name_by_call_id(history)
    out: list[Message] = []
    cleared = 0
    for i, m in enumerate(history):
        tr = m.tool_result
        # FASE 2 (reset-ventana 12-dic): los servidores MCP son re-fetchables
        # POR DEFINICIÓN (se vuelve a llamar la tool) — cualquier tool
        # mcp_<server>_<tool> entra al predicado sin whitelist. Los built-ins
        # siguen gobernados por compactable_tools (donor pitfall #4239: la
        # whitelist no se relaja, solo se extiende el criterio MCP). Evidencia
        # del fallo: sesión 20261212-105039 murió con budget_exceeded porque
        # resultados MCP de Unreal de 50k chars quedaron en la cola intocable
        # (mcp_unreal_call_tool fuera de la whitelist → micro=0 eternamente).
        tool_name = names.get(tr.tool_call_id, "") if tr is not None else ""
        if (
            i < cutoff
            and m.role == "tool"
            and tr is not None
            and not tr.is_error
            and not tr.microcompacted
            and not _is_cleared(tr.content)
            # Vision v2.1: un resultado con imágenes se limpia aunque su texto
            # sea corto (el marker) — los píxeles son el costo, y read_file los
            # re-obtiene. Limpiar SOLO el texto dejaría el bloque de visión
            # vivo: una evicción a medias, peor que no evictar.
            and (len(tr.content) >= config.min_chars_to_clear or bool(tr.images))
            and (tool_name in config.compactable_tools or tool_name.startswith("mcp_"))
        ):
            m = replace(
                m,
                tool_result=replace(
                    tr, content=CLEARED_PLACEHOLDER, microcompacted=True, images=()
                ),
            )
            cleared += 1
        out.append(m)
    return out, cleared


def render_for_summary(messages: Sequence[Message], max_chars_per_result: int = 500) -> str:
    """Flatten the middle of the history into text for the cheap model."""
    lines: list[str] = []
    for m in messages:
        if m.role == "tool" and m.tool_result is not None:
            body = m.tool_result.content[:max_chars_per_result]
            lines.append(f"[tool_result {m.tool_result.tool_call_id}] {body}")
        elif m.tool_calls:
            calls = "; ".join(f"{tc.name}({tc.raw_arguments[:200]})" for tc in m.tool_calls)
            lines.append(f"[assistant] {m.content}\n[calls] {calls}")
        else:
            # Vision v2.1: el summarizer es ciego a píxeles; los markers de
            # texto viajan para que el resumen diga QUÉ imágenes hubo.
            imgs = "".join(f" {im.marker()}" for im in m.images)
            lines.append(f"[{m.role}] {m.content}{imgs}")
    return "\n".join(lines)


def _summary_message(summary: str, handoff_path: str | None = None) -> Message:
    """The summary enters as ONE user message with a loud marker. This is the
    sanctioned exception to 'no synthetic user messages' (it IS the explicit
    compaction, hermes AGENTS.md), and it lands at a message boundary — never
    mid-stream; the loop calls compaction only between turns.

    Parte 2 (handoff 11-dic): el marker anuncia el formato HANDOFF y, si el
    handoff se guardó en disco, apunta al archivo — el agente puede re-leerlo
    si el propio marker queda compactado más adelante."""
    content = "[CONTEXTO COMPACTADO — HANDOFF generado]\n\n" + summary
    if handoff_path:
        content += f"\n\nEl handoff completo también está en: {handoff_path}"
    return Message(role="user", content=content)


def _anchor_message(anchor_text: str, anchor_path: str) -> Message:
    """MODO ANCLA (fundador 14-dic): el marcador es el handoff LITERAL que el
    agente escribió en disco. Cero modelo, cero paráfrasis, cero números
    inventados (el resumidor barato los inventaba: 23 muebles donde había 12)."""
    return Message(
        role="user",
        content=(
            "[CONTEXTO COMPACTADO — ANCLA LITERAL, no resumida]\n"
            f"Fuente: {anchor_path}\n\n" + anchor_text
        ),
    )


def _anchor_source(path: str) -> Path:
    """Ruta REAL del ancla que se leyó (para que el marker diga la verdad)."""
    for cand in _anchor_candidates(path):
        try:
            if cand.read_text(encoding="utf-8").strip():
                return cand
        except OSError:
            continue
    return Path(path).expanduser() if path else Path.cwd() / ".tlamati" / "ANCLA.md"


def _anchor_candidates(path: str) -> list[Path]:
    """Candidatos de ancla en orden: la ruta configurada (absoluta o relativa al
    cwd), y la convención por proyecto ``<cwd>/.tlamati/ANCLA.md``. El primer
    archivo existente con texto gana."""
    out: list[Path] = []
    if path:
        p = Path(path).expanduser()
        out.append(p if p.is_absolute() else Path.cwd() / p)
    out.append(Path.cwd() / ".tlamati" / "ANCLA.md")
    # convención del fundador: <proyecto>/handoffs/ESTADO-VIVO-<fase>.md (el
    # agente lo SOBRESCRIBE cada sesión). El más reciente por mtime gana.
    try:
        vivos = sorted(
            Path.cwd().glob("handoffs/ESTADO-VIVO*.md"),
            key=lambda q: q.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        vivos = []
    out.extend(vivos)
    return out


def _read_anchor(path: str) -> str | None:
    """Lee el ancla (handoff literal escrito por el agente). None si ningún
    candidato existe o está vacío — el llamador degrada al descarte honesto,
    NUNCA al resumidor (que inventa números)."""
    for cand in _anchor_candidates(path):
        try:
            text = cand.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            return text
    return None


def handoff_reset_instruction(handoff_dir: str, tokens: int, window: int) -> Message:
    """MODO HANDOFF-RESET: instrucción que el loop inyecta al cruzar el
    umbral (frontera de mensaje, nunca mid-stream). El MISMO modelo de la
    sesión escribe el handoff — no un resumidor barato. Tras su turno de
    escritura, el loop compacta a cero y la sesión continúa leyendo el
    archivo: cero re-medición, cero hilo perdido."""
    base = Path(handoff_dir).expanduser() if handoff_dir else Path.cwd() / "handoffs"
    ts = time.strftime("%Y%m%d-%H%M%S")
    path = base / f"HANDOFF-AUTO-{ts}.md"
    pct = f"{100 * tokens / window:.0f}%" if window else "?"
    return Message(
        role="user",
        content=(
            "[AVISO DE CONTEXTO — HANDOFF OBLIGATORIO ANTES DE SEGUIR]\n"
            f"El contexto alcanzó {tokens} tokens ({pct} de la ventana de "
            f"{window}).\n"
            "ANTES de continuar la tarea, y como ÚNICA acción de este turno:\n"
            f"1. ESCRIBE con write_file un handoff COMPLETO en: {path}\n"
            "   Debe permitir continuar EXACTAMENTE aquí a una sesión nueva "
            "que solo lea ese archivo, sin re-revisar ni re-medir nada. "
            "Incluye: objetivo general y fase; estado HECHO/VERIFICADO con "
            "rutas y comandos exactos; datos duros LITERALES (medidas, "
            "nombres de assets/actores, IDs, valores de config); hipótesis "
            "refutadas (qué se intentó y falló, y por qué); reglas vigentes "
            "del usuario dadas en esta sesión; skills activas y por qué; "
            "pendientes honestos; y la SIGUIENTE ACCIÓN CONCRETA (comando o "
            "archivo exacto). NUNCA inventes datos: si algo no se midió, "
            "dilo.\n"
            "2. Al terminar de escribirlo, responde SOLO con la ruta del "
            "handoff. NO ejecutes más tools este turno.\n"
            "Inmediatamente después, el sistema compactará la sesión a CERO "
            "y te pedirá leer ese handoff para continuar en el mismo punto."
        ),
    )


def handoff_reset_marker(handoff_path: str, handoff_text: str | None = None) -> Message:
    """El marcador post-reset: instrucción de leer el handoff + su contenido
    LITERAL inline (si se pudo leer). El prefijo (system+tools+memoria) NO se
    toca — caching is sacred."""
    content = (
        "[SESIÓN COMPACTADA A CERO — HANDOFF-RESET]\n"
        f"Tu handoff (escrito por ti mismo antes del reset) está en: {handoff_path}\n"
        "LEE ese archivo con read_file AHORA y continúa EXACTAMENTE en la "
        "SIGUIENTE ACCIÓN CONCRETA que describe. No empieces otra tarea, no "
        "re-midas lo que el handoff ya da por verificado."
    )
    if handoff_text:
        content += "\n\n--- CONTENIDO LITERAL DEL HANDOFF ---\n" + handoff_text
    return Message(role="user", content=content)


def _tail_with_clean_boundary(history: Sequence[Message], n: int) -> tuple[int, list[Message]]:
    """FASE 1 (reset-ventana 12-dic): los últimos ``n`` mensajes con FRONTERA
    LIMPIA. Devuelve (start_index, cola).

    Un corte a mitad de un grupo de tool_calls es una llamada inválida: los
    providers (Anthropic y OpenAI-compat) rechazan tool results huérfanos sin
    el assistant que los pidió. Si el corte cae DENTRO de un grupo (en un tool
    result, o entre el assistant y alguno de sus results), retrocedemos hasta
    incluir el assistant padre — el grupo completo viaja junto.

    Nunca retrocede más allá del índice 0 (historia corta → cola = todo).
    ``n <= 0`` → cola vacía. Los índices son válidos sobre ``history``.
    """
    size = len(history)
    if n <= 0 or size == 0:
        return size, []
    start = max(0, size - n)
    # Retroceder mientras el corte deje un tool result huérfano: si el mensaje
    # en el corte ES un tool result, su assistant padre quedó fuera → incluirlo
    # (y re-evaluar: si el padre a su vez corta a otro grupo, seguir). Un corte
    # sobre user/assistant sin tool_calls es frontera limpia por definición.
    while start > 0 and history[start].role == "tool":
        start -= 1
    return start, list(history[start:])


# FASE 3: marker LITERAL del truncado por presupuesto — el agente sabe que el
# dato fue cortado y cómo recuperarlo (re-leer o re-llamar la tool).
TRUNCATED_MARKER = "[truncado por presupuesto — re-lee o re-llama la tool si necesitas el dato]"


def _truncate_tail_results(tail: Sequence[Message], cap_chars: int) -> tuple[list[Message], int]:
    """FASE 3 (red de seguridad): trunca el contenido de los tool_result de la
    cola a ``cap_chars`` + marker literal. Nunca toca errores (son pequeños y
    cargan lecciones) ni resultados ya truncados (idempotente: el marker se
    detecta por sufijo exacto). Devuelve (nueva cola, truncados)."""
    out: list[Message] = []
    truncated = 0
    for m in tail:
        tr = m.tool_result
        if (
            tr is not None
            and not tr.is_error
            and len(tr.content) > cap_chars
            and not tr.content.endswith(TRUNCATED_MARKER)
        ):
            m = replace(
                m,
                tool_result=replace(tr, content=tr.content[:cap_chars] + "\n" + TRUNCATED_MARKER),
            )
            truncated += 1
        out.append(m)
    return out, truncated


def _window_drop_message(dropped: int) -> Message:
    return Message(
        role="user",
        content=(
            f"[COMPACTACIÓN DE EMERGENCIA] El resumen con modelo falló y el "
            f"presupuesto estaba excedido: se descartaron {dropped} mensajes "
            "antiguos (presupuesto-compaction, patrón codex). El contenido "
            "anterior NO está disponible; re-lee archivos si necesitas detalles."
        ),
    )


def _window_drop_message_with_dump(dropped: int, dump_path: str) -> Message:
    """Emergency marker when the dropped range WAS saved to disk: the thread
    is recoverable, and the agent is TOLD so before continuing the task."""
    return Message(
        role="user",
        content=(
            f"[COMPACTACIÓN DE EMERGENCIA] El resumen con modelo falló y el "
            f"presupuesto estaba excedido: se descartaron {dropped} mensajes "
            "antiguos de la ventana PERO su contenido completo quedó volcado en:\n"
            f"    {dump_path}\n"
            "ANTES de continuar la tarea, LEE ese archivo con read_file y "
            "reconstruye: objetivo, último resultado, datos duros (rutas, "
            "números, IDs) y siguiente acción. NO improvises sobre lo perdido."
        ),
    )


def _dump_transcript(middle: Sequence[Message]) -> str:
    """Full-fidelity render of the dropped range for the emergency dump.

    Unlike render_for_summary (500-char cap per tool result — tuned for a
    model that will condense it), the dump must preserve EVERYTHING that was
    in the window: it is the only surviving copy."""
    lines: list[str] = []
    for m in middle:
        if m.role == "tool" and m.tool_result is not None:
            lines.append(f"[tool_result {m.tool_result.tool_call_id}]\n{m.tool_result.content}")
        elif m.tool_calls:
            calls = "\n".join(f"  {tc.name}({tc.raw_arguments})" for tc in m.tool_calls)
            lines.append(f"[assistant] {m.content}\n[calls]\n{calls}")
        else:
            imgs = "".join(f" {im.marker()}" for im in m.images)
            lines.append(f"[{m.role}] {m.content}{imgs}")
    return "\n\n".join(lines)


class Compactor:
    """One compaction pass over the history SUFFIX (golden rule above).

    Trigger policy (maps to the 5-layer ladder):
    - budget status "warn"     → M2 microcompaction only (free, no model call).
    - budget status "exceeded" → M2 + summary (or honest window drop if the
      whole cheap-model chain fails — a fresh window beats a dead loop).

    EMERGENCY DUMP: when the summary chain fails and we must drop the middle,
    the dropped range is first written to disk under ``dump_dir`` (default:
    cwd at compaction time). The marker then points the agent at the file, so
    a dead summarizer model costs latency, not the task's thread.

    F1 STICKY FACTS (dogfood 10-dic, sesión 4e75c802 — medido: el fix del
    'mar turquesa' sobrevivía al resumen #1 y se evaporaba en 13 de 14
    resúmenes; el agente reabría la deuda tras cada frontera): ``sticky_block``
    es texto LITERAL de hechos resueltos/cerrados que se añade a CADA marker
    de compactación (resumen feliz Y descarte de emergencia). El summarizer
    nunca lo ve ni lo parafrasea — lo que está en STICKY.md es indestructible
    para la compactación. La landing en el marker (y no solo en el system
    prompt) importa porque tras compactar la atención del modelo vive en la
    cola reciente, no en el prefijo.
    """

    def __init__(
        self,
        config: CompactionConfig | None = None,
        summarizer: Summarizer | None = None,
        dump_dir: str | Path | None = None,
        sticky_block: str = "",
        handoff_dir: str | Path | None = None,
    ) -> None:
        self.config = config or CompactionConfig()
        self.summarizer = summarizer
        self.dump_dir = Path(dump_dir) if dump_dir is not None else None
        self.sticky_block = sticky_block
        # Parte 2: base para .tlamati/HANDOFF_*.md. None → dump_dir o cwd.
        self.handoff_dir = Path(handoff_dir) if handoff_dir is not None else None

    def _emergency_dump(self, middle: Sequence[Message]) -> str | None:
        """Write the dropped range to disk; return the path, or None on any
        failure (fail-soft: a broken dump must never crash the compaction —
        we still degrade to the honest no-dump marker)."""
        try:
            base = self.dump_dir if self.dump_dir is not None else Path.cwd()
            base.mkdir(parents=True, exist_ok=True)
            ts = time.strftime("%Y%m%d_%H%M%S")
            path = base / f"TLAMATI_COMPACT_DUMP_{ts}.md"
            n = 1
            while path.exists():  # nunca pisar un dump anterior
                path = base / f"TLAMATI_COMPACT_DUMP_{ts}_{n}.md"
                n += 1
            header = (
                "# TLAMATI COMPACT DUMP — transcripción íntegra del rango "
                "descartado por compactación de emergencia\n"
                f"Fecha: {ts} · Mensajes: {len(middle)}\n"
                "---\n\n"
            )
            path.write_text(header + _dump_transcript(middle), encoding="utf-8")
            return str(path)
        except OSError:
            return None

    def _save_handoff(self, handoff: str) -> str | None:
        """Parte 2 (handoff 11-dic): el handoff estructurado se guarda SIEMPRE
        que el resumen tiene éxito — no solo en emergencia. Base dir:
        ``handoff_dir`` explícito, o ``dump_dir``, o cwd; dentro, la carpeta
        ``.tlamati/`` del proyecto. Fail-soft idéntico al emergency dump: si
        el disco falla, la compactación sigue con el marker inline (el agente
        ya tiene el texto en contexto; el archivo es la copia durable)."""
        try:
            base = (
                self.handoff_dir
                if self.handoff_dir is not None
                else (self.dump_dir if self.dump_dir is not None else Path.cwd())
            )
            base = base / ".tlamati"
            base.mkdir(parents=True, exist_ok=True)
            ts = time.strftime("%Y%m%d_%H%M%S")
            path = base / f"HANDOFF_{ts}.md"
            n = 1
            while path.exists():  # nunca pisar un handoff anterior
                path = base / f"HANDOFF_{ts}_{n}.md"
                n += 1
            header = f"# TLAMATI HANDOFF INTRA-SESIÓN (compactación)\nFecha: {ts}\n---\n\n"
            path.write_text(header + handoff, encoding="utf-8")
            return str(path)
        except OSError:
            return None

    async def compact_to_handoff(
        self,
        history: Sequence[Message],
        *,
        system: str,
        tools: Sequence[ToolSpec],
        budget: Budget,
        handoff_path: str,
    ) -> tuple[list[Message], CompactionReport]:
        """MODO HANDOFF-RESET (fundador 14-dic): compactación a CERO tras un
        handoff escrito por el MISMO modelo de la sesión. La ventana nueva es
        prefijo sagrado (system+tools, intactos) + marker [lee el handoff] +
        el turno de escritura del handoff (assistant + sus tool results, para
        que el modelo vea su propia confirmación). Cero resumidor, cero ancla
        congelada. El rango descartado se vuelca a disco ANTES de salir de la
        ventana (el handoff es la verdad operacional; el dump es el seguro).

        Si el archivo no existe o está vacío (el modelo no lo escribió), NO
        se compacta: se devuelve la history intacta con report None-ish
        (summarized=0) y el loop reintenta el aviso — jamás se descarta el
        hilo sin handoff en disco."""
        cfg = self.config
        tokens_before = budget.breakdown(system, tools, history).total
        path = Path(handoff_path).expanduser()
        try:
            handoff_text = path.read_text(encoding="utf-8").strip()
        except OSError:
            handoff_text = ""
        if not handoff_text:
            return list(history), CompactionReport(tokens_before=tokens_before)

        # Cola = turno de escritura del handoff: el assistant que lo escribió
        # + sus tool results (frontera limpia: nunca huérfanos).
        writer_idx = None
        for i in range(len(history) - 1, -1, -1):
            m = history[i]
            if m.role == "assistant" and any(
                tc.name in ("write_file", "edit") and handoff_path in (tc.raw_arguments or "")
                for tc in m.tool_calls
            ):
                writer_idx = i
                break
        if writer_idx is None:
            _, tail = _tail_with_clean_boundary(history, max(1, cfg.handoff_keep_recent))
            keep_from = len(history) - len(tail)
        else:
            keep_from = writer_idx
        dropped_range = history[:keep_from]
        # Sintetizar el recibo de lectura para que el turno del escritor no
        # quede con tool_calls huérfanos si su result no está en la cola.
        tail = list(history[keep_from:])
        answered = {m.tool_result.tool_call_id for m in tail if m.tool_result is not None}
        patched: list[Message] = []
        for m in tail:
            if m.role == "assistant" and m.tool_calls:
                missing = [tc for tc in m.tool_calls if tc.id not in answered]
                if missing:
                    patched.append(m)
                    for tc in missing:
                        patched.append(
                            Message(
                                role="tool",
                                tool_result=ToolResult(
                                    tool_call_id=tc.id,
                                    content=f"OK: handoff escrito en {handoff_path}",
                                ),
                            )
                        )
                    continue
            patched.append(m)
        tail = patched

        dump_path = self._emergency_dump(dropped_range) if dropped_range else None
        marker = handoff_reset_marker(handoff_path, handoff_text)
        if self.sticky_block:
            marker = replace(marker, content=marker.content + self.sticky_block)
        new_history = [marker, *tail]
        report = CompactionReport(
            microcompacted=0,
            summarized=keep_from,
            tokens_before=tokens_before,
            tokens_after=budget.breakdown(system, tools, new_history).total,
            head_end=0,
            tail_start=keep_from,
            summary_text=marker.content,
            dump_path=dump_path,
            handoff_path=handoff_path,
        )
        return new_history, report

    async def compact(
        self,
        history: Sequence[Message],
        *,
        system: str,
        tools: Sequence[ToolSpec],
        budget: Budget,
        status: str,
        force_summary: bool = False,
    ) -> tuple[list[Message], CompactionReport | None]:
        cfg = self.config
        # KILL-SWITCH (13-dic): compactación desactivada → no-op total. Ni M2
        # ni resumen ni reset: la historia pasa intacta y el loop, al ver el
        # presupuesto excedido, para con stop_reason="budget_exceeded" (el
        # fundador acepta el corte seco antes que perder el hilo).
        if not cfg.enabled:
            return list(history), None
        tokens_before = budget.breakdown(system, tools, history).total

        # Layer M2: free eviction of old re-fetchable tool outputs.
        new_history, cleared = microcompact(history, cfg)

        report = CompactionReport(microcompacted=cleared, tokens_before=tokens_before)
        summarized = 0

        # s23: resumen con trigger absoluto (summary_at_tokens) AUNQUE el
        # status por ratio siga en "ok" — 95k en 128k son solo 74%.
        # s27: force_summary = checkpoint por turnos (loop) — handoff
        # incremental aunque el presupuesto todavía tenga espacio.
        should_summarize = (
            status == "exceeded"
            or force_summary
            or (cfg.summary_at_tokens > 0 and tokens_before >= cfg.summary_at_tokens)
        )
        # MODO ANCLA: activo si hay ruta configurada (aunque falte el archivo →
        # descarte honesto) o si existe el ancla por convención del proyecto
        # (<cwd>/.tlamati/ANCLA.md). Sin ancla, camino viejo (resumidor).
        anchor_text = _read_anchor(cfg.anchor_file)
        anchor_configured = bool(cfg.anchor_file) or anchor_text is not None
        if should_summarize and (
            self.summarizer is not None or anchor_configured or cfg.anchor_only
        ):
            n = len(new_history)
            head_end = min(cfg.retain_first, n)
            tail_start = max(head_end, n - cfg.retain_recent)
            # FASE 1 (reset-ventana 12-dic): la cola que sobrevive al reset es
            # reset_recent mensajes con frontera limpia. El reset SOLO encoge:
            # si reset_recent >= retain_recent (o la historia es corta), el
            # camino viejo queda intacto (max contra tail_start). El resumen
            # cubre TODO el rango que saldrá de la ventana si tiene éxito —
            # la persistencia T2 exige que el texto del marker cubra cada seq
            # descartado (load_session reconstruye con ese único texto).
            if cfg.reset_recent > 0:
                reset_start, _ = _tail_with_clean_boundary(new_history, cfg.reset_recent)
                reset_start = max(reset_start, tail_start)
            else:
                reset_start = tail_start
            middle = new_history[head_end:reset_start]
            if len(middle) >= cfg.min_summary_target:
                transcript = render_for_summary(middle)
                if anchor_configured or cfg.anchor_only:
                    # MODO ANCLA: texto literal del archivo; None si falta →
                    # descarte honesto con dump (nunca el resumidor inventa).
                    summary, usage = anchor_text, Usage()
                elif self.summarizer is not None:
                    summary, usage = await self.summarizer.summarize(transcript)
                else:
                    # AUDITORÍA 14-dic: should_summarize podía ser True con
                    # summarizer=None y sin ancla (mypy union-attr preexistente
                    # = crash latente). Degradación honesta: descarte con dump.
                    summary, usage = None, Usage()
                report = replace(report, usage=report.usage + usage)
                dump_path: str | None = None
                handoff_path: str | None = None
                if summary is not None:
                    # Parte 2: copia durable del handoff en
                    # <base>/.tlamati/HANDOFF_<ts>.md — SIEMPRE que el
                    # resumen tiene éxito (fail-soft: sin disco el marker
                    # inline sigue llevando el texto completo).
                    handoff_path = self._save_handoff(summary)
                    marker_msg = (
                        _anchor_message(summary, str(_anchor_source(cfg.anchor_file)))
                        if anchor_configured
                        else _summary_message(summary, handoff_path)
                    )
                    keep_from = reset_start  # FASE 1: el reset aplica SOLO en éxito
                else:
                    # Honest degradation: window drop with a loud marker — but
                    # FIRST dump the doomed range to disk (10-dic incident:
                    # 63 messages died here with no copy left). Dump from the
                    # ORIGINAL history, not the microcompacted copy: M2 may
                    # have already cleared old tool results, and the emergency
                    # dump wants maximum fidelity (indices are valid in both —
                    # microcompact preserves positions). Fail-soft: if the
                    # dump itself fails, we still drop honestly. El camino de
                    # emergencia NO cambia con el reset: descarta el rango
                    # viejo [head_end, tail_start), nunca el del reset.
                    dump_path = self._emergency_dump(history[head_end:tail_start])
                    dropped = tail_start - head_end
                    if dump_path is not None:
                        marker_msg = _window_drop_message_with_dump(dropped, dump_path)
                    else:
                        marker_msg = _window_drop_message(dropped)
                    report = replace(report, summary_failed=True)
                    keep_from = tail_start
                # F1: los hechos cerrados viajan literales en CADA marker —
                # la compactación no puede evaporar lo que el fundador ya pagó
                # (dogfood 10-dic: 'mar turquesa' reabierto 5 veces tras
                # perderse en 13 de 14 resúmenes).
                if self.sticky_block:
                    marker_msg = replace(marker_msg, content=marker_msg.content + self.sticky_block)
                new_history = [
                    *new_history[:head_end],
                    marker_msg,
                    *new_history[keep_from:],
                ]
                # FASE 3 (red de seguridad): si TRAS el reset el presupuesto
                # SIGUE excedido (un resultado monstruoso DENTRO de la cola),
                # truncar los tool_result de la cola al tope de chars. El loop
                # nunca debe morir de budget_exceeded por un resultado gigante.
                if (
                    cfg.reset_recent > 0
                    and summary is not None
                    and budget.breakdown(system, tools, new_history).status == "exceeded"
                ):
                    cola_trunc, truncated = _truncate_tail_results(
                        new_history[head_end + 1 :], cfg.truncate_result_chars
                    )
                    new_history = [*new_history[: head_end + 1], *cola_trunc]
                    report = replace(report, truncated=truncated)
                summarized = keep_from - head_end
                # T2: microcompact preserva posiciones (mismo len que history),
                # así que head_end/keep_from son índices válidos de la history
                # DE ENTRADA — el loop los usa para mapear a seqs de DB.
                report = replace(
                    report,
                    head_end=head_end,
                    tail_start=keep_from,
                    summary_text=marker_msg.content,
                    dump_path=dump_path,
                    handoff_path=handoff_path,
                )

        if cleared == 0 and summarized == 0:
            return list(history), None  # nothing to do — no report, no churn

        report = replace(
            report,
            summarized=summarized,
            tokens_after=budget.breakdown(system, tools, new_history).total,
        )
        return new_history, report
