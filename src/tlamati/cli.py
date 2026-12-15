"""CLI entry point.

Fase A: headless one-shot `tlamati -p "..."` contra OpenRouter (config.yaml o
defaults + OPENROUTER_API_KEY). TUI Textual llega en Fase E.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import yaml

from tlamati import __version__
from tlamati.context.budget import Budget
from tlamati.context.compaction import CompactionConfig, Compactor, ModelSummarizer
from tlamati.context.instructions import load_instructions, render_for_prompt
from tlamati.context.routing import (
    Routing,
    load_routing,
)
from tlamati.context.routing import (
    render_for_prompt as render_routing_for_prompt,
)
from tlamati.core.json_events import (
    EXIT_USAGE,
    JsonlEmitter,
    exit_code_for,
    result_event,
)
from tlamati.core.loop import LoopResult, QuasiStallConfig, run_loop
from tlamati.core.messages import Message
from tlamati.mcp.client import (
    MCPServerConfig,
    close_mcp,
    load_mcp_servers,
    parse_mcp_config,
)
from tlamati.memory.meta import MemoryMeta, open_meta
from tlamati.memory.session_close import close_session
from tlamati.memory.skill_author import (
    SKILL_DISTILL_RULE,
    make_skill_authoring_tools,
    user_skill_root,
)
from tlamati.memory.skills import (
    MAX_BODY_CHARS,
    SkillLibrary,
    default_skill_roots,
    make_skill_tools,
)
from tlamati.memory.store import MemoryStore, default_memory_dir, seed_if_empty
from tlamati.memory.tools import make_memory_tools
from tlamati.plan.mode import PLAN_MODE_PROMPT, PlanState
from tlamati.plan.tools import make_plan_tools
from tlamati.plugins import HookRegistry, load_plugins
from tlamati.policy.config import Policy, PolicyConfig
from tlamati.policy.ledger import Ledger
from tlamati.providers.openai_compat import OpenAICompat
from tlamati.sandbox.bwrap import bwrap_available
from tlamati.session.store import SessionStore
from tlamati.subagent.spawn import (
    DELEGATE_PROMPT_BLOCK,
    SubagentConfig,
    make_delegate_tool,
)
from tlamati.tools.builtin import make_tools
from tlamati.tools.registry import Registry

DEFAULT_SYSTEM = (
    "Eres Tlamati, un agente de terminal local-first. Resuelve la tarea con las "
    "herramientas disponibles. Sé breve y directo. Trabaja en el directorio actual. "
    "Cuando termines, di TERMINADO y resume qué cambiaste.\n"
    "\n"
    "# REGLAS DE HIGIENE (no negociables)\n"
    "- Si dices que harás algo (leer, correr, crear), ejecuta la tool EN ESE MISMO "
    "turno. Nunca termines con promesas de acción futura.\n"
    "- El entregable es un artefacto que CORRE con output real de tools. Si algo "
    "falla, dilo y busca alternativa — NUNCA sustituyas resultados fabricados "
    "(datos inventados, output sintético) por resultados que no pudiste producir.\n"
    "- Antes de cambiar código para arreglar un fallo: reproduce el error y "
    "diagnostica la causa raíz. No parches a ciegas.\n"
    # NIVEL 3g (dogfood #6, falso positivo OCR): 2 líneas máximo — el prefijo
    # es cache sagrada. El agente culpó al corpus cuando el stream crudo salía
    # limpio: el bug era de SU parsing.
    "- Si el output de TU script se ve corrupto pero el output crudo de la "
    "fuente se ve bien, el bug es de tu parsing — verifica el crudo antes de "
    "culpar a los datos."
)
DEFAULT_MODEL = "qwen/qwen3-coder"
# A6: modelo BARATO configurable (fallback chain). F2 (dogfood 10-dic): la
# cadena de UN eslabón dejó 3 de 14 compactaciones sin resumen (un 429/5xx
# volaba directo al descarte de emergencia). Default = DOS eslabones
# verificados el mismo día contra la key real (qwen3-coder responde y
# gpt-oss-20b responde; el ':free' de 80b dio 404 y quedó fuera).
DEFAULT_COMPACT_MODEL = "qwen/qwen3-coder,openai/gpt-oss-20b"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MAX_CONTEXT = 128_000
DEFAULT_SESSION_DB = Path.home() / ".local" / "share" / "tlamati" / "sessions.db"

CONFIG_PATHS = (
    Path("tlamati.yaml"),
    Path.home() / ".config" / "tlamati" / "config.yaml",
)

DEFAULT_AUDIT_DB = Path.home() / ".local" / "share" / "tlamati" / "audit.db"


def _deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Merge recursivo: las hojas de ``over`` (config del cwd) GANAN, pero las
    secciones que ``over`` no declara se heredan de ``base`` (config del home).

    BUG MEDIDO 14-dic (fundador: "el fix funciona 1-2 sesiones y se desactiva
    solo"): load_config devolvía SOLO el primer archivo existente. Un
    ``tlamati.yaml`` de proyecto (ej. puente-apps-creativas, que solo trae
    provider+mcp) ECLIPSABA el config del home y con él TODA la sección
    compaction: enabled volvía al default False sin que nadie tocara nada.
    Con merge, el proyecto puede sobreescribir lo suyo sin apagar el resto."""
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict[str, Any]:
    merged: dict[str, Any] = {}
    # Precedencia: el PRIMER archivo de CONFIG_PATHS gana (cwd > home) → se
    # aplica al revés (de menor a mayor prioridad) para que el último write
    # sea el de mayor jerarquía.
    for p in reversed(CONFIG_PATHS):
        if not p.is_file():
            continue
        try:
            with open(p) as f:
                data = yaml.safe_load(f) or {}
        except (OSError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            merged = _deep_merge(merged, data)
    return merged


def resolve_mcp_servers(
    cfg: dict[str, Any], mcp_config_path: str | None
) -> tuple[list[MCPServerConfig], list[str]]:
    """D3: config efectiva de MCP — override ``--mcp-config`` > tlamati.yaml.

    Compartido entre headless y TUI (antes vivía inline en _run_headless y la
    TUI nunca lo llamó: esa fue la causa real de "0 tools MCP en la cara
    interactiva"). Devuelve (servidores válidos, errores honestos)."""
    mcp_cfg: dict[str, Any] = cfg
    if mcp_config_path:
        path = Path(os.path.expanduser(str(mcp_config_path)))
        if path.is_file():
            with open(path) as f:
                loaded_mcp = yaml.safe_load(f) or {}
            mcp_cfg = loaded_mcp if isinstance(loaded_mcp, dict) else {}
        else:
            print(f"[mcp] aviso: {path} no existe — sin servidores MCP", file=sys.stderr)
            mcp_cfg = {}
    return parse_mcp_config(mcp_cfg.get("mcp"))


def _resolve_api_key_with_source(cfg_provider: dict[str, Any]) -> tuple[str, str]:
    """Como _resolve_api_key pero devuelve (key, fuente) para diagnóstico.

    Fuente: 'provider.api_key' | 'env:VAR' | '~/.hermes/.env' | '' (nada).
    La tercera fuente es un fallback DEV: existe en la máquina del autor, NO
    en la del usuario — por eso doctor la señala como aviso."""
    direct = cfg_provider.get("api_key", "").strip()
    if direct:
        return direct, "provider.api_key"
    key = cfg_provider.get("api_key_env") or "OPENROUTER_API_KEY"
    value = os.environ.get(key, "")
    if value:
        return value, f"env:{key}"
    env_file = Path.home() / ".hermes" / ".env"
    prefix = f"{key}="
    if env_file.is_file():
        for line in env_file.read_text().splitlines():
            if line.startswith(prefix):
                return line.split("=", 1)[1].strip().strip('"').strip("'"), "~/.hermes/.env"
    return "", ""


def _resolve_api_key(cfg_provider: dict[str, Any]) -> str:
    # 1. api_key directo en config (sin necesidad de variable de entorno)
    # 2. api_key_env -> leer del entorno
    # 3. fallback dev: ~/.hermes/.env (misma máquina, mismo dueño)
    return _resolve_api_key_with_source(cfg_provider)[0]


def _api_key_missing_message(cfg_provider: dict[str, Any]) -> str:
    """Mensaje de error honesto: qué se buscó y dónde (onboarding del cliente
    mostró que sin esto el usuario no sabe que su yaml no se está leyendo)."""
    encontradas = [str(p) for p in CONFIG_PATHS if p.is_file()]
    ruta_cfg = encontradas[0] if encontradas else "ningún config encontrado"
    var = cfg_provider.get("api_key_env") or "OPENROUTER_API_KEY"
    return (
        "tlamati: falta la API key. Revisé, en orden:\n"
        f"  1. provider.api_key en {ruta_cfg} "
        f"(rutas: {', '.join(str(p) for p in CONFIG_PATHS)})\n"
        f"  2. variable de entorno {var}\n"
        "  3. ~/.hermes/.env (solo existe en máquinas con Hermes; no cuentes con ella)\n"
        "Arregla uno de los dos primeros. Diagnóstico completo: tlamati doctor"
    )


def resolve_sandbox_flags(
    cfg: dict[str, Any], *, enabled_flag: bool | None, net_flag: bool | None
) -> tuple[bool, bool]:
    """Núcleo de SEC.1: flag explícito > config.yaml sandbox.* > default.

    enabled_flag/net_flag: None = "el usuario no opinó" (manda la config).
    Defaults: enabled=True (jaula bwrap fs), net=True (BREAKING 21-nov:
    paridad Hermes — la red ya no se apaga por defecto; la defensa real es
    la trifecta produces_untrusted + egreso AUTO→ASK, no la jaula ciega).
    Config basura nunca aborta: se cae a defaults."""
    cfg_sandbox = cfg.get("sandbox")
    if not isinstance(cfg_sandbox, dict):
        cfg_sandbox = {}

    def _bool(flag: bool | None, key: str, default: bool) -> bool:
        if flag is not None:
            return flag
        val = cfg_sandbox.get(key)
        return val if isinstance(val, bool) else default

    return (_bool(enabled_flag, "enabled", True), _bool(net_flag, "net", True))


def resolve_sandbox(cfg: dict[str, Any], args: argparse.Namespace) -> tuple[bool, bool]:
    """SEC.1 headless: adapta los flags CLI al núcleo (compartido con la TUI)."""
    # --no-sandbox es store_true (True = apagar); False = "no opinó".
    enabled_flag = False if getattr(args, "no_sandbox", False) else None
    return resolve_sandbox_flags(
        cfg, enabled_flag=enabled_flag, net_flag=getattr(args, "sandbox_net", None)
    )


def resolve_turn_limits(cfg: dict[str, Any], args: argparse.Namespace) -> tuple[int, int]:
    """E3d PASO B: flag > config general.* > default (60 turnos, 3 repeticiones).
    Mismos límites para headless Y TUI (pitfall #5 sesión 20)."""
    cfg_general = cfg.get("general") or {}

    def _int(flag: int | None, key: str, default: int) -> int:
        if flag is not None:
            return flag
        try:
            return int(cfg_general.get(key, default))
        except (TypeError, ValueError):
            return default

    return _int(args.max_turns, "max_turns", 90), _int(args.stall_repeats, "stall_repeats", 3)


def resolve_context_window(cfg: dict[str, Any], flag_value: int | None = None) -> int:
    """s23: tamaño de ventana de contexto — flag > config provider.context_window
    > DEFAULT_MAX_CONTEXT. Mismo resolutor para headless y TUI (pitfall #5:
    límites que divergen entre caras = trampa; el TUI hardcodeaba 128k)."""
    if flag_value is not None:
        return int(flag_value)
    try:
        return int((cfg.get("provider") or {}).get("context_window") or DEFAULT_MAX_CONTEXT)
    except (TypeError, ValueError):
        return DEFAULT_MAX_CONTEXT


def resolve_compaction_enabled(cfg: dict[str, Any]) -> bool:
    """KILL-SWITCH (13-dic): config compaction.enabled — default FALSE.

    La compactación está rota en producción (el agente pierde el hilo tras
    compactar y arranca una tarea distinta); el fundador la cortó por
    completo y acepta que la sesión muera en budget_exceeded. Reactivar:
    compaction.enabled: true en config.yaml (la investigación va aparte)."""
    raw = (cfg.get("compaction") or {}).get("enabled", False)
    return bool(raw)


def resolve_anchor_file(cfg: dict[str, Any]) -> str:
    """MODO ANCLA (fundador 14-dic): ruta del handoff LITERAL que el agente
    escribe sobre la sesión viva (ej. handoffs/ESTADO-VIVO-F2.md). Cuando hay
    ancla, la compactación NO llama al modelo de resumen: el marcador es el
    texto tal cual del archivo (cero paráfrasis, cero números inventados).
    config compaction.anchor_file; vacío/ausente = camino viejo (resumidor)."""
    return str((cfg.get("compaction") or {}).get("anchor_file") or "").strip()


def resolve_anchor_only(cfg: dict[str, Any]) -> bool:
    """MODO ANCLA ESTRICTO (fundador 14-dic): la compactación usa SOLO el
    handoff literal escrito por el agente. Si el ancla falta, se descarta el
    rango con dump en disco (recuperable) en vez de pedirle el resumen al
    modelo barato, que inventaba números. config compaction.anchor_only."""
    return bool((cfg.get("compaction") or {}).get("anchor_only", False))


def resolve_handoff_reset(cfg: dict[str, Any]) -> bool:
    """MODO HANDOFF-RESET (fundador 14-dic): al cruzar el umbral, el MISMO
    modelo de la sesión escribe el handoff y el loop compacta a CERO tras
    verificar el archivo en disco. config compaction.handoff_reset
    (default TRUE: es el flujo pedido por el fundador; false = camino viejo
    ancla/resumidor)."""
    return bool((cfg.get("compaction") or {}).get("handoff_reset", True))


def resolve_handoff_ratio(cfg: dict[str, Any]) -> float:
    """Fracción de la ventana que dispara el aviso de handoff — config
    compaction.handoff_at_ratio (default 0.80, confirmado por el fundador
    14-dic noche: 'se dispara cuando se usa el 80% de la ventana'; el 0.20
    previo era lectura ambigua). El trigger usa max(input_tokens REAL del
    provider, estimate local)."""
    try:
        r = float((cfg.get("compaction") or {}).get("handoff_at_ratio", 0.80))
    except (TypeError, ValueError):
        return 0.80
    return min(max(r, 0.01), 0.95)


def resolve_handoff_dir(cfg: dict[str, Any]) -> str:
    """Directorio de handoffs automáticos — config compaction.handoff_dir;
    vacío = <cwd>/handoffs (convención del fundador)."""
    raw = str((cfg.get("compaction") or {}).get("handoff_dir") or "").strip()
    return raw or str(Path.cwd() / "handoffs")


def resolve_summary_trigger(cfg: dict[str, Any]) -> int:
    """s23: disparador absoluto de resumen en tokens — config
    compaction.summary_at_tokens (default 120_000; 0 = solo por ratios)."""
    try:
        return int((cfg.get("compaction") or {}).get("summary_at_tokens", 120_000))
    except (TypeError, ValueError):
        return 120_000


def resolve_checkpoint_turns(cfg: dict[str, Any]) -> int:
    """s27: checkpoint de handoff cada N turnos — config
    compaction.checkpoint_turns (default 0; handoffs forzados desactivados
    por riesgo de ejecutar instrucciones viejas). Medición auditoría 30-nov:
    s26 compactó 291 msgs de golpe en 821 chars."""
    try:
        return int((cfg.get("compaction") or {}).get("checkpoint_turns", 0))
    except (TypeError, ValueError):
        return 0


def resolve_reset_recent(cfg: dict[str, Any]) -> int:
    """Reset de ventana (12-dic): cola que sobrevive al reset tras un resumen
    exitoso — config compaction.reset_recent (default 5; 0 = desactivado).
    Mismo resolutor para headless y TUI (pitfall #5: límites que divergen
    entre caras = trampa)."""
    try:
        return int((cfg.get("compaction") or {}).get("reset_recent", 5))
    except (TypeError, ValueError):
        return 5


def resolve_quasi_stall(cfg: dict[str, Any]) -> QuasiStallConfig | None:
    """T1: config `stall.*` → QuasiStallConfig (None = desactivado).

    Keys: ``stall.quasi_similarity`` (default 0.85), ``stall.quasi_window``
    (15), ``stall.quasi_warn_count`` (5), ``stall.quasi_ask_count`` (8).
    similarity ≤ 0 desactiva el detector. Mismo config para headless Y TUI
    (pitfall #5 sesión 20: los límites divergentes fueron trampa)."""
    cfg_stall = cfg.get("stall") or {}
    if not isinstance(cfg_stall, dict):
        cfg_stall = {}

    def _float(key: str, default: float) -> float:
        val = cfg_stall.get(key)
        try:
            return float(val) if val is not None else default
        except (TypeError, ValueError):
            return default

    def _int(key: str, default: int) -> int:
        val = cfg_stall.get(key)
        try:
            return int(val) if val is not None else default
        except (TypeError, ValueError):
            return default

    qsc = QuasiStallConfig(
        similarity=_float("quasi_similarity", 0.85),
        window=_int("quasi_window", 15),
        warn_count=_int("quasi_warn_count", 5),
        ask_count=_int("quasi_ask_count", 8),
    )
    return qsc if qsc.enabled else None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tlamati",
        description="Local-first, provider-agnostic agentic harness.",
    )
    p.add_argument("--version", action="version", version=f"tlamati {__version__}")
    p.add_argument(
        "-p",
        "--prompt",
        metavar="TEXT",
        help="Headless one-shot prompt",
    )
    p.add_argument("--model", metavar="ID", help=f"model id (default: {DEFAULT_MODEL})")
    p.add_argument(
        "--image",
        action="append",
        default=[],
        metavar="PATH",
        dest="images",
        help="attach a local image (png/jpeg/gif/webp) to the first user "
        "message as a native vision block; repeatable",
    )
    p.add_argument("--base-url", metavar="URL", help="provider base URL (default: OpenRouter)")
    p.add_argument(
        "--max-turns",
        type=int,
        default=None,
        metavar="N",
        help="turn budget (default: config general.max_turns or 90; "
        "<=0 = yolo, sin muro — el presupuesto de contexto sigue siendo el techo)",
    )
    p.add_argument(
        "--stall-repeats",
        type=int,
        default=None,
        metavar="N",
        help="same tool call (identical args) N turns in a row = dead loop, "
        "hard stop with stop_reason=stall (default: config general.stall_repeats "
        "or 3; 0 disables)",
    )
    p.add_argument(
        "--max-context",
        type=int,
        default=None,
        help=f"context window tokens for budget (default: config "
        f"provider.context_window o {DEFAULT_MAX_CONTEXT})",
    )
    p.add_argument(
        "--compact-model",
        metavar="ID",
        help=f"cheap model for compaction summaries (default: {DEFAULT_COMPACT_MODEL}; "
        "comma-separated list = fallback chain)",
    )
    p.add_argument(
        "--no-compact",
        action="store_true",
        help="disable compaction (budget_exceeded stops the loop immediately)",
    )
    p.add_argument(
        "--no-sandbox",
        action="store_true",
        help="disable the bwrap jail for the terminal tool (default: ON when bwrap exists)",
    )
    p.add_argument(
        "--sandbox-net",
        action=argparse.BooleanOptionalAction,
        default=None,
        dest="sandbox_net",
        help="allow/deny network inside the bwrap jail (--no-sandbox-net to deny; "
        "default: config sandbox.net or ON — paridad Hermes, SEC.1)",
    )
    p.add_argument(
        "--approve-tool",
        metavar="NAME",
        action="append",
        default=[],
        help="headless: pre-approve a tool for ASK permissions ('*' = all; default: NEVER yolo)",
    )
    p.add_argument(
        "--session-db",
        metavar="PATH",
        default=str(DEFAULT_SESSION_DB),
        help=f"SQLite session store path (default: {DEFAULT_SESSION_DB})",
    )
    p.add_argument(
        "--no-session",
        action="store_true",
        help="do not persist this run to the session store",
    )
    p.add_argument(
        "--continue",
        dest="continue_last",
        action="store_true",
        help="resume the most recent session (with -p: continue that conversation)",
    )
    p.add_argument(
        "--resume",
        metavar="SESSION_ID",
        help="resume a specific session by id",
    )
    p.add_argument(
        "--memory-dir",
        metavar="PATH",
        help="memory dir (default: ~/.local/share/tlamati/memory; project scope = .tlamati/memory)",
    )
    p.add_argument(
        "--no-memory",
        action="store_true",
        help="disable durable memory (no prefix injection, no memory tools)",
    )
    p.add_argument(
        "--dream",
        action="store_true",
        help="consolidate memory with a cheap model at session close (auto-dream, CC donor)",
    )
    p.add_argument(
        "--skillopt",
        action="store_true",
        help="Tarea 4: al cerrar la sesión, proponer mejoras de skills (modelo "
        "barato) cuando hubo fallos; las propuestas van a disco y NUNCA pisan "
        "la skill viva (gate de benchmark aparte). Config: skills.skillopt: true",
    )
    p.add_argument(
        "--skills-dir",
        metavar="PATH",
        action="append",
        default=[],
        help="extra skills directory (repeatable; hermes-compatible — e.g. "
        "--skills-dir ~/.hermes/skills migrates an existing library with 1 flag)",
    )
    p.add_argument(
        "--no-instructions",
        action="store_true",
        help="do not inject AGENTS.md/CLAUDE.md project instructions",
    )
    p.add_argument(
        "--workspace",
        metavar="NAME",
        help="force the active routing workspace (C6; default: first fnmatch of the task). "
        "Con --domain presente, se interpreta como el workspace DENTRO del dominio (C9)",
    )
    p.add_argument(
        "--domain",
        metavar="NAME",
        help="C9: dominio activo (p.ej. archviz) — selección explícita que gana "
        "sobre routing.md; requiere --workspace; menú interactivo en TUI sin flags",
    )
    p.add_argument(
        "--no-domains",
        action="store_true",
        help="C9: desactivar dominios (sin menú en la TUI, sin resolución de flags)",
    )
    p.add_argument(
        "--no-routing",
        action="store_true",
        help="disable .tlamati/routing.md workspace routing",
    )
    p.add_argument(
        "--audit-db",
        metavar="PATH",
        help=f"audit ledger SQLite path (default: {DEFAULT_AUDIT_DB})",
    )
    p.add_argument(
        "--no-audit",
        action="store_true",
        help="disable the audit ledger for this run",
    )
    p.add_argument(
        "--plan-mode",
        action="store_true",
        help="start the run in plan-mode (explore→approve→execute; write/terminal "
        "DENIED until the user approves a plan; mutually exclusive with --approve-tool '*')",
    )
    p.add_argument(
        "--no-subagents",
        action="store_true",
        help="disable the delegate_task tool (D1 subagents)",
    )
    p.add_argument(
        "--plugins-dir",
        metavar="PATH",
        action="append",
        default=[],
        help="extra plugins directory (repeatable; *.py modules with register(hooks))",
    )
    p.add_argument(
        "--no-plugins",
        action="store_true",
        help="disable plugin discovery (the internal audit plugin is NEVER disabled)",
    )
    p.add_argument(
        "--mcp-config",
        metavar="PATH",
        help="override yaml file with an 'mcp:' section "
        "(default: tlamati.yaml / ~/.config/tlamati/config.yaml)",
    )
    p.add_argument(
        "--no-mcp",
        action="store_true",
        help="disable MCP servers for this run (kill switch)",
    )
    p.add_argument("--quiet", action="store_true", help="suppress streaming output")
    p.add_argument(
        "--json",
        action="store_true",
        help="E2: machine mode — JSONL events on stdout (one JSON object per "
        "line, final `result` event) + honest exit codes, for CI/scripts",
    )
    p.add_argument(
        "cmd",
        nargs="?",
        choices=["sessions", "audit", "model", "memory", "doctor", "update"],
        help=(
            "'sessions' = list stored sessions; 'audit' = read the audit ledger; "
            "'model' = wizard interactivo proveedor->modelo->config (no LLM, free); "
            "'memory status' = uso de MEMORY.md/USER.md + entradas frías (M8b, no LLM); "
            "'doctor' = diagnóstico de instalación: config, API key, proveedor, deps; "
            "'update' = actualizar tlamati desde el repo git vía uv (no LLM, free)"
        ),
    )
    p.add_argument(
        "cmd2",
        nargs="?",
        help="sub-acción del subcomando (p.ej. 'status' para 'memory')",
    )
    p.add_argument("--session", metavar="ID", help="session id for `tlamati audit`")
    return p


def _ledger_wrapper(ledger: Ledger | None, quiet: bool, emitter: JsonlEmitter | None = None) -> Any:
    """on_event que alimenta el ledger (turno + costos) y luego publica.

    E2: con emitter (--json), los eventos salen como JSONL a stdout y el
    printer humano se omite por completo (stdout es EXCLUSIVO del stream).
    Sin emitter, comportamiento idéntico al pre-E2."""
    printer = _printer(quiet)

    def on_event(kind: str, data: dict[str, Any]) -> None:
        if ledger is not None and kind == "turn_end":
            ledger.turn = data["turn"]
            u = data["usage"]
            ledger.record_turn_cost(
                turn=data["turn"],
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read=u.cache_read_tokens,
                cost_usd=u.cost_usd,
            )
        if emitter is not None:
            emitter.emit(kind, data)
        else:
            printer(kind, data)

    return on_event


def _run_audit(args: argparse.Namespace) -> int:
    db = Path(args.audit_db) if args.audit_db else DEFAULT_AUDIT_DB
    if not db.is_file():
        print(f"tlamati audit: no existe el ledger {db} (¿corriste tlamati -p?)", file=sys.stderr)
        return 2
    if not args.session:
        sessions = Ledger.list_sessions(db)
        if not sessions:
            print("tlamati audit: ledger vacío.", file=sys.stderr)
            return 2
        print(f"sesiones en {db}:")
        for sid, n, ts in sessions[:20]:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
            print(f"  {sid}  eventos={n}  último={when}")
        print("usa: tlamati audit --session <id>")
        return 0
    events, costs = Ledger.read_session(db, args.session)
    if not events and not costs:
        print(f"tlamati audit: sesión {args.session!r} no encontrada en {db}", file=sys.stderr)
        return 2
    print(f"== auditoría sesión {args.session} ({len(events)} eventos) ==")
    for e in events:
        t = time.strftime("%H:%M:%S", time.localtime(e.ts))
        flags = "".join(
            f for f, on in ((" E", e.is_error), (" U", e.untrusted), (" T", e.truncated)) if on
        )
        print(f"[{t}] t{e.turn} {e.decision:<13} {e.tool} {e.args_json[:100]}{flags}")
        if e.result_sha256:
            print(f"         sha256={e.result_sha256[:16]}…")
    if costs:
        tin = sum(c.input_tokens for c in costs)
        tout = sum(c.output_tokens for c in costs)
        tcr = sum(c.cache_read for c in costs)
        print(f"-- turnos={len(costs)} tokens: in={tin} out={tout} cache_read={tcr}")
    return 0


def _headless_approver(approved_tools: list[str]) -> Any:
    """Approver headless (B4): aprueba SOLO tools pre-aprobadas con
    --approve-tool (o '*' = todas). Lista vacía = nada se aprueba → ASK
    devuelve error honesto. Default NUNCA yolo (GUIA §B4). El TUI de Fase E
    traerá el prompt interactivo real."""
    allow_all = "*" in approved_tools
    allowed = set(approved_tools)

    async def approver(name: str, args: dict[str, Any]) -> bool:
        if allow_all or name in allowed:
            print(f"[policy] tool {name!r} pre-aprobada vía --approve-tool", file=sys.stderr)
            return True
        return False

    return approver


def _printer(quiet: bool) -> Any:
    def on_event(kind: str, data: dict[str, Any]) -> None:
        if quiet:
            return
        if kind == "text":
            print(data["text"], end="", flush=True)
        elif kind == "tool_run":
            args = str(data["args"])
            print(f"\n[tool] {data['name']} {args[:160]}", file=sys.stderr, flush=True)
        elif kind == "tool_result" and data.get("is_error"):
            print("[tool] ERROR (ver transcript)", file=sys.stderr, flush=True)
        elif kind == "turn_end":
            u = data["usage"]
            print(
                f"\n[turn {data['turn']}] in={u.input_tokens} out={u.output_tokens}",
                file=sys.stderr,
                flush=True,
            )
        elif kind == "budget":
            print(data["breakdown"], file=sys.stderr, flush=True)
        elif kind == "handoff_notice":
            print(
                f"[handoff-reset] aviso: {data['tokens']} tokens ≥ umbral "
                f"{data['threshold']} — el modelo escribe el handoff en "
                f"{data['path']} y la sesión se compacta a cero",
                file=sys.stderr,
                flush=True,
            )
        elif kind == "compaction":
            print(
                f"[compaction] micro={data['microcompacted']} "
                f"resumidos={data['summarized']} "
                f"tokens {data['tokens_before']}→{data['tokens_after']}"
                + (
                    f" (resumen FALLÓ → dump en {data['dump_path']})"
                    if data["summary_failed"] and data.get("dump_path")
                    else (" (resumen FALLÓ: ventana nueva)" if data["summary_failed"] else "")
                ),
                file=sys.stderr,
                flush=True,
            )

    return on_event


async def _run_headless(args: argparse.Namespace) -> int:
    # E2: modo máquina. stdout = EXCLUSIVO del stream JSONL; stderr sigue
    # humano. Los exit codes honestos (core/json_events.py) aplican SOLO con
    # --json — el modo humano conserva 0/1/2 (contrato pre-E2 intacto).
    emitter: JsonlEmitter | None = JsonlEmitter() if args.json else None
    # C5 (gemini regla 7): plan-mode y YOLO son mutuamente exclusivos — fail
    # fast al parsear, nunca en caliente.
    if args.plan_mode and "*" in args.approve_tool:
        msg = (
            "tlamati: --plan-mode y --approve-tool '*' son mutuamente exclusivos "
            "(el plan-mode requiere aprobación humana real de los planes)"
        )
        print(msg, file=sys.stderr)
        if emitter is not None:
            emitter.emit_error("args", msg)
        return EXIT_USAGE
    cfg = load_config()
    cfg_provider = cfg.get("provider") or {}
    model = args.model or cfg_provider.get("model") or DEFAULT_MODEL
    base_url = args.base_url or cfg_provider.get("base_url") or DEFAULT_BASE_URL
    api_key = _resolve_api_key(cfg_provider)
    max_turns, stall_repeats = resolve_turn_limits(cfg, args)
    # s23: ventana de contexto resuelta UNA vez (flag > provider.context_window
    # > default) — budget, subagentes e init event ven el MISMO número.
    ctx_window = resolve_context_window(cfg, args.max_context)
    # T1: detector cuasi-stall (config stall.*); headless NO pasa quasi_ask →
    # al umbral de ASK degrada a corte honesto stop_reason=stall.
    quasi_stall = resolve_quasi_stall(cfg)
    if emitter is not None:
        # Primer evento del stream: qué corrida es esta (consumidor de CI).
        emitter.emit(
            "init",
            {
                "model": model,
                "base_url": base_url,
                "cwd": str(Path.cwd()),
                "max_turns": max_turns,
                "max_context": ctx_window,
                "version": __version__,
            },
        )
    if not api_key:
        msg = _api_key_missing_message(cfg_provider)
        print(msg, file=sys.stderr)
        if emitter is not None:
            emitter.emit_error("api_key", msg)
        return EXIT_USAGE

    # C1: session store — persist during the run (crash-safe, ledger lesson).
    store: SessionStore | None = None
    session_id: str | None = None
    resumed_history: list[Any] = []
    resumed_seqs: list[Any] = []
    if not args.no_session:
        store = SessionStore(args.session_db)
        if store.broken:
            print(f"[session] aviso: {store.broken} — corrida SIN persistir", file=sys.stderr)
            store = None
        else:
            resume_id = args.resume or (store.latest_session_id() if args.continue_last else None)
            if resume_id is not None:
                loaded = store.load_session(resume_id)
                if loaded is None:
                    print(f"[session] no existe la sesión {resume_id!r}", file=sys.stderr)
                    if emitter is not None:
                        emitter.emit_error("session", f"no existe la sesión {resume_id!r}")
                    store.close()
                    return EXIT_USAGE
                session_id = resume_id
                resumed_history = loaded.messages
                resumed_seqs = loaded.history_seqs
                print(
                    f"[session] retomando {resume_id} ({len(loaded.messages)} mensajes previos)",
                    file=sys.stderr,
                )
            if session_id is None:
                session_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
                store.create_session(
                    session_id,
                    cwd=str(Path.cwd()),
                    model=model,
                    first_prompt=args.prompt or "",
                )

    # Fix s22 (casa03): tope de salida configurable. 8192 hardcodeado cortaba
    # turnos largos (stop=max_tokens) y el loop moría a mitad de tarea.
    max_output = int(cfg_provider.get("max_output_tokens") or 8192)
    provider = OpenAICompat(model=model, base_url=base_url, api_key=api_key, max_tokens=max_output)
    # SEC.1: flag > config sandbox.* > default (enabled=True, net=True).
    sandbox, sandbox_net = resolve_sandbox(cfg, args)
    if sandbox and not bwrap_available():
        print(
            "tlamati: bwrap NO instalado — el terminal correrá SIN sandbox "
            "(instalalo con: sudo apt install bubblewrap)",
            file=sys.stderr,
        )
    try:
        policy = Policy(
            PolicyConfig.from_dict(cfg.get("permissions")),
            plan_state=(plan_state := PlanState(active=args.plan_mode)),
        )
    except ValueError as e:
        msg = f"tlamati: configuración de permisos inválida: {e}"
        print(msg, file=sys.stderr)
        if emitter is not None:
            emitter.emit_error("policy", msg)
        return EXIT_USAGE
    ledger: Ledger | None = None
    if not args.no_audit:
        # Merge B5+C1: el ledger reutiliza el session_id del store; sin store
        # (--no-session) genera el suyo con el mismo formato TIMESTAMP-uuid8.
        if session_id is None:
            session_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        db = Path(args.audit_db) if args.audit_db else DEFAULT_AUDIT_DB
        try:
            ledger = Ledger(db, session_id)
        except sqlite3.Error as e:  # auditoría rota no impide correr
            print(
                f"tlamati: ledger de auditoría no disponible ({e}); sigo sin auditoría",
                file=sys.stderr,
            )
    tool_list = make_tools(Path.cwd(), sandbox=sandbox, sandbox_net=sandbox_net)

    # C2: durable memory — prefix injection + tools (skipped with --no-memory).
    mem_store: MemoryStore | None = None
    # C8: referencias del cableado de skills (para el cierre: dream + judge).
    skill_library: SkillLibrary | None = None
    skill_user_root: Path | None = None
    system_prompt = str(cfg.get("system_prompt") or DEFAULT_SYSTEM)

    # Sesión 25 (dogfooding #3): bloque ambiental — el modelo debe saber que
    # SÍ ve el filesystem y dónde están Desktop/Documents REALES (WSL: /mnt).
    # SEC.3: también debe SABER si su terminal tiene red (dogfood #4:
    # capacidad sin orden = "no puedo" mentiroso). net efectiva = sandbox_net
    # or not sandbox (misma semántica que produces_untrusted, terminal.py).
    # Estático por corrida (cwd+home+sandbox fijos) → prefijo cacheable
    # byte-estable.
    from tlamati.env_info import environment_block

    system_prompt += "\n\n" + environment_block(Path.cwd(), net=sandbox_net or not sandbox)

    # C4: project instructions (AGENTS.md/CLAUDE.md) — outermost first,
    # versioned by content hash so the cacheable prefix is stable.
    # NIVEL 1a (dogfood #6): si la sesión arranca FUERA del repo, las reglas
    # del repo que el agente toque después se inyectan TARDÍAMENTE como
    # recordatorio en el tool result (mensaje nuevo; prefijo intacto).
    late_instr = None
    if not args.no_instructions:
        instr = load_instructions(Path.cwd())
        if instr.found:
            system_prompt += render_for_prompt(instr)
            print(
                f"[instrucciones] {len(instr.sources)} archivo(s) v:{instr.version}",
                file=sys.stderr,
            )
        from tlamati.context.late_instructions import LateInstructions

        late_instr = LateInstructions(
            Path.cwd(),
            prefix_versions=frozenset({instr.version}) if instr.found else frozenset(),
        )

    # C9 (handoff 11-dic, Parte 3): DOMINIOS — selección explícita por flags
    # en headless (el menú interactivo vive en la TUI, main()). La selección
    # de dominio GANA sobre routing.md: si hay dominio activo, routing no se
    # consulta. Fail-soft: sin domains.yaml o combinación inexistente →
    # aviso y arranque normal (catálogo completo + routing).
    from tlamati.context.domains import (
        load_domains,
        resolve_explicit,
    )
    from tlamati.context.domains import (
        render_for_prompt as render_domains_for_prompt,
    )

    domain_sel = None
    if not args.no_domains and args.domain:
        domains = load_domains(Path.cwd())
        if args.workspace:
            domain_sel = resolve_explicit(domains, args.domain, args.workspace)
            if domain_sel is None:
                known = (
                    ", ".join(
                        f"{d.name}/{{{', '.join(w.name for w in d.workspaces)}}}" for d in domains
                    )
                    or "(ninguno)"
                )
                print(
                    f"[dominios] aviso: combinación {args.domain}/{args.workspace} "
                    f"no existe. Disponibles: {known}",
                    file=sys.stderr,
                )
        else:
            print(
                "[dominios] aviso: --domain requiere --workspace — sin workspace "
                "se ignora el dominio y sigue routing.md (C6)",
                file=sys.stderr,
            )
    if domain_sel is not None:
        system_prompt += render_domains_for_prompt(domain_sel)
        print(
            f"[dominios] {domain_sel.domain.name}/{domain_sel.workspace.name} "
            f"v:{domain_sel.version} (skills: {', '.join(domain_sel.workspace.skills) or '—'})",
            file=sys.stderr,
        )

    # C6: routing.md (workspaces) — AFTER instructions in the prefix (stable
    # order, append-only) and BEFORE volatile blocks (memory/skills), so the
    # cacheable prefix only changes when routing.md or the active context
    # changes. Sin routing.md → prefijo byte-idéntico a pre-C6 (cache sagrada).
    routing = Routing(
        source=None,
        project_root=None,
        workspaces=(),
        active=None,
        table="",
        context_block="",
        version="",
    )
    if domain_sel is None and not args.no_routing:
        routing = load_routing(Path.cwd(), task=args.prompt, workspace=args.workspace or "")
        if routing.found:
            system_prompt += render_routing_for_prompt(routing)
            active_name = routing.active.name if routing.active else "—"
            print(f"[routing] workspace={active_name} v:{routing.version}", file=sys.stderr)
        if routing.error:
            print(f"[routing] aviso: {routing.error}", file=sys.stderr)

    if not args.no_memory:
        mem_dir = Path(args.memory_dir) if args.memory_dir else default_memory_dir()
        try:
            _probe_store = MemoryStore(mem_dir)
            seed_if_empty(_probe_store)
            live = [
                *_probe_store.load("memory").entries,
                *_probe_store.load("user").entries,
            ]
            mem_store = MemoryStore(mem_dir, meta=open_meta(mem_dir, live))
            mem_block = mem_store.render_for_prompt()
            if mem_block:
                system_prompt = (
                    system_prompt + "\n\n# MEMORIA DURABLE (leída al inicio; usa el tool `memory` "
                    "para actualizarla)\n" + mem_block
                )
            tool_list.extend(make_memory_tools(mem_store))
        except OSError as e:
            print(f"[memory] aviso: {e} — corrida SIN memoria", file=sys.stderr)
            mem_store = None

    # C7: session_search — memoria episódica sobre el sessions.db existente.
    # Capability sin orden: el tool existe ($0 si no se usa); NO hay guidance
    # agresiva en el prefijo (regla del fundador 20-nov: las acciones masivas
    # cuestan; hermes obliga a cargar y por eso es caro).
    if store is not None:
        from tlamati.session.search import make_session_search_tools

        tool_list.extend(make_session_search_tools(store.path))

    # C3: skills — catalog into prefix, bodies on demand via skill_view.
    # 08-dic (auditoría ryders): además del catálogo voluntario, el
    # SkillTriggerInjector inyecta destilados POR GATILLO al tocar el dominio
    # de una skill (fix de presencia, pedido del fundador). Advisory: se
    # adjunta al tool result, el prefijo cacheable no se toca.
    from tlamati.memory.skill_triggers import SkillTriggerInjector

    skill_trigger: SkillTriggerInjector | None = None
    if not args.no_memory:
        cfg_skills = cfg.get("skills") or {}
        extra_dirs = [
            Path(os.path.expanduser(str(d)))
            for d in list(args.skills_dir) + list(cfg_skills.get("extra_dirs") or [])
        ]
        try:
            roots_now = default_skill_roots(Path.cwd(), extra_dirs)
            library = SkillLibrary(roots_now)
            user_root_now = user_skill_root(roots_now)
            skill_library, skill_user_root = library, user_root_now
            # C6: el workspace activo puede cablear skills just-in-time (capa 2).
            # El filtro es por workspace = ESTABLE por corrida (nunca por turno),
            # así el prefijo cacheable no varía entre turnos (regla research/03).
            # C9: con dominio activo, el allowlist viene del workspace del
            # dominio (la selección explícita gana sobre routing.md).
            if domain_sel is not None:
                ws_skills: tuple[str, ...] = domain_sel.workspace.skills
            else:
                ws_skills = routing.active.skills if routing.active else ()
            # C7: authoring SIEMPRE se ofrece (librería vacía = precisamente
            # cuando más se necesita destilar). El bloque # SKILLS ahora existe
            # aunque el catálogo esté vacío: la regla de destilado es lo que
            # convierte "sesión cara" en skill — sin ella el ritual se perdía.
            system_prompt += (
                "\n\n# SKILLS\n"
                + (
                    library.catalog_text(only=ws_skills or None)
                    if library.catalog()
                    else "(librería vacía — aún)"
                )
                + SKILL_DISTILL_RULE
            )
            # 08-dic: SkillTriggerInjector — destilados por gatillo + skills
            # del workspace activo AUTO-INYECTADAS al arranque (C6 ya filtraba
            # el catálogo; ahora además el cuerpo destilado entra al prefijo,
            # estable por corrida — cache sagrada intacta).
            skill_trigger = SkillTriggerInjector(library)
            if ws_skills:
                system_prompt += skill_trigger.preload(list(ws_skills))
            # T1 (handoff 11-dic): AUTO-CARGA — el harness decide cuáles skills
            # son relevantes para el prompt inicial y las inyecta COMPLETAS,
            # sin depender de que el modelo llame skill_view (Qwen no lo hace:
            # medido 26/57 sesiones). Cuerpo completo (no destilado): la skill
            # es el procedimiento entero. Las del workspace ya entraron por
            # preload (skip evita duplicar). Estable por corrida: misma
            # librería + mismo prompt = mismo prefijo (cache sagrada intacta).
            # NO reemplaza al TriggerInjector (pitfall #3): esto es para el
            # arranque; el trigger sigue para skills relevantes a mitad de sesión.
            if args.prompt:
                auto_skills = library.resolve_relevant(args.prompt, limit=3, skip=ws_skills or ())
                for sk in auto_skills:
                    try:
                        body = sk.path.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue  # fail-soft: skill ilegible no rompe el arranque
                    system_prompt += (
                        f"\n\n# SKILL AUTO-CARGADA (relevante para el prompt): "
                        f"{sk.name}\n" + body[:MAX_BODY_CHARS]
                    )
                    skill_trigger.mark_loaded(sk.name)  # no re-disparar por trigger
                if auto_skills:
                    print(
                        "[skills] auto-carga: " + ", ".join(s.name for s in auto_skills),
                        file=sys.stderr,
                    )
            # T3 (handoff 11-dic): aviso de skills sin triggers declarados
            # (solo el catálogo/auto-carga las puede descubrir). A stderr para
            # no contaminar el stream JSON/headless. Con T1 activa es menos
            # crítico, pero sigue siendo señal útil de authoring incompleto.
            missing_triggers = library.skills_without_triggers()
            if missing_triggers:
                shown = ", ".join(missing_triggers[:8])
                extra = f" (+{len(missing_triggers) - 8} más)" if len(missing_triggers) > 8 else ""
                print(
                    f"[skills] aviso: {len(missing_triggers)} skill(s) sin "
                    f"triggers declarados: {shown}{extra}",
                    file=sys.stderr,
                )
            tool_list.extend(make_skill_tools(library))
            tool_list.extend(
                make_skill_authoring_tools(
                    library,
                    user_root_now,
                    {"session_id": session_id, "cwd": str(Path.cwd())},
                )
            )
        except OSError as e:
            print(f"[skills] aviso: {e} — corrida SIN skills", file=sys.stderr)

    # C5+E3c plan-mode: las plan tools SOLO se ofrecen cuando un humano pidió
    # plan-mode explícito (--plan-mode). En headless sin plan-mode, exit_plan_mode
    # es fail-closed por diseño (regla de oro C5: no hay aprobador humano) → la
    # puerta es un callejón sin salida: en la run2 del bench el modelo entró SOLO
    # a plan-mode, quedó encerrado y quemó los 50 turnos (trampa plan-mode,
    # EVALS.md). Fix E3c: no ofrecer una puerta sin salida — el arnés deja de
    # anunciar las tools cuando nadie puede aprobar. Con --plan-mode explícito,
    # exit sigue fail-closed (la regla de oro NO se relaja: solo se retira la
    # oferta, nunca la protección). El bloque de prompt va condicionado con las
    # tools para que el prefijo no mienta; dentro del MISMO modo el prefijo
    # sigue siendo byte-estable (cache sagrada intacta).
    if args.plan_mode:
        system_prompt += PLAN_MODE_PROMPT
        tool_list.extend(make_plan_tools(Path.cwd(), plan_state, plan_approver=None))
    else:
        print(
            "[plan] tools de plan no ofrecidas: corrida headless sin aprobador humano",
            file=sys.stderr,
        )
    # D2 plugins: descubrimiento fail-soft (entry-points + usuario + proyecto +
    # --plugins-dir). NO tocan el prefijo (invisibles al modelo, cache sagrada).
    # El plugin INTERNO de auditoría se registra en el Registry (B5 no opcional).
    # Se crean ANTES del bloque D1: el subagente HEREDA los hooks (la escalera
    # solo endurece — un veto de plugin aplica también dentro del hijo).
    hooks = HookRegistry()
    if not args.no_plugins:
        cfg_plugins = cfg.get("plugins") or {}
        extra_plugin_dirs = [
            Path(os.path.expanduser(str(d)))
            for d in list(args.plugins_dir) + list(cfg_plugins.get("extra_dirs") or [])
        ]
        plugin_report = load_plugins(hooks, project_root=Path.cwd(), extra_dirs=extra_plugin_dirs)
        print(
            f"[plugins] {len(plugin_report.loaded)} cargado(s), "
            f"{len(plugin_report.failed)} fallido(s)",
            file=sys.stderr,
        )

    # D1 subagentes: bloque de prompt ESTÁTICO tras el de plan-mode (prefijo
    # byte-estable) y tool AL FINAL del orden (append-only, cache sagrada).
    # En plan-mode la tool queda DENEGADA sola (fuera de la whitelist C5).
    if not args.no_subagents:
        system_prompt += DELEGATE_PROMPT_BLOCK
        sub_cfg = SubagentConfig.from_dict(cfg.get("subagent"), parent_context=ctx_window)
        # Snapshot ANTES del append: los candidatos del hijo NUNCA incluyen
        # delegate_task (profundidad 1 por construcción, no solo por filtro).
        parent_tools = list(tool_list)
        tool_list.append(
            make_delegate_tool(
                provider,
                tool_candidates=lambda: list(parent_tools),
                config=sub_cfg,
                ledger=ledger,
                hooks=hooks,
            )
        )
    if plan_state.active:
        print(
            "[plan-mode] corrida en PLAN-MODE: escritura/terminal DENEGADAS "
            "hasta aprobar un plan (sin aprobador interactivo, exit falla cerrado)",
            file=sys.stderr,
        )

    # D3 MCP: servidores SOLO declarados en config (--mcp-config override).
    # Tools AL FINAL del tool_list (append-only tras delegate_task, orden
    # estable por (servidor, tool) — cache sagrada). OJO: a diferencia de los
    # plugins D2, las tools MCP SÍ cambian el prefijo (son visibles al modelo):
    # añadir/quitar servidores invalida caché — esperado, es configuración de
    # corrida, estable DENTRO de la corrida. Fail-soft: servidor caído = aviso
    # honesto + corrida sin él. ASK + produces_untrusted innegociables.
    mcp_clients: list[Any] = []
    mcp_errors: list[tuple[str, str]] = []
    if not args.no_mcp:
        servers, mcp_config_errors = resolve_mcp_servers(cfg, args.mcp_config)
        for why in mcp_config_errors:
            print(f"[mcp] aviso de config: {why}", file=sys.stderr)
        if servers:
            mcp_report = await load_mcp_servers(servers)
            mcp_clients = list(mcp_report.clients)
            tool_list.extend(mcp_report.tools)
            mcp_errors = list(mcp_report.errors)

    # Cliente #1 (03-dic): el modelo confabuló sobre sus conexiones MCP porque
    # el harness nunca le dijo la verdad de la sesión. Inyectar el estado real
    # (tools mcp__* cargadas + servidores fallidos) mata la alucinación de raíz.
    from tlamati.mcp.client import status_prompt_block

    system_prompt += "\n\n" + status_prompt_block(
        [t.name for t in tool_list],
        mcp_errors,
        server_names=[c.config.name for c in mcp_clients],
    )

    tools = Registry(
        tool_list,
        approver=_headless_approver(args.approve_tool),
        policy=policy,
        ledger=ledger,
        hooks=hooks,
        late_instructions=late_instr,
        skill_triggers=skill_trigger,
    )
    budget = Budget(max_context_tokens=ctx_window)

    compactor: Compactor | None = None
    summarizer: ModelSummarizer | None = None
    if not args.no_compact:
        cfg_compact = cfg.get("compaction") or {}
        chain = args.compact_model or cfg_compact.get("model") or DEFAULT_COMPACT_MODEL
        summarizer = ModelSummarizer(
            [
                OpenAICompat(
                    model=m.strip(),
                    base_url=base_url,
                    api_key=api_key,
                    max_tokens=int((cfg.get("provider") or {}).get("max_output_tokens") or 8192),
                )
                for m in str(chain).split(",")
                if m.strip()
            ]
        )
        compactor = Compactor(
            CompactionConfig(
                enabled=resolve_compaction_enabled(cfg),
                summary_at_tokens=resolve_summary_trigger(cfg),
                checkpoint_turns=resolve_checkpoint_turns(cfg),
                reset_recent=resolve_reset_recent(cfg),
                anchor_file=resolve_anchor_file(cfg),
                anchor_only=resolve_anchor_only(cfg),
                handoff_reset=resolve_handoff_reset(cfg),
                # Red de seguridad DENTRO del modo handoff-reset: si el
                # estimate local cruza el duro (95%) antes de que el handoff
                # exista, el camino viejo (ancla/dump) corre IGUAL — jamás
                # morir budget_exceeded con el modo nuevo activo.
                handoff_at_ratio=resolve_handoff_ratio(cfg),
                handoff_dir=resolve_handoff_dir(cfg),
            ),
            summarizer,
            # F1: los hechos cerrados de STICKY.md viajan literales en cada
            # marker de compactación (el summarizer nunca los ve ni los
            # parafrasea). Sin store de memoria o sin entradas → cadena vacía.
            sticky_block=mem_store.sticky_block() if mem_store is not None else "",
        )

    run_messages: list[Message] = []

    # Vision v2.1: --image carga píxeles ANTES del loop; un path roto o un
    # binario que no es imagen aborta la corrida con el motivo visible
    # (mejor que arrancar ciego sin la imagen que el usuario pidió mostrar).
    cli_images: tuple[Any, ...] = ()
    if args.images:
        from tlamati.core.images import load_image as _load_image

        img_blocks = []
        for img_path in args.images:
            try:
                img_blocks.append(_load_image(Path(os.path.expanduser(img_path))))
            except ValueError as e:
                print(f"tlamati: --image falló: {e}", file=sys.stderr)
                return 2
        cli_images = tuple(img_blocks)

    def _persist(m: Any) -> int | None:
        run_messages.append(m)
        if store is not None and session_id is not None:
            return store.append_message(session_id, m)
        return None

    def _persist_summary(from_seq: int, to_seq: int, text: str) -> None:
        # T2: cierre del circuito append-only — la compactación reemplazó el
        # rango de seqs por un resumen; la tabla summaries lo registra y
        # load_session reconstruye la misma history al retomar.
        if store is not None and session_id is not None:
            store.record_summary(session_id, from_seq, to_seq, text, model=model)

    result: LoopResult = await run_loop(
        provider,
        system=system_prompt,
        # Decisión #3 (handoff C5): el ESTADO dinámico viaja en el primer
        # mensaje, nunca en el prefijo (prefijo byte-estable = cache sagrada).
        user_prompt=(
            args.prompt
            if not plan_state.active
            else "[ESTÁS EN PLAN-MODE ACTIVO desde el inicio de esta corrida: "
            "solo exploración y save_plan; escritura/terminal DENEGADAS hasta "
            "que exit_plan_mode sea aprobado.]\n\n" + args.prompt
        ),
        tools=tools,
        budget=budget,
        max_turns=max_turns,
        stall_repeats=stall_repeats,
        quasi_stall=quasi_stall,
        on_event=_ledger_wrapper(ledger, args.quiet, emitter),
        compactor=compactor,
        history=resumed_history or None,
        history_seqs=resumed_seqs or None,
        on_message=_persist,
        on_summary=_persist_summary,
        user_images=cli_images,
    )

    # D3: cierre limpio de servidores MCP al terminar la corrida (terminate →
    # wait → kill). Un servidor colgado NUNCA cuelga la corrida (nunca raise).
    if mcp_clients:
        await close_mcp(mcp_clients)

    # T3 headless: al topar el muro, resumen final de estado si el
    # presupuesto lo permite (nunca colgar esperando input — el handler
    # interactivo NO se pasa en headless). Fallo del summarizer = degradación
    # silenciosa: el stop_reason max_turns ya es honesto por sí solo.
    if result.stop_reason == "max_turns" and summarizer is not None:
        summary, _summary_usage = await summarizer.summarize(
            "La corrida topó el límite de turnos. Resume en cristiano qué se "
            "hizo, qué falta y dónde quedó el trabajo:\n\n"
            + "\n".join(f"{m.role}: {m.content}" for m in result.history if m.content)[-60_000:]
        )
        if summary:
            print(f"[resumen de cierre]\n{summary}", file=sys.stderr)

    # C2/C8 auto-dream + skill judge: TODO despues del loop, nunca en el turno
    # caliente (CC donor). Judge corre siempre que la sesion toco skills (es el
    # gate de calidad del pipeline de datos); dream sigue opt-in con --dream.
    close_summarizer = summarizer
    if close_summarizer is None:
        cfg_compact = cfg.get("compaction") or {}
        chain = args.compact_model or cfg_compact.get("model") or DEFAULT_COMPACT_MODEL
        close_summarizer = ModelSummarizer(
            [
                OpenAICompat(
                    model=m.strip(),
                    base_url=base_url,
                    api_key=api_key,
                    max_tokens=int((cfg.get("provider") or {}).get("max_output_tokens") or 8192),
                )
                for m in str(chain).split(",")
                if m.strip()
            ]
        )
    skillopt_enabled = bool(args.skillopt) or bool((cfg.get("skills") or {}).get("skillopt"))
    close_report = await close_session(
        library=skill_library,
        user_root=skill_user_root,
        mem_store=mem_store,
        summarizer=close_summarizer,
        messages=run_messages,
        session_id=session_id or "headless",
        run_dream=bool(args.dream),
        # Tarea 4 (handoff 11-dic): skillopt al cierre — flag --skillopt o
        # config skills.skillopt: true. Las propuestas van a disco (carpeta
        # skillopt del user data), nunca pisan skills vivas.
        run_skillopt=skillopt_enabled,
        skillopt_dir=(cfg.get("skills") or {}).get("skillopt_dir"),
    )
    for line in close_report.human().splitlines():
        print(line, file=sys.stderr)

    if store is not None and session_id is not None:
        store.record_usage(session_id, result.turns, result.usage)
        store.finish_session(session_id, stop_reason=result.stop_reason, turns=result.turns)
        store.close()
        print(f"[session] {session_id}", file=sys.stderr)
    if emitter is not None:
        # E2: evento terminal SIEMPRE último — el consumidor de CI solo
        # necesita esta línea (+ el exit code del proceso) para decidir.
        emitter.emit("result", result_event(result, session_id=session_id, model=model))
        if emitter.broken:
            print(
                f"[json] aviso: stream roto ({emitter.broken}) — corrida intacta", file=sys.stderr
            )
        u2 = result.usage
        print(
            f"[fin] stop={result.stop_reason} turnos={result.turns} "
            f"tokens: in={u2.input_tokens} out={u2.output_tokens} "
            f"cache_read={u2.cache_read_tokens}",
            file=sys.stderr,
        )
        if result.error:
            print(f"[error] {result.error}", file=sys.stderr)
        if ledger is not None:
            ledger.close()
        return exit_code_for(result.stop_reason)
    if not args.quiet:
        print("", flush=True)
    u = result.usage
    print(
        f"[fin] stop={result.stop_reason} turnos={result.turns} "
        f"tokens: in={u.input_tokens} out={u.output_tokens} "
        f"cache_read={u.cache_read_tokens}",
        file=sys.stderr,
    )
    if result.error:
        print(f"[error] {result.error}", file=sys.stderr)
    if ledger is not None:
        if ledger.broken:
            print(f"[audit] ATENCIÓN: writes al ledger fallaron: {ledger.broken}", file=sys.stderr)
        print(
            f"[audit] sesión {session_id} — ver: tlamati audit --session {session_id}",
            file=sys.stderr,
        )
        ledger.close()
    return 0 if result.stop_reason in ("end_turn",) else 1


def _run_sessions(args: argparse.Namespace) -> int:
    """`tlamati sessions` — list stored sessions (free, no LLM)."""
    store = SessionStore(args.session_db)
    if store.broken:
        print(f"tlamati: {store.broken}", file=sys.stderr)
        return 2
    sessions = store.list_sessions()
    store.close()
    if not sessions:
        print("(sin sesiones guardadas)")
        return 0
    for s in sessions:
        print(s.human())
    return 0


def _fetch_openrouter_models(base_url: str, api_key: str) -> list[dict[str, Any]]:
    """Lista cruda de modelos del proveedor OpenAI-compatible (fail-loud)."""
    import httpx

    url = base_url.rstrip("/") + "/models"
    headers = {}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    resp = httpx.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    return list(data.get("data", data if isinstance(data, list) else []))


def _verify_api_key(base_url: str, api_key: str) -> str | None:
    """Valida la key DE VERDAD. Devuelve None si es válida, o el motivo del fallo.

    /models es público en OpenRouter: responde 200 con key inválida — por eso
    el doctor dio falso ✓ al cliente #1 mientras el chat hacía 401. GET /key
    sí exige key válida y no gasta tokens."""
    import httpx

    if "openrouter.ai" not in base_url:
        return None  # /key es específico de OpenRouter; en otros no hay forma gratis
    auth = "Bearer " + api_key
    try:
        resp = httpx.get(
            base_url.rstrip("/") + "/key",
            headers={"Authorization": auth},
            timeout=15,
        )
    except Exception as e:
        return f"no se pudo validar ({type(e).__name__}: {e})"
    if resp.status_code == 200:
        try:
            data = resp.json().get("data", {})
        except Exception:
            return None
        # Cliente #1 (03-dic, ronda 2): una MANAGEMENT/PROVISIONING key pasa
        # GET /key (200) pero OpenRouter la rechaza en /chat/completions con
        # 401 "User not found". Delatarla aquí evita el falso verde.
        if data.get("is_management_key") or data.get("is_provisioning_key"):
            return (
                "es una key ADMINISTRATIVA (management/provisioning): sirve para "
                "gestionar keys vía API pero NO para chat — /chat/completions la "
                "rechaza con 401 'User not found'. Crea una key NORMAL en "
                "https://openrouter.ai/settings/keys y ponla en el config"
            )
        return None
    if resp.status_code == 401:
        return (
            "RECHAZADA por OpenRouter (401 User not found): la key fue revocada, "
            "expiró o está mal copiada. Genera una nueva en https://openrouter.ai/keys "
            "y actualiza provider.api_key en ~/.config/tlamati/config.yaml"
        )
    return f"HTTP {resp.status_code} al validar la key"


# Familias "principales" que el wizard muestra por default (Enter), en orden de
# exhibición. La lista cruda de OpenRouter trae 400+ ids con variantes :batch,
# :free y routers (openrouter/auto) que solo hacen ruido — mismo patrón que el
# pitfall de las 80 tools: la lista completa sin curar ES el problema de UX.
_CURATED_VENDORS = [
    "anthropic",
    "openai",
    "google",
    "x-ai",
    "deepseek",
    "qwen",
    "moonshotai",
    "z-ai",
    "mistralai",
    "meta-llama",
    "nvidia",
]
_CURATED_PER_VENDOR = 4


def _curate_models(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Los N flags más recientes por familia principal, sin variantes.

    - descarta ids con ':' (:batch, :free, :extended) y routers openrouter/*;
    - agrupa por vendor de _CURATED_VENDORS y toma los más recientes (campo
      `created`) por familia;
    - si el endpoint no trae `created`, conserva el orden original del feed.
    """
    clean = [
        m
        for m in models
        if isinstance(m, dict)
        and m.get("id")
        and ":" not in str(m["id"])
        and not str(m["id"]).startswith("openrouter/")
        and "~" not in str(m["id"])
    ]
    by_vendor: dict[str, list[dict[str, Any]]] = {}
    for m in clean:
        vendor = str(m["id"]).split("/")[0]
        by_vendor.setdefault(vendor, []).append(m)
    out: list[dict[str, Any]] = []
    for vendor in _CURATED_VENDORS:
        fam = by_vendor.pop(vendor, [])
        if not fam:
            continue
        fam.sort(key=lambda m: int(m.get("created") or 0), reverse=True)
        out.extend(fam[:_CURATED_PER_VENDOR])
    # resto de vendors: 1 flag más reciente cada uno, por descubrimiento
    rest: list[dict[str, Any]] = []
    for fam in by_vendor.values():
        fam.sort(key=lambda m: int(m.get("created") or 0), reverse=True)
        rest.append(fam[0])
    rest.sort(key=lambda m: int(m.get("created") or 0), reverse=True)
    return out + rest[:8]


def _run_doctor() -> int:
    """`tlamati doctor` — diagnóstico de instalación sin gastar tokens.

    Nace del onboarding del primer cliente: la key "no conectaba" y no había
    forma de ver QUÉ rutas/config se estaban leyendo realmente. Verifica:
    config encontrada, resolución de API key (y su fuente), alcance del
    proveedor, deps opcionales (bwrap/rg/textual) y servidores MCP.
    """
    import shutil

    print("tlamati doctor\n")
    fallos = 0
    avisos = 0

    # 1. Config -----------------------------------------------------------------
    print("1) CONFIG")
    cfg_path: Path | None = None
    for p in CONFIG_PATHS:
        marca = "✓" if p.is_file() else "·"
        print(f"  {marca} {p}" + ("" if p.is_file() else "  (no existe)"))
        if p.is_file() and cfg_path is None:
            cfg_path = p
    if len(CONFIG_PATHS) > 1 and all(p.is_file() for p in CONFIG_PATHS[:2]):
        print(
            f"  ⚠ existen ambas: GANA {CONFIG_PATHS[0]} (cwd) — "
            f"{CONFIG_PATHS[1]} se ignora desde esta carpeta"
        )
        avisos += 1
    if cfg_path is None:
        print(f"  ⚠ ningún config: se usarán defaults. Crea {CONFIG_PATHS[-1]} o usa install.py")
        avisos += 1
    cfg = load_config()
    cfg_provider = cfg.get("provider") or {}
    model = str(cfg_provider.get("model") or DEFAULT_MODEL)
    base_url = str(cfg_provider.get("base_url") or DEFAULT_BASE_URL)
    print(f"  model: {model}\n  base_url: {base_url}")

    # 2. API key -----------------------------------------------------------------
    print("\n2) API KEY")
    api_key, fuente = _resolve_api_key_with_source(cfg_provider)
    if api_key:
        print(f"  ✓ key resuelta (fuente: {fuente}, {len(api_key)} chars)")
        if fuente == "~/.hermes/.env":
            print(
                "  ⚠ proviene del fallback DEV (~/.hermes/.env). En otra máquina"
                " no existirá: ponla en el config o en OPENROUTER_API_KEY"
            )
            avisos += 1
    else:
        print("  ✗ SIN key. " + _api_key_missing_message(cfg_provider).split("\n", 1)[1])
        fallos += 1

    # 3. Proveedor -----------------------------------------------------------------
    print("\n3) PROVEEDOR")
    if api_key:
        problema = _verify_api_key(base_url, api_key)
        if problema:
            print(f"  ✗ {problema}")
            fallos += 1
        else:
            print("  ✓ la key es aceptada por el proveedor")
        try:
            models = _fetch_openrouter_models(base_url, api_key)
            ids = {str(m.get("id")) for m in models if isinstance(m, dict)}
            print(f"  ✓ {base_url} responde ({len(ids)} modelos)")
            if model in ids:
                print(f"  ✓ el modelo '{model}' existe en el catálogo")
            elif ids:
                print(
                    f"  ✗ el modelo '{model}' NO está en el catálogo — la corrida"
                    " fallará. Elige otro con: tlamati model"
                )
                fallos += 1
        except Exception as e:
            print(f"  ✗ no pude contactar {base_url}: {type(e).__name__}: {e}")
            fallos += 1
    else:
        print("  · omitido (sin key)")

    # 4. Dependencias -----------------------------------------------------------------
    print("\n4) DEPENDENCIAS")
    for nombre, proposito in (
        ("bwrap", "sandbox del tool terminal (sin él: sin jaula)"),
        ("rg", "search_files (sin él: degrade honesto)"),
    ):
        ruta = shutil.which(nombre)
        print(f"  {'✓' if ruta else '⚠'} {nombre}: {ruta or 'no instalada — ' + proposito}")
        if not ruta:
            avisos += 1
    try:
        import textual  # noqa: F401

        print("  ✓ textual (TUI) instalado")
    except ModuleNotFoundError:
        print("  ⚠ textual no instalado — la TUI no abrirá. Fix: pip install 'tlamati[tui]'")
        avisos += 1

    # 5. MCP -----------------------------------------------------------------
    servidores, errores = resolve_mcp_servers(cfg, None)
    if servidores or errores:
        print("\n5) SERVIDORES MCP")
        for s in servidores:
            print(f"  · {s.name}: {getattr(s, 'url', getattr(s, 'command', '?'))}")
        for err in errores:
            print(f"  ✗ {err}")
            fallos += 1
        print("  (un MCP caído cuelga la TUI al arrancar: verifica que el endpoint esté vivo)")

    print()
    if fallos:
        print(f"RESULTADO: ✗ {fallos} fallo(s), {avisos} aviso(s) — arregla los fallos arriba")
        return 1
    if avisos:
        print(f"RESULTADO: ✓ funciona, con {avisos} aviso(s)")
    else:
        print("RESULTADO: ✓ todo en orden")
    return 0


def _run_model(args: argparse.Namespace) -> int:
    """`tlamati model` — wizard interactivo: proveedor -> modelo -> config.yaml.

    Sin flags, $0, sin LLM. Guarda provider.model/base_url y activa
    models.filter=['*'] para que la paleta /model de la TUI muestre la lista
    remota completa (sin filter, la paleta solo ve el default).
    """
    if not sys.stdin.isatty():
        print(
            "tlamati: `model` es interactivo (necesita terminal). "
            "Alternativa: tlamati --model ID o editar ~/.config/tlamati/config.yaml",
            file=sys.stderr,
        )
        return 2
    cfg = load_config()
    cfg_provider = dict(cfg.get("provider") or {})
    current_model = cfg_provider.get("model") or DEFAULT_MODEL
    current_base = cfg_provider.get("base_url") or DEFAULT_BASE_URL

    print(f"tlamati model — modelo actual: {current_model}")
    print(f"                 base_url actual: {current_base}\n")

    # ---- Paso 1: proveedor ------------------------------------------------
    print("1) PROVEEDOR")
    api_key = _resolve_api_key(cfg_provider)
    key_hint = "key detectada" if api_key else "SIN key"
    options = [
        ("OpenRouter (recomendado — usa tu API key integrada)", DEFAULT_BASE_URL),
        (f"Conservar base_url del config ({current_base})", current_base),
        ("Otro (escribir base_url OpenAI-compatible)", ""),
    ]
    for i, (label, _) in enumerate(options, 1):
        extra = f" — {key_hint}" if i == 1 else ""
        print(f"  {i}. {label}{extra}")
    try:
        choice = input(f"  elige [1-{len(options)}] (Enter = 1): ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\n(cancelado)")
        return 1
    if choice == "" or choice == "1":
        base_url = DEFAULT_BASE_URL
    elif choice == "2":
        base_url = current_base
    elif choice == "3":
        base_url = input("  base_url: ").strip() or DEFAULT_BASE_URL
    else:
        print("  opción inválida", file=sys.stderr)
        return 2

    if base_url.rstrip("/") == DEFAULT_BASE_URL.rstrip("/") and not api_key:
        print("  aviso: no hay OPENROUTER_API_KEY ni key en ~/.hermes/.env", file=sys.stderr)

    # ---- Paso 2: modelo ----------------------------------------------------
    print("\n2) MODELO — descargando lista del proveedor...")
    try:
        models = _fetch_openrouter_models(base_url, api_key)
    except Exception as e:  # fail-loud honesto al usuario
        print(
            f"tlamati: no pude traer la lista de modelos ({type(e).__name__}: {e})",
            file=sys.stderr,
        )
        manual = input("  ¿escribir el model id a mano? (Enter = cancelar): ").strip()
        if not manual:
            return 1
        models = [{"id": manual}]

    by_id = {m.get("id", ""): m for m in models}
    print(f"  {len(models)} modelos disponibles.")

    selected: str | None = None
    while selected is None:
        query = input("  busca (Enter = modelos principales, 's' = salir): ").strip().lower()
        if query in ("s", "salir"):
            print("(cancelado)")
            return 1
        if query:
            matches = [m for m in models if query in str(m.get("id", "")).lower()]
            name_q = [
                m for m in models if query in str(m.get("name", "")).lower() and m not in matches
            ]
            matches += name_q
        else:
            # Default: lista CURADA (flags principales por familia, sin variantes
            # :batch/:free ni routers). Antes: top-15 por context_length, que
            # mostraba openrouter/auto con precio negativo — ruido inútil.
            matches = _curate_models(models)
        if not matches:
            print("  sin coincidencias, intenta otro término.")
            continue
        for i, m in enumerate(matches[:40], 1):
            mid = m.get("id", "")
            ctx = m.get("context_length")
            pricing = m.get("pricing") or {}
            prompt_p = pricing.get("prompt")
            try:
                price_str = f"${float(prompt_p) * 1e6:.2f}/M in" if prompt_p is not None else ""
            except (TypeError, ValueError):
                price_str = ""
            ctx_str = f"{ctx // 1000}K ctx" if ctx else ""
            mod = ",".join((m.get("architecture") or {}).get("input_modalities") or [])
            mark = " *" if mid == current_model else ""
            print(f"  {i:2d}. {mid}{mark}  {ctx_str} {price_str} [{mod}]")
        pick = input("  número del modelo (Enter = buscar de nuevo): ").strip()
        if pick == "":
            continue
        try:
            idx = int(pick) - 1
            if 0 <= idx < min(len(matches), 40):
                selected = matches[idx].get("id")
        except ValueError:
            # permite pegar el id completo en vez del número
            if pick in by_id:
                selected = pick
    print(f"\n  elegido: {selected}")

    # ---- Paso 3: guardar config -------------------------------------------
    path = (
        Path(args.config_path)
        if getattr(args, "config_path", None)
        else (Path.home() / ".config" / "tlamati" / "config.yaml")
    )
    cfg["provider"] = {**cfg_provider, "model": selected, "base_url": base_url}
    models_cfg = dict(cfg.get("models") or {})
    filt = models_cfg.get("filter") or []
    if "*" not in [str(p) for p in filt]:
        filt = ["*"] + [str(p) for p in filt]
        models_cfg["filter"] = filt  # paleta /model de la TUI ve todo
    cfg["models"] = models_cfg
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False, allow_unicode=True)
    print(f"  guardado en {path}")
    print(
        "  ✔ próximas corridas (CLI y TUI) usan este modelo; "
        "en la TUI puedes cambiar en vivo con /model"
    )
    return 0


def _run_memory_status(args: argparse.Namespace) -> int:
    """`tlamati memory status` — uso de memoria + entradas frías (M8b).

    Cero-LLM, $0, advisory puro: NO evicta ni reescribe nada (invariante 3).
    Sin sidecar → todo cuenta como caliente (beneficio de la duda)."""
    mem_dir = Path(args.memory_dir) if args.memory_dir else default_memory_dir()
    store = MemoryStore(mem_dir)
    seed_if_empty(store)
    live: dict[str, list[str]] = {}
    for target, label in (("user", "user"), ("memory", "project")):
        mf = store.load(target)
        live[target] = list(mf.entries)
        st = mf.stats
        print(
            f"memoria {label:8s} {st.entries:>3}/{st.max_entries} entradas, "
            f"{st.chars:>6,}/{st.max_chars:,} chars"
        )
    meta = MemoryMeta(mem_dir)
    cold = meta.cold_entries(live)
    print(f"frías (>45d sin uso): {len(cold)}")
    for target, text, days in cold:
        snippet = text if len(text) <= 60 else text[:57] + "..."
        print(f'  [{target}] "{snippet}" ({days} días)')
    if cold:
        print("Sugerencia: consolida o confirma vigencia en la próxima sesión.")
    return 0


def _run_memory_lint(args: argparse.Namespace) -> int:
    """`tlamati memory lint` — near-duplicates cero-LLM (M8c, Jaccard).

    ADVISORY puro: solo imprime; NUNCA muta archivos (invariante 3).
    Exit 0 SIEMPRE — un finding no es un error de la corrida."""
    from tlamati.memory.lint import lint as lint_memory

    mem_dir = Path(args.memory_dir) if args.memory_dir else default_memory_dir()
    store = MemoryStore(mem_dir)
    seed_if_empty(store)
    entries = {
        "memory": list(store.load("memory").entries),
        "user": list(store.load("user").entries),
    }
    findings = lint_memory(entries)
    if not findings:
        print("memoria limpia: sin entradas casi-duplicadas")
        return 0
    print(f"{len(findings)} posible(s) duplicado(s) (advisory — nada se modifica):")
    for f in findings:
        a = f.entry_a if len(f.entry_a) <= 50 else f.entry_a[:47] + "..."
        b = f.entry_b if len(f.entry_b) <= 50 else f.entry_b[:47] + "..."
        print(f'  [{f.target_a}] "{a}"')
        print(f'  [{f.target_b}] "{b}"  — similitud {f.score:.0%}')
    print("Sugerencia: consolida con el tool `memory` (replace) en la próxima sesión.")
    return 0


def _run_update() -> int:
    """Actualiza tlamati desde el repo git via uv (sin LLM, free)."""
    import shutil as _shutil

    uv = _shutil.which("uv")
    if not uv:
        print(
            "tlamati: no se encontró 'uv' (necesario para actualizar).\n"
            "  Instálalo:  curl -LsSf https://astral.sh/uv/install.sh | sh\n"
            "  Luego corre: tlamati update",
            file=sys.stderr,
        )
        return 3

    from tlamati import __version__ as _v_antes

    repo = "https://github.com/Leonardo1387/tlamati.git"
    print(f"tlamati: versión actual → {_v_antes}")
    print(f"tlamati: actualizando desde {repo} ...")
    print()

    import subprocess as _sp

    r = _sp.run(
        [uv, "tool", "install", "--upgrade", f"tlamati[tui] @ git+{repo}", "--python", "3.12"],
        capture_output=True,
        text=True,
    )

    if r.returncode != 0:
        print(f"tlamati: falló la actualización (código {r.returncode})", file=sys.stderr)
        if r.stderr:
            print(r.stderr.strip(), file=sys.stderr)
        if r.stdout:
            print(r.stdout.strip(), file=sys.stderr)
        return 1

    # Re-import para capturar la nueva versión (si el módulo cambió)
    import importlib as _il

    import tlamati as _tlamati

    _il.reload(_tlamati)
    _v_despues = _tlamati.__version__

    print(f"tlamati: ✓ actualizado  {_v_antes} → {_v_despues}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "audit":
        return _run_audit(args)
    if args.cmd == "sessions":
        return _run_sessions(args)
    if args.cmd == "model":
        return _run_model(args)
    if args.cmd == "doctor":
        return _run_doctor()
    if args.cmd == "update":
        return _run_update()
    if args.cmd == "memory":
        if args.cmd2 == "status":
            return _run_memory_status(args)
        if args.cmd2 == "lint":
            return _run_memory_lint(args)
        print(
            "tlamati: `memory` requiere sub-acción (existen: status, lint) — "
            "p.ej. `tlamati memory status`",
            file=sys.stderr,
        )
        return 2
    if args.cmd is not None:
        print(
            f"tlamati: subcomando desconocido {args.cmd!r} "
            "(existen: sessions, audit, model, memory, doctor, update)",
            file=sys.stderr,
        )
        return 2
    if args.prompt:
        return asyncio.run(_run_headless(args))
    # E1: sin prompt y con terminal INTERACTIVA → la TUI es la cara por
    # defecto (el headless/CI nunca tiene tty → sigue viendo el help y su
    # contrato de exit codes intacto).
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            # import perezoso: la TUI vive en el extra [tui] y textual puede
            # no estar instalado (pip install tlamati a secas).
            from tlamati.tui.app import run_tui
        except ModuleNotFoundError as exc:  # pragma: no branch
            missing = exc.name or "textual"
            print(
                f"tlamati: la interfaz interactiva (TUI) necesita el módulo "
                f"'{missing}', que no está instalado.\n"
                f"  Instálalo con:  pip install 'tlamati[tui]'\n"
                f"  (o: uv tool install --from 'tlamati[tui]' tlamati)\n"
                f'  Mientras tanto puedes usar el modo headless:  tlamati -p "tu prompt"',
                file=sys.stderr,
            )
            return 2

        # E3d PASO A: la TUI recibe --skills-dir igual que headless (antes lo
        # ignoraba — causa madre del dogfooding reprobado, sesión 20).
        skills_extra = [Path(os.path.expanduser(d)) for d in list(args.skills_dir)]
        # E3d PASO B: mismos límites de turnos que headless (pitfall #5).
        tui_max_turns, tui_stall = resolve_turn_limits(load_config(), args)
        # C9 (handoff 11-dic): MENÚ DE DOMINIOS sobre la terminal real —
        # AQUÍ, antes de que Textual tome el control de stdin/stdout. Con
        # flags --domain/--workspace la selección es directa (sin menú);
        # con --no-domains o sin domains.yaml, arranque clásico. Fail-soft:
        # cualquier entrada rara o EOF = sin dominio (catálogo completo).
        domain_selection = None
        if not args.no_domains:
            from tlamati.context.domains import (
                interactive_select,
                load_domains,
                resolve_explicit,
            )

            tui_domains = load_domains(Path.cwd())
            if tui_domains:
                if args.domain and args.workspace:
                    domain_selection = resolve_explicit(tui_domains, args.domain, args.workspace)
                    if domain_selection is None:
                        print(
                            f"[dominios] aviso: combinación {args.domain}/"
                            f"{args.workspace} no existe — menú interactivo",
                            file=sys.stderr,
                        )
                        domain_selection = interactive_select(tui_domains)
                else:
                    domain_selection = interactive_select(tui_domains)
                if domain_selection is not None:
                    print(
                        "[dominios] "
                        f"{domain_selection.domain.name}/"
                        f"{domain_selection.workspace.name} "
                        f"v:{domain_selection.version}",
                        file=sys.stderr,
                    )
        return run_tui(
            session_db=args.session_db,
            skills_extra_dirs=skills_extra,
            max_turns=tui_max_turns,
            stall_repeats=tui_stall,
            # T1: mismo config stall.* que headless (pitfall #5: límites que
            # divergen entre caras = trampa). La TUI añade el modal quasi_ask.
            quasi_stall=resolve_quasi_stall(load_config()),
            # SEC.2: los flags de sandbox llegan a la TUI (antes morían aquí).
            sandbox=False if args.no_sandbox else None,
            sandbox_net=args.sandbox_net,
            # D3→TUI (fix s20): la cara interactiva NUNCA cargó MCP — las
            # tools mcp_* solo existían en headless. Ahora los mismos flags
            # (--mcp-config / --no-mcp) llegan a run_tui, que conecta los
            # servidores dentro del loop de Textual (run_tui_async).
            mcp_config=args.mcp_config,
            no_mcp=args.no_mcp,
            # D2→TUI (fix 09-dic): los plugins SOLO se cargaban en headless —
            # la TUI no capturaba trayectoria (trajectory_plugin) ni aplicaba
            # hooks. Mismos flags (--plugins-dir / --no-plugins) que headless.
            plugins_extra_dirs=[Path(os.path.expanduser(d)) for d in list(args.plugins_dir)],
            no_plugins=args.no_plugins,
            # C9: selección de dominio pre-resuelta (menú o flags).
            domain_selection=domain_selection,
        )
    build_parser().print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
