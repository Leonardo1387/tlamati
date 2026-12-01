"""E1: TUI Textual — la cara del agente.

Requisitos (GUIA §E1):
- Input multilínea (TextArea; ctrl+enter envía).
- Stream con markdown (un widget Markdown por turno, actualizado con deltas).
- Diff viewer con approve/reject (ModalScreen; donor opencode permission.ts:
  allow once / allow always / reject).
- Barra de costo/tokens por turno (context_breakdown del evento budget +
  usage de turn_end, visible SIEMPRE en el footer de contexto).
- Panel de sesiones (ctrl+s; SessionStore.list_sessions).

Invariantes del proyecto respetadas:
- La corrida usa run_loop TAL CUAL (el loop no sabe que existe la TUI; la TUI
  solo consume on_event + inyecta el approver interactivo — narrow waist).
- Default NUNCA yolo: toda tool ASK pasa por el modal de aprobación; el
  "allow always" es por tool y por corrida de la app (memoria del usuario,
  nunca relaja la policy — la escalera sigue endureciendo sola).
- Fail-soft textual: si `textual` no está instalado, el CLI da un error
  honesto con la instrucción de instalación (extra opcional `tlamati[tui]`,
  decisión #4 del fundador — el headless no paga la pantalla).

Scope v1 honesto: composición = config/provider/tools/policy/ledger/session/
instrucciones/memoria/skills. Routing/plugins/subagentes quedan cableados
solo en headless (E1b); la TUI nunca los invoca a medias. MCP SÍ llega a la
TUI: cli.py conecta los servidores DENTRO del mismo loop que Textual usará
(run_async) y pasa las tools pre-cargadas (``mcp_tools``) — la app nunca
conecta a medias ni cruza loops (el Lock del cliente HTTP es loop-bound).
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import os
import sqlite3
import sys
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar

from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Footer,
    Header,
    Label,
    ListItem,
    ListView,
    Markdown,
    Static,
    TextArea,
)

from tlamati import __version__
from tlamati.cli import (
    DEFAULT_AUDIT_DB,
    DEFAULT_BASE_URL,
    DEFAULT_COMPACT_MODEL,
    DEFAULT_MODEL,
    DEFAULT_SESSION_DB,
    DEFAULT_SYSTEM,
    _resolve_api_key,
    load_config,
    resolve_anchor_file,
    resolve_anchor_only,
    resolve_checkpoint_turns,
    resolve_compaction_enabled,
    resolve_context_window,
    resolve_handoff_dir,
    resolve_handoff_ratio,
    resolve_handoff_reset,
    resolve_reset_recent,
    resolve_summary_trigger,
)
from tlamati.context.budget import Budget
from tlamati.context.compaction import CompactionConfig, Compactor, ModelSummarizer
from tlamati.context.instructions import load_instructions, render_for_prompt
from tlamati.core.loop import LoopControl, LoopResult, QuasiAskDecision, QuasiStallConfig, run_loop
from tlamati.core.messages import Message
from tlamati.core.model_router import ModelRouter
from tlamati.memory.meta import open_meta
from tlamati.memory.skill_author import (
    SKILL_DISTILL_RULE,
    make_skill_authoring_tools,
    user_skill_root,
)
from tlamati.memory.skills import SkillLibrary, default_skill_roots, make_skill_tools
from tlamati.memory.store import MemoryStore, default_memory_dir, seed_if_empty
from tlamati.memory.tools import make_memory_tools
from tlamati.plan.mode import PlanState
from tlamati.plugins import HookRegistry
from tlamati.policy.config import Policy, PolicyConfig
from tlamati.policy.ledger import Ledger
from tlamati.providers.anthropic_messages import AnthropicMessages
from tlamati.providers.base import ProviderError
from tlamati.providers.openai_compat import OpenAICompat
from tlamati.session.store import SessionStore
from tlamati.tools.builtin import make_tools
from tlamati.tools.registry import Registry, Tool

CSS = """
#transcript { height: 1fr; border: none; }
#ctxbar { dock: bottom; height: 1; background: $surface; color: $text-muted; }
#prompt { height: auto; max-height: 8; border: tall $accent; }
#prompt:focus { border: tall $accent-darken-2; }
.user-line { color: $accent; margin-top: 1; }
.tool-line { color: $text-muted; margin-left: 2; }
.tool-error { color: $error; margin-left: 2; }
.note-line { color: $warning; margin-left: 2; }
#sessions { width: 46; border-left: solid $panel; display: none; }
#sessions.visible { display: block; }
ApproveScreen { align: center middle; }
ApproveScreen > Vertical { width: 96; height: auto; max-height: 80%;
    border: thick $warning; background: $surface; padding: 1 2; }
#diff { height: auto; max-height: 26; overflow-y: auto; color: $text; }
#ask-buttons { height: 3; align: center middle; }
QuasiAskScreen { align: center middle; }
QuasiAskScreen > Vertical { width: 88; height: auto;
    border: thick $error; background: $surface; padding: 1 2; }
#quasi-buttons { height: 3; align: center middle; }
TurnLimitAskScreen { align: center middle; }
TurnLimitAskScreen > Vertical { width: 88; height: auto;
    border: thick $warning; background: $surface; padding: 1 2; }
#turn-limit-buttons { height: 3; align: center middle; }
"""


def build_diff_preview(name: str, args: dict[str, Any]) -> str:
    """Cuerpo del modal: diff real para write_file/edit, args crudos si no.

    El diff se calcula contra el disco (fuente de verdad) con difflib —
    preview honesto: si el archivo no existe, el diff muestra todo como
    añadido; si el edit fuzzy no pega exacto, la vista previa es la
    sustitución literal (la ejecución real sigue siendo la del tool)."""
    path_raw = str(args.get("path") or "")
    if name == "write_file" and path_raw:
        p = Path(path_raw)
        old = p.read_text(errors="replace").splitlines() if p.is_file() else []
        new = str(args.get("content") or "").splitlines()
        return _unified(old, new, path_raw)
    if name == "edit" and path_raw:
        p = Path(path_raw)
        if p.is_file():
            old_text = p.read_text(errors="replace")
            old = old_text.splitlines()
            new = old_text.replace(
                str(args.get("old_string") or ""), str(args.get("new_string") or ""), 1
            ).splitlines()
            return _unified(old, new, path_raw)
    safe = {k: (str(v)[:400]) for k, v in args.items()}
    return json.dumps(safe, ensure_ascii=False, indent=2)[:4000]


def _unified(old: list[str], new: list[str], label: str) -> str:
    lines = list(
        difflib.unified_diff(old, new, fromfile=f"a/{label}", tofile=f"b/{label}", lineterm="")
    )
    return "\n".join(lines[:600]) if lines else "(sin cambios visibles)"


class ApproveScreen(ModalScreen[str]):
    """Modal de aprobación ASK (donor opencode permission.ts: once/always/reject).

    Devuelve "once" | "always" | "reject". Escape/ventana cerrada = reject
    (fail closed, nunca relaja)."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("a", "once", "Permitir una vez", priority=True),
        Binding("A", "always", "Permitir siempre (esta corrida)", priority=True),
        Binding("r", "reject", "Rechazar", priority=True),
        Binding("escape", "reject", "Rechazar", priority=True),
    ]

    def __init__(self, tool_name: str, body: str) -> None:
        super().__init__()
        self.tool_name = tool_name
        self.body = body

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(
                f"El agente pide usar: [b]{self.tool_name}[/b]  (permiso ASK)",
                markup=True,
            )
            yield Static("")
            yield Static(self.body[:4000], id="diff")
            yield Static("")
            with Horizontal(id="ask-buttons"):
                yield Button("Permitir una vez (a)", id="b-once", variant="success")
                yield Button("Siempre (A)", id="b-always", variant="primary")
                yield Button("Rechazar (r)", id="b-reject", variant="error")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        mapping = {"b-once": "once", "b-always": "always", "b-reject": "reject"}
        self.dismiss(mapping.get(str(event.button.id), "reject"))

    def action_once(self) -> None:
        self.dismiss("once")

    def action_always(self) -> None:
        self.dismiss("always")

    def action_reject(self) -> None:
        self.dismiss("reject")


class QuasiAskScreen(ModalScreen[QuasiAskDecision]):
    """T1: diálogo seguir/redirigir/parar al umbral de ASK del cuasi-stall.

    Donor: ApproveScreen (mismo patrón push_screen_wait — bloquea el worker
    del loop hasta que el usuario elige, exactamente como la aprobación ASK
    de tools que YA ocurre mid-run). Escape = "parar" (fail closed: ante la
    duda, la corrida se detiene honestamente, nunca sigue gastando)."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("s", "seguir", "Seguir", priority=True),
        Binding("r", "redirigir", "Redirigir", priority=True),
        Binding("p", "parar", "Parar", priority=True),
        Binding("escape", "parar", "Parar", priority=True),
    ]

    def __init__(self, matches: int, window: int, similarity: float) -> None:
        super().__init__()
        self.matches = matches
        self.window = window
        self.similarity = similarity

    def compose(self) -> ComposeResult:
        with Vertical(id="quasi-ask"):
            yield Static(
                f"[b]Bucle cuasi-repetitivo[/b]: {self.matches} llamadas "
                f"cuasi-idénticas (similitud ≥{self.similarity:.0%}) en las "
                f"últimas {self.window}. El agente podría estar atascado.",
                markup=True,
            )
            yield Static("")
            with Horizontal(id="quasi-buttons"):
                yield Button("Seguir (s)", id="b-seguir", variant="primary")
                yield Button("Redirigir (r)", id="b-redirigir", variant="warning")
                yield Button("Parar (p)", id="b-parar", variant="error")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        mapping: dict[str, QuasiAskDecision] = {
            "b-seguir": "seguir",
            "b-redirigir": "redirigir",
            "b-parar": "parar",
        }
        self.dismiss(mapping.get(str(event.button.id), "parar"))

    def action_seguir(self) -> None:
        self.dismiss("seguir")

    def action_redirigir(self) -> None:
        self.dismiss("redirigir")

    def action_parar(self) -> None:
        self.dismiss("parar")


class TurnLimitAskScreen(ModalScreen[int]):
    """T3: diálogo al topar el muro de max_turns (mid-run, donor:
    QuasiAskScreen/ApproveScreen — push_screen_wait bloquea el worker).

    Devuelve turnos EXTRA: -1 = continuar SIN otro muro (s23), -2 = generar
    HANDOFF (s28: el loop inyecta la solicitud y re-bloquea con margen corto),
    30 = old behavior 'seguir 30', 0 = 'resumir/cerrar' (stop=max_turns). El
    TIMER (s23, diseño del fundador): 180s sin respuesta = el usuario está
    ausente → se decide CONTINUAR (-1) en lugar de cerrar; la corrida ya
    no se frena cada 30 turnos. Escape/click 'cerrar' = 0 (decisión
    explícita de cierre, el timer nunca gana sobre una decisión dada).

    IMPORTANTE (handoff T3): '-1' quita el tope DENTRO de la misma
    corrida — LoopState intacto, la ventana cuasi-stall (T1) y los
    contadores del detector exacto NO se reinician."""

    AUTO_CONTINUE_SECS = 180

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("s", "seguir", "Seguir sin frenar", priority=True),
        Binding("h", "handoff", "Generar handoff", priority=True),
        Binding("c", "cerrar", "Cerrar", priority=True),
        Binding("escape", "cerrar", "Cerrar", priority=True),
    ]

    def __init__(self, turns: int) -> None:
        super().__init__()
        self.turns = turns
        self._secs_left = self.AUTO_CONTINUE_SECS
        self._answered = False

    def compose(self) -> ComposeResult:
        with Vertical(id="turn-limit-ask"):
            yield Static(
                f"[b]Límite de {self.turns} turnos alcanzado.[/b] La tarea "
                "sigue en curso. ¿Qué hacemos?",
                markup=True,
            )
            yield Static(
                f"Sin respuesta en {self._secs_left}s se continúa trabajando "
                "(ya sin muro cada 30).",
                id="turn-limit-countdown",
                markup=True,
            )
            yield Static("")
            with Horizontal(id="turn-limit-buttons"):
                yield Button("Seguir trabajando, sin frenar (s)", id="b-seguir", variant="primary")
                yield Button("Generar handoff y parar (h)", id="b-handoff", variant="default")
                yield Button("Cerrar (c)", id="b-cerrar", variant="error")

    def on_mount(self) -> None:
        self._tick()

    def _tick(self) -> None:
        if self._answered or not self.is_mounted:
            return
        self._secs_left -= 1
        if self._secs_left <= 0:
            self._answered = True
            self.dismiss(-1)  # fundador ausente = continuar, no cerrar
            return
        with contextlib.suppress(Exception):
            self.query_one("#turn-limit-countdown", Static).update(
                f"Sin respuesta en {self._secs_left}s se continúa trabajando "
                "(ya sin muro cada 30).",
            )
        self.set_timer(1.0, self._tick)

    def _decide(self, value: int) -> None:
        if self._answered:
            return
        self._answered = True
        self.dismiss(value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "b-seguir":
            self._decide(-1)
        elif event.button.id == "b-handoff":
            self._decide(-2)  # s28: centinela HANDOFF_REQUEST
        else:
            self._decide(0)

    def action_seguir(self) -> None:
        self._decide(-1)

    def action_handoff(self) -> None:
        self._decide(-2)

    def action_cerrar(self) -> None:
        self._decide(0)


class ModelPalette(ModalScreen[int]):
    """F1: selector de modelo (lista OptionsView). Dismiss con el indice
    elegido; Escape = None (no cambia nada, fail closed como ApproveScreen).
    El caller ya sabe construir (id, etiqueta) — aquí solo se pinta y se
    elige."""

    def __init__(self, options: list[tuple[str, str]], current: str) -> None:
        super().__init__()
        self.options = options
        self.current = current

    def compose(self) -> ComposeResult:
        rows: list[ListItem] = []
        for mid, bits in self.options:
            mark = "▶ " if mid == self.current else "  "
            rows.append(ListItem(Label(f"{mark}{mid}   [dim]{bits}[/dim]")))
        with Vertical(id="model-palette"):
            yield Static(
                f"Modelo activo: [b]{self.current}[/b] — ↑/↓ elegir · Enter cambiar · Esc cancelar",
                markup=True,
            )
            yield ListView(*rows, id="model-list")

    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        lv = self.query_one("#model-list", ListView)
        self.dismiss(lv.index)

    def key_escape(self) -> None:
        self.dismiss(None)


class TlamatiApp(App[None]):
    """Chat agéntico interactivo: la cara humana de run_loop."""

    TITLE = "tlamati"
    CSS = CSS
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+enter", "submit", "Enviar", priority=True),
        Binding("ctrl+j", "submit", "Enviar (alt)", priority=True),
        Binding("ctrl+s", "toggle_sessions", "Sesiones"),
        # NO priority: deja que TextArea (copiar selección) y Screen
        # (copiar selección del transcript) consuman ctrl+c primero vía
        # SkipAction; el binding solo dispara cuando NO hay selección.
        Binding("ctrl+c", "interrupt", "Detener / copiar"),
        Binding("ctrl+q", "quit_session", "Salir", priority=True),
    ]

    def __init__(
        self,
        workdir: Path | None = None,
        session_db: str | None = None,
        skills_extra_dirs: list[Path] | None = None,
        max_turns: int = 90,
        stall_repeats: int = 3,
        quasi_stall: QuasiStallConfig | None = None,
        sandbox: bool | None = None,
        sandbox_net: bool | None = None,
        mcp_tools: Sequence[Tool] = (),
        mcp_errors: Sequence[tuple[str, str]] = (),
        mcp_server_names: Sequence[str] = (),
        hooks: HookRegistry | None = None,
        domain_selection: Any = None,
        run_skillopt: bool = False,
    ) -> None:
        super().__init__()
        self.workdir = workdir or Path.cwd()
        self._session_db_arg = session_db
        # C9 (handoff 11-dic): selección de dominio PRE-RESUELTA en main()
        # (menú interactivo ANTES de Textual). None = sin dominio (routing C6
        # sigue siendo el mecanismo de workspace).
        self._domain_selection = domain_selection
        # Tarea 4 (handoff 11-dic): paridad con headless — config
        # skills.skillopt también aplica al cierre de la TUI.
        self._run_skillopt = run_skillopt
        # D2→TUI: hooks de plugins cargados por run_tui_async (mismo patrón
        # que mcp_tools: lo sync/dependiente del proceso se resuelve ANTES de
        # Textual y viaja pre-construido). None = registry vacío (el audit
        # interno del Registry se registra igual, B5 no opcional).
        self._hooks = hooks
        # D3→TUI: las tools MCP llegan PRE-CARGADAS por run_tui_async (que
        # conecta los servidores DENTRO del loop de Textual — conectarlas en
        # _setup_run cruzaría loops: asyncio.run anidado revienta y un
        # subprocess/Lock atado a otro loop es terreno de fallos silenciosos).
        self._mcp_tools: list[Tool] = list(mcp_tools)
        self._mcp_errors: list[tuple[str, str]] = list(mcp_errors)
        # 08-dic: nombres de servidor para el bloque de estado MCP (con el
        # naming mcp_<server>_<tool> el nombre no es parseable de vuelta).
        self._mcp_server_names: list[str] = list(mcp_server_names)
        # 08-dic (handoff §2.3): routing/workspace de la TUI se resuelve UNA
        # vez con el primer prompt (auto-inyección de skills del workspace).
        self._routing_resolved = False
        # SEC.2: la TUI recibe los flags de sandbox IGUAL que headless (antes
        # llamaba make_tools() sin flags → red inalcanzable aunque el flag
        # existiera; mismo patrón que el pitfall #5 de E3d con --skills-dir).
        # None = "no opinó" → resuelve config.yaml > default (net=True).
        self._sandbox_flag = sandbox
        self._sandbox_net_flag = sandbox_net
        # E3d PASO A: la TUI recibe --skills-dir / config skills.extra_dirs
        # IGUAL que headless (pitfall #5 sesión 20: el flag existía en cli.py
        # desde C3 y la TUI lo ignoró — el fundador lo descubrió usándola).
        self._skills_extra_dirs = list(skills_extra_dirs or [])
        # E3d PASO B: límites configurables (antes 20 hardcodeado = muro con
        # frenazo seco). max_turns <= 0 = yolo; stall_repeats = detector de
        # bucles muertos (mismo tool call N turnos seguidos → corte + aviso).
        self._stall_repeats = stall_repeats
        # T1: detector cuasi-stall (None = desactivado). La TUI SÍ pasa
        # handler quasi_ask (modal seguir/redirigir/parar) — a diferencia del
        # headless, que degrada a corte honesto.
        self._quasi_stall = quasi_stall
        self._always_allow: set[str] = set()
        self._history: list[Message] = []
        # T2: lista paralela posición→seq de DB (None = marker de resumen);
        # se re-siembra desde LoopResult.history_seqs tras cada corrida.
        self._history_seqs: list[int | None] = []
        self._turn_text: list[str] = []
        self._turn_md: Markdown | None = None
        self._stream_dirty = False
        self._busy = False
        self._control = LoopControl()  # canal UI→loop (B3/B4); vive entre turnos
        self._last_result: LoopResult | None = None
        self._total_turns = 0  # turnos acumulados de TODA la sesión TUI
        # Componentes de corrida (se construyen en on_mount).
        self.registry: Registry | None = None
        # F1: el provider ES un ModelRouter (façade Provider). Intercambiable
        # en frontera de turno con /model; loop.py nunca se entera.
        self.provider: ModelRouter | None = None
        self._base_url = ""
        self._api_key = ""
        self._model_tiers: dict[str, str] = {}  # small/medium/frontier -> id
        self.budget: Budget | None = None
        self.compactor: Compactor | None = None
        self.store: SessionStore | None = None
        self.session_id: str | None = None
        self.ledger: Ledger | None = None
        self.max_turns = max_turns
        # E3d PASO B: al topar el muro NO hay frenazo seco — se ofrece
        # continuar ("continúa") o pedir un resumen ("resumen").
        self._awaiting_wall_choice = False
        self.setup_error: str | None = None
        # C8: cierres de sesion (dream + judge). Referencias al cableado de
        # memoria/skills, resueltas en _setup_run; _closed evita doble paso.
        self._skill_library: SkillLibrary | None = None
        self._skill_user_root: Path | None = None
        self._mem_store_ref: MemoryStore | None = None
        self._closed = False

    # ------------------------------------------------------------------ UI

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal():
            with VerticalScroll(id="transcript"):
                yield Static(
                    f"[b]tlamati {__version__}[/b] — ctrl+enter envía, "
                    "ctrl+c copia selección o detiene al agente, ctrl+s sesiones, ctrl+q sale",
                    markup=True,
                    classes="note-line",
                )
            yield ListView(id="sessions")
        yield Static("ctx: —", id="ctxbar")
        yield TextArea(id="prompt")
        yield Footer()

    def action_quit_session(self) -> None:
        """ctrl+q: destello de cierre ANTES de morir. El pipeline dream+judge
        es async (una llamada barata por pasada); on_unmount NO puede awaitar,
        asi que aqui se dispara como worker y la app sale cuando termina.
        _closed = idempotente (fallback en run_tui_async no repite el gasto).
        Ctrl+C forzado / crash = on_unmount cierra la DB sin pipeline: la
        corrida ya esta persistida, solo se pierde el destilado de cierre."""
        if self._closed:
            self.exit()
            return
        self._closed = True
        self.run_worker(self._close_pipeline(), exclusive=True)

    async def _close_pipeline(self) -> None:
        from tlamati.memory.session_close import close_session

        summarizer = self.compactor.summarizer if self.compactor else None
        if summarizer is None or not self._history:
            self.exit()
            return
        try:
            report = await close_session(
                library=self._skill_library,
                user_root=self._skill_user_root,
                mem_store=self._mem_store_ref,
                summarizer=summarizer,
                messages=self._history,
                session_id=self.session_id or "tui",
                run_dream=True,
                run_skillopt=self._run_skillopt,
            )
            for line in report.human().splitlines():
                self._note(line, cls="note-line")
        finally:
            self.exit()

    def on_unmount(self) -> None:
        """Cierre honesto de la sesión al salir de la TUI (ctrl+q / exit)."""
        if self.store is not None:
            if self.session_id is not None:
                stop = self._last_result.stop_reason if self._last_result else "closed"
                self.store.finish_session(
                    self.session_id, stop_reason=stop, turns=self._total_turns
                )
            self.store.close()

    def on_mount(self) -> None:
        self.title = f"tlamati {__version__}"
        self._setup_run()
        if self.provider is not None and not self.setup_error:
            self.sub_title = f"modelo: {self.provider.model}"
        if self.setup_error:
            self._note(f"ERROR de arranque: {self.setup_error}", cls="tool-error")
        self._refresh_sessions()
        # E1 stream throttle: los deltas de texto se ACUMULAN y un timer los
        # vuelca al widget Markdown cada 150 ms. Llamar Markdown.update() por
        # delta (sin await) programa AwaitCompletes concurrentes que corrompen
        # el documento final (bug real cazado en el smoke: source final ≠
        # acumulado). El timer serializa: un solo rebuild en vuelo a la vez.
        self.set_interval(0.15, self._flush_stream)

    # ------------------------------------------------------------- setup

    def _setup_run(self) -> None:
        """Composición de corrida (subconjunto honesto del headless).

        Fallo de arranque = setup_error + corrida deshabilitada (fail-fast
        visible, nunca una app que parece viva y no puede hablar)."""
        try:
            cfg = load_config()
            cfg_provider = cfg.get("provider") or {}
            model = str(cfg_provider.get("model") or DEFAULT_MODEL)
            base_url = str(cfg_provider.get("base_url") or DEFAULT_BASE_URL)
            api_key = _resolve_api_key(cfg_provider)
            if not api_key:
                self.setup_error = (
                    "falta la API key (provider.api_key en el config u "
                    "OPENROUTER_API_KEY) — corre `tlamati doctor` para diagnosticar"
                )
                return
            self._base_url = base_url
            self._api_key = api_key
            # Fix s22: tope de salida configurable (8192 hardcodeado cortaba
            # turnos largos con stop=max_tokens a mitad de tarea).
            self._max_output_tokens = int(cfg_provider.get("max_output_tokens") or 8192)
            self.provider = self._make_router(model, base_url, api_key, cfg)

            # SEC.2 (bug raíz): resolver sandbox/net ANTES del prompt —
            # flag > config > default (enabled=True, net=True). Mismo núcleo
            # que headless (cli.py). SEC.3 usa el resultado para declarar red.
            from tlamati.cli import resolve_sandbox_flags

            sandbox, sandbox_net = resolve_sandbox_flags(
                cfg, enabled_flag=self._sandbox_flag, net_flag=self._sandbox_net_flag
            )

            system_prompt = str(cfg.get("system_prompt") or DEFAULT_SYSTEM)
            # Sesión 25 (dogfooding #3): el modelo debe saber que SÍ ve el
            # filesystem y dónde está el Desktop REAL (WSL: /mnt/c/Users/...).
            # SEC.3 (dogfood #4): y si su terminal tiene red — capacidad sin
            # orden = "no puedo" mentiroso. Estático por corrida → byte-estable.
            from tlamati.env_info import environment_block

            system_prompt += "\n\n" + environment_block(
                self.workdir, net=sandbox_net or not sandbox
            )
            # Cliente #1 (03-dic): el modelo confabuló sobre sus conexiones MCP
            # porque el harness nunca le dijo la verdad de la sesión. Mismo
            # bloque que headless: estado REAL (tools precargadas + fallos).
            from tlamati.mcp.client import status_prompt_block

            system_prompt += "\n\n" + status_prompt_block(
                [t.name for t in self._mcp_tools],
                self._mcp_errors,
                server_names=self._mcp_server_names,
            )
            instr = load_instructions(self.workdir)
            if instr.found:
                system_prompt += render_for_prompt(instr)
            self._system_prompt = system_prompt
            # NIVEL 1a (dogfood #6): inyección tardía de reglas del repo
            # tocado fuera del workdir inicial (advisory en tool result).
            from tlamati.context.late_instructions import LateInstructions

            late_instr = LateInstructions(
                self.workdir,
                prefix_versions=frozenset({instr.version}) if instr.found else frozenset(),
            )

            tool_list = make_tools(self.workdir, sandbox=sandbox, sandbox_net=sandbox_net)
            policy = Policy(
                PolicyConfig.from_dict(cfg.get("permissions")), plan_state=PlanState(active=False)
            )

            # Sesión (C1): persistir durante la corrida, crash-safe.
            store = SessionStore(self._session_db_arg or str(DEFAULT_SESSION_DB))
            if store.broken:
                self.store = None
                self._note(f"[session] aviso: {store.broken} — sin persistir")
            else:
                self.store = store
                self.session_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
                store.create_session(
                    self.session_id, cwd=str(self.workdir), model=model, first_prompt=""
                )
                # C7: session_search — capability sin orden (igual que headless).
                from tlamati.session.search import make_session_search_tools

                tool_list.extend(make_session_search_tools(store.path))

            # Ledger (B5): auditoría append-only (fail-soft como en headless).
            try:
                self.ledger = Ledger(Path(DEFAULT_AUDIT_DB), self.session_id or "tui")
            except sqlite3.Error:
                self.ledger = None

            # Memoria + skills (C2/C3): prefijo + tools (mismos helpers que CLI).
            try:
                _mem_dir = default_memory_dir()
                _probe = MemoryStore(_mem_dir)
                seed_if_empty(_probe)
                _live = [
                    *_probe.load("memory").entries,
                    *_probe.load("user").entries,
                ]
                mem_store = MemoryStore(_mem_dir, meta=open_meta(_mem_dir, _live))
                self._mem_store_ref = mem_store
                mem_block = mem_store.render_for_prompt()
                if mem_block:
                    self._system_prompt += (
                        "\n\n# MEMORIA DURABLE (leída al inicio; usa el tool `memory` "
                        "para actualizarla)\n" + mem_block
                    )
                tool_list.extend(make_memory_tools(mem_store))
            except OSError:
                pass
            skill_trigger = None
            try:
                # E3d PASO A: mismas raíces que headless — extra dirs (flag/
                # config) + ~/.hermes/skills al final SI existe (ceremonia
                # cero, decisión del fundador opción A).
                cfg_skills = cfg.get("skills") or {}
                extra = list(self._skills_extra_dirs) + [
                    Path(os.path.expanduser(str(d))) for d in cfg_skills.get("extra_dirs") or []
                ]
                library = SkillLibrary(default_skill_roots(self.workdir, extra))
                self._skill_library = library
                self._skill_user_root = user_skill_root(library.roots)
                # C9 (handoff 11-dic): con dominio activo el bloque de
                # dominio va ANTES del catálogo (append-only, estable por
                # corrida) y el allowlist del catálogo viene del workspace.
                dom_sel = self._domain_selection
                dom_skills: tuple[str, ...] = ()
                if dom_sel is not None:
                    from tlamati.context.domains import (
                        render_for_prompt as render_domains_for_prompt,
                    )

                    self._system_prompt += render_domains_for_prompt(dom_sel)
                    dom_skills = dom_sel.workspace.skills
                # C7: espejo de headless — bloque # SKILLS + regla de destilado
                # SIEMPRE (catálogo vacío incluido), tools de authoring apuntando
                # a la librería de usuario. Estático por corrida: cache intacta.
                self._system_prompt += (
                    "\n\n# SKILLS\n"
                    + (
                        library.catalog_text(only=dom_skills or None)
                        if library.catalog()
                        else "(librería vacía — aún)"
                    )
                    + SKILL_DISTILL_RULE
                )
                # 08-dic: presencia de skills — destilados por gatillo al
                # tocar el dominio de una skill con triggers (espejo de
                # headless; advisory en tool result, prefijo intacto).
                from tlamati.memory.skill_triggers import SkillTriggerInjector

                skill_trigger = SkillTriggerInjector(library)
                # C9: las skills del workspace del dominio se pre-inyectan
                # igual que las del routing C6 (cuerpo destilado al prefijo).
                if dom_skills:
                    self._system_prompt += skill_trigger.preload(list(dom_skills))
                tool_list.extend(make_skill_tools(library))
                tool_list.extend(
                    make_skill_authoring_tools(
                        library,
                        self._skill_user_root,
                        {"session_id": self.session_id, "cwd": str(self.workdir)},
                    )
                )
            except OSError:
                pass

            # D3→TUI: las tools MCP pre-cargadas van AL FINAL del tool_list
            # (misma posición que en headless: orden estable por (servidor,
            # tool), cache sagrada intacta). Si run_tui_async no conectó
            # servidores, la lista está vacía y la TUI arranca igual.
            if self._mcp_tools:
                tool_list.extend(self._mcp_tools)

            self.registry = Registry(
                tool_list,
                approver=self._approver,
                policy=policy,
                ledger=self.ledger,
                hooks=self._hooks,
                late_instructions=late_instr,
                skill_triggers=skill_trigger,
            )
            self.budget = Budget(
                # s23: mismo resolutor que headless (pitfall #5: el TUI
                # hardcodeaba DEFAULT_MAX_CONTEXT e ignoraba provider.context_window)
                max_context_tokens=resolve_context_window(cfg)
            )
            cfg_compact = cfg.get("compaction") or {}
            chain = str(cfg_compact.get("model") or DEFAULT_COMPACT_MODEL)
            summarizer = ModelSummarizer(
                [
                    OpenAICompat(
                        model=m.strip(),
                        base_url=base_url,
                        api_key=api_key,
                        max_tokens=self._max_output_tokens,
                    )
                    for m in chain.split(",")
                    if m.strip()
                ]
            )
            self.compactor = Compactor(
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
                # F1: mismos hechos cerrados que el headless — la compactación
                # del TUI tampoco puede evaporar lo que ya está en STICKY.md.
                # _mem_store_ref es None si el store de memoria no cargó
                # (OSError más arriba): sin memoria no hay hechos sticky.
                sticky_block=self._mem_store_ref.sticky_block()
                if self._mem_store_ref is not None
                else "",
            )
        except (ValueError, OSError) as e:
            self.setup_error = f"{type(e).__name__}: {e}"

    # ---------------------------------------------------------- approver

    async def _approver(self, name: str, args: dict[str, Any]) -> bool:
        """Approver interactivo REAL (B4 lo anunciaba: 'el TUI de Fase E lo
        traerá'). allow-always es por corrida de la app, por tool, y NUNCA
        toca la Policy (la escalera solo endurece; esto es conveniencia del
        usuario humano presente, no relajación)."""
        if name in self._always_allow:
            return True
        body = build_diff_preview(name, args)
        verdict = await self.push_screen_wait(ApproveScreen(name, body))
        if verdict == "always":
            self._always_allow.add(name)
            return True
        if verdict == "once":
            return True
        self._note(f"tool {name!r} RECHAZADA por el usuario", cls="tool-error")
        return False

    async def _quasi_ask(self, matches: int) -> QuasiAskDecision:
        """T1: handler del umbral de ASK del cuasi-stall. Se ejecuta DENTRO
        del loop (mid-run) — push_screen_wait bloquea este coroutine hasta
        que el usuario elige en el modal (mismo mecanismo que _approver, que
        ya prueba que pausar el loop para pedir input funciona)."""
        assert self._quasi_stall is not None  # el loop solo llama si está activo
        decision = await self.push_screen_wait(
            QuasiAskScreen(matches, self._quasi_stall.window, self._quasi_stall.similarity)
        )
        self._note(f"[cuasi-stall] decisión del usuario: {decision}", cls="note-line")
        return decision

    async def _turn_limit_ask(self, turns: int) -> int:
        """T3+s23: handler del muro de max_turns (mid-run). Devuelve turnos
        EXTRA: -1 = continuar sin otro muro (respuesta 'seguir' O timer de
        180s agotado = fundador ausente), -2 = handoff (s28), 0 = cerrar
        (decisión explícita). Al quitar el tope, sincroniza self.max_turns=0
        con el loop para que las notas del transcript digan la verdad. OJO:
        NO reinicia LoopState — la ventana cuasi-stall (T1) y el detector
        exacto siguen contando. En s28 el loop NO es la única autoridad del
        tope local: si el handler devuelve -2, el loop re-bloquea con margen
        de handoff y self.max_turns debe reflejar eso (s2)."""
        extra = await self.push_screen_wait(TurnLimitAskScreen(turns))
        if extra is None or extra == -1:
            # s23: sin respuesta (timer) o 'seguir' = auto-continuar SIN muro.
            self.max_turns = 0
            self._note(
                "[muro] continuando sin límite de turnos "
                "(detectores de bucle y presupuesto de contexto intactos)",
                cls="note-line",
            )
            return -1
        if extra == -2:
            # s28: handoff — el loop inyecta la solicitud y re-bloquea con
            # margen corto; self.max_turns NO se toca (el margen del loop es
            # autoridad, y 90 sigue siendo "hay muro"). La nota honesta la
            # pone el evento turn_limit_handoff.
            return -2
        if not isinstance(extra, int) or extra <= 0:
            self._note("[muro] límite alcanzado — cerrando (stop=max_turns)", cls="note-line")
            return 0
        self.max_turns += extra
        self._note(
            f"[muro] el usuario concedió {extra} turnos más (nuevo tope: "
            f"{self.max_turns}); contadores de bucle INTACTOS",
            cls="note-line",
        )
        return extra

    # ------------------------------------------------------------- F1: modelos

    def _make_provider(self, model: str) -> OpenAICompat | AnthropicMessages:
        """Un provider segun la familia del modelo (F1). Anthropic por
        key/`claude-` usa el adapter nativo; el resto, OpenAI-compat.
        El prefijo del system prompt NO menciona el modelo: los swaps
        respetan la cache sagrada."""
        max_output = getattr(self, "_max_output_tokens", 8192)
        is_anth = model.startswith(("anthropic/", "claude-")) and (
            self._api_key.startswith("sk-ant-") or "anthropic.com" in self._base_url
        )
        if is_anth:
            return AnthropicMessages(
                model=model,
                api_key=self._api_key,
                base_url=self._base_url,
                max_tokens=max_output,
            )
        return OpenAICompat(
            model=model,
            base_url=self._base_url,
            api_key=self._api_key,
            max_tokens=max_output,
        )

    def _make_router(
        self, model: str, base_url: str, api_key: str, cfg: dict[str, Any]
    ) -> ModelRouter:
        """Router con el modelo default + los modelos nombrados en config
        ([models] tier=... y available=[...]). La lista remota se trae
        bajo demanda en /model; aquí solo lo barato y determinista."""
        self._base_url, self._api_key = base_url, api_key
        mcfg = cfg.get("models") or {}
        tiers = {str(k): str(v) for k, v in (mcfg.get("tiers") or {}).items()}
        self._model_tiers = tiers
        ids = [model] + [v for v in tiers.values() if v != model]
        for extra in mcfg.get("available") or []:
            if str(extra) not in ids:
                ids.append(str(extra))
        providers = {mid: self._make_provider(mid) for mid in ids}
        return ModelRouter(providers=providers, active=model, on_swap=self._log_swap)

    def _log_swap(self, ts: float, out: str, ins: str) -> None:
        """El swap es una decision del usuario: se audita como tool-evento
        (mismo ledger append-only, tool='model_swap')."""
        if self.ledger is None:
            return
        self.ledger.record_tool_event(
            tool="model_swap",
            args={"out": out, "in": ins},
            decision="user",
        )

    async def _open_model_palette(self) -> None:
        assert self.provider is not None
        router = self.provider
        # Traer la lista remota (fail-soft) y FILTRARLA: OpenRouter expone
        # 400+ modelos; la palette solo muestra los config + los que pasan
        # [models] filter (globs; "*" = todo). Pitfall HANDOFF §5: la lista
        # cruda es el problema de las 80 tools en miniatura.
        try:
            remote = await router.list_models()
        except Exception as e:
            remote = []
            self._note(
                f"[model] lista remota no disponible ({type(e).__name__}); usando config",
                cls="tool-error",
            )
        import fnmatch

        cfg = load_config()
        mcfg = cfg.get("models") or {}
        patterns = [str(p) for p in (mcfg.get("filter") or [])]
        show_all = "*" in patterns
        if not patterns:
            patterns = [str(v) for v in self._model_tiers.values()]
        visible = set(router.providers) | {str(v) for v in self._model_tiers.values()}
        if show_all:
            visible |= set(remote)
        else:
            visible |= {m for m in remote if any(fnmatch.fnmatch(m, p) for p in patterns)}
        tier_by_id = {v: k for k, v in self._model_tiers.items()}
        options: list[tuple[str, str]] = []
        for mid in sorted(visible, key=str.lower):
            bits = []
            if mid in tier_by_id:
                bits.append(tier_by_id[mid])
            if mid not in router.providers:
                bits.append("nuevo")
            hint = router.cache_hint(mid) if mid in router.providers else "nuevo"
            bits.append(f"cache:{hint}")
            options.append((mid, " · ".join(bits)))
        if not options:
            options = [
                (m, "cache:hot" if m == router.model else "cache:?")
                for m in sorted(router.providers, key=str.lower)
            ]
        idx = await self.push_screen_wait(ModelPalette(options, router.model))
        if idx is None or idx < 0 or idx >= len(options):
            return
        mid = options[idx][0]
        if mid not in router.providers:
            try:
                router.add_provider(self._make_provider(mid))
            except ProviderError as e:
                self._note(f"[model] no se pudo crear provider: {e}", cls="tool-error")
                return
        out = router.set_model(mid)
        if out != mid:
            self.sub_title = f"modelo: {mid}"
            cold = router.cache_hint(mid) == "cold"
            extra = (
                " — cache FRIO: el proximo turno reescribe el prefijo "
                "(pago unico, luego vuelve a hit)"
                if cold
                else " — cache caliente: el regreso es casi gratis"
            )
            self._note(f"[model] {out} → {mid}{extra}", cls="tool-line")

    def _handle_slash(self, text: str) -> bool:
        """True = el texto era un comando y ya fue manejado (no enviar al
        modelo). Por ahora solo /model; la familia de comandos crece aqui."""
        if text == "/model":
            if self._busy:
                self._note(
                    "[model] espera a que termine el turno actual "
                    "(el swap aplica en frontera de turno)",
                    cls="tool-error",
                )
                return True
            self.run_worker(self._open_model_palette(), exclusive=True)
            return True
        if text.startswith("/"):
            self._note(f"comando desconocido: {text} (disponible: /model)", cls="tool-error")
            return True
        return False

    # ------------------------------------------------------------- chat

    def action_submit(self) -> None:
        ta = self.query_one("#prompt", TextArea)
        text = ta.text.strip()
        if not text or self.registry is None:
            return
        if self._busy:
            # B4: mensaje a mitad de producción NO se pierde — se encola y el
            # loop lo entrega al inicio del siguiente turno (o al cierre).
            self._control.pending_interjection = text
            ta.clear()
            self._add_user(text)
            self._note("[steering] mensaje encolado: entra al siguiente turno", cls="tool-line")
            return
        if self._handle_slash(text):
            ta.clear()
            return
        ta.clear()
        # E3d PASO B: tras topar el muro, el siguiente mensaje del usuario
        # decide — "continúa" reanuda con la historia intacta, "resumen" pide
        # un resumen de lo hecho (donor: Hermes lo fuerza a los 90 turnos;
        # aquí se OFRECE, nunca se fuerza). Cualquier otro texto = mensaje
        # normal (igual reanuda, la sesión C1 persiste).
        if self._awaiting_wall_choice and text.lower().startswith("resumen"):
            self._busy = True
            self._add_user(text)
            self.run_worker(self._make_summary(), exclusive=True)
            return
        if self._awaiting_wall_choice:
            self._awaiting_wall_choice = False
        self._busy = True
        self._add_user(text)
        self.run_worker(self._run_prompt(text), exclusive=True)

    def action_interrupt(self) -> None:
        """Ctrl+C (B3 → fix ctrl-c-copy): la TUI corre en modo raw y SIGINT
        nunca llega — este binding ES el Ctrl+C, pero NO es priority: si hay
        selección (en el TextArea o en el transcript), el copiado de Textual
        consume la tecla primero vía SkipAction y esto no se ejecuta.

        Con corrida activa: abort (stop_reason=aborted).
        Sin corrida: aviso, NO salida — salir es ctrl+q (cierra la sesión
        honestamente en on_unmount; ctrl+c ocioso mataba la app sin permitir
        copiar y era una trampa para dedos)."""
        if self._busy:
            self._control.abort = True
            self._note("[stop] deteniendo al agente… (ctrl+c de nuevo fuerza)", cls="tool-error")
        else:
            self._note(
                "[ctrl+c] nada activo; ctrl+q sale, con selección copia",
                cls="note-line",
            )

    def action_toggle_sessions(self) -> None:
        panel = self.query_one("#sessions", ListView)
        panel.toggle_class("visible")
        if panel.has_class("visible"):
            self._refresh_sessions()

    def _refresh_sessions(self) -> None:
        panel = self.query_one("#sessions", ListView)
        panel.clear()
        if self.store is None:
            return
        for s in self.store.list_sessions(limit=30):
            panel.append(ListItem(Label(s.human().splitlines()[0][:44])))

    async def _run_prompt(self, text: str) -> None:
        assert self.registry is not None and self.provider is not None
        assert self.budget is not None
        # 08-dic (handoff §2.3): en la TUI el workspace se resuelve con el
        # PRIMER prompt (no hay --workspace/task de arranque). Una sola vez
        # por corrida: routing.md del proyecto + auto-inyección de destilados
        # de las skills cableadas al workspace activo. Estable tras el primer
        # turno (el prefijo ya no vuelve a mutar por esto).
        # C9 (handoff 11-dic): con dominio activo la selección explícita GANA
        # — routing.md no se consulta (ya se cableó todo en on_mount).
        if not self._routing_resolved:
            self._routing_resolved = True
            if self._domain_selection is None:
                with contextlib.suppress(Exception):
                    from tlamati.context.routing import load_routing
                    from tlamati.context.routing import (
                        render_for_prompt as render_routing_for_prompt,
                    )

                    routing = load_routing(self.workdir, task=text)
                    if routing.found:
                        self._system_prompt += render_routing_for_prompt(routing)
                    if routing.active and routing.active.skills:
                        st = self.registry.skill_triggers
                        if st is not None:
                            self._system_prompt += st.preload(list(routing.active.skills))
                    if routing.error:
                        self._note(f"[routing] aviso: {routing.error}")
        self._control = LoopControl()  # fresca: abort de la corrida anterior no contagia
        try:
            result = await run_loop(
                self.provider,
                system=self._system_prompt,
                user_prompt=text,
                tools=self.registry,
                budget=self.budget,
                max_turns=self.max_turns,
                stall_repeats=self._stall_repeats,
                quasi_stall=self._quasi_stall,
                quasi_ask=self._quasi_ask,
                turn_limit_ask=self._turn_limit_ask,
                on_event=self._handle_event,
                compactor=self.compactor,
                history=list(self._history) or None,
                history_seqs=list(self._history_seqs) or None,
                on_message=self._persist_message,
                on_summary=self._persist_summary,
                control=self._control,
            )
        except Exception as e:  # un bug nunca cuelga la app (loop invariant)
            self._note(f"corrida falló: {type(e).__name__}: {e}", cls="tool-error")
            self._busy = False
            return
        self._last_result = result
        # T2: si hubo compactación, la history del loop es MÁS CORTA que
        # self._history (que solo crece por _persist_message). Re-sincronizar
        # con la versión final evita re-hinchar el contexto EN MEMORIA en la
        # siguiente corrida (la DB sigue append-only; summaries reconstruye).
        if result.history:
            self._history = list(result.history)
            self._history_seqs = list(result.history_seqs)
        # Bug 2 dogfooding #2: la TUI NUNCA llamaba finish_session → sessions.db
        # quedaba con stop_reason='' y turns=0 (forensia post-sesión rota; cli.py
        # sí lo hace). Fix: actualizar tras CADA corrida (crash-safe: si la app
        # muere, la última corrida ya quedó registrada) + cierre en on_unmount.
        self._total_turns += result.turns
        if self.store is not None and self.session_id is not None:
            self.store.record_usage(self.session_id, self._total_turns, result.usage)
            self.store.finish_session(
                self.session_id, stop_reason=result.stop_reason, turns=self._total_turns
            )
        u = result.usage
        status_cls = "" if result.stop_reason == "end_turn" else "tool-error"
        self._note(
            f"[fin] stop={result.stop_reason} turnos={result.turns} "
            f"tokens: in={u.input_tokens} out={u.output_tokens} "
            f"cache_read={u.cache_read_tokens}"
            + (f" · error={result.error}" if result.error else ""),
            cls=status_cls,
        )
        # E3d PASO B: al topar un límite NO hay frenazo seco — se explica y se
        # ofrece elegir. stall = bucle muerto (el aviso ya viene en result.error).
        if result.stop_reason == "max_turns":
            self._awaiting_wall_choice = True
            self._note(
                f"Límite de {self.max_turns} turnos alcanzado. Escribe 'continúa' "
                "para seguir donde quedamos (la historia está intacta), o "
                "'resumen' para un resumen de lo hecho.",
            )
        elif result.stop_reason == "stall":
            self._note(
                "Bucle detectado y cortado automáticamente (misma llamada, "
                "mismos argumentos, sin avance). Escribe qué ajustar, o "
                "'resumen' para un resumen de lo hecho.",
                cls="tool-error",
            )
            self._awaiting_wall_choice = True
        self._flush_stream(force=True)
        self._turn_md = None
        self._turn_text = []
        self._busy = False

    async def _make_summary(self) -> None:
        """E3d PASO B (donor Hermes, que lo fuerza a los 90 turnos; aquí se
        OFRECE): resumen del transcript con el ModelSummarizer de A6 (modelo
        barato + cadena de fallback). Gasto real, contado en la sesión."""
        self._awaiting_wall_choice = False
        summarizer = self.compactor.summarizer if self.compactor else None
        if summarizer is None:
            self._note("[resumen] sin summarizer disponible", cls="tool-error")
            self._busy = False
            return
        transcript = "\n".join(f"{m.role}: {m.content}" for m in self._history if m.content)[
            -60_000:
        ]
        summary, summary_usage = await summarizer.summarize(
            "Resume en cristiano qué se ha hecho en esta sesión, qué falta y "
            "dónde quedó el trabajo:\n\n" + transcript
        )
        # Contabilidad honesta: el resumen es gasto real → al ledger.
        if self.ledger is not None and summary_usage.input_tokens:
            self.ledger.record_turn_cost(
                turn=-1,  # fuera de la corrida (evento de cierre)
                input_tokens=summary_usage.input_tokens,
                output_tokens=summary_usage.output_tokens,
                cache_read=summary_usage.cache_read_tokens,
                cost_usd=summary_usage.cost_usd,
            )
        if summary is None:
            self._note("[resumen] el modelo de resumen falló (cadena agotada)", cls="tool-error")
        else:
            self._note("[resumen] de lo hecho hasta ahora:", cls="")
            self._turn_text = [summary]
            self._flush_stream(force=True)
            self._turn_md = None
            self._turn_text = []
        self._busy = False

    def _persist_message(self, m: Message) -> int | None:
        # La historia de la app crece con CADA mensaje (multi-turno real);
        # run_loop recibe copia, así que aquí mantenemos la fuente de verdad.
        # OJO nombre: `_on_*` en Textual es convención de message handlers —
        # NUNCA usar prefijo _on_ para callbacks propios (colisión silenciosa).
        # T2: devuelve el seq de DB para la lista paralela posición→seq del loop.
        self._history.append(m)
        if self.store is not None and self.session_id is not None:
            return self.store.append_message(self.session_id, m)
        return None

    def _persist_summary(self, from_seq: int, to_seq: int, text: str) -> None:
        # T2: la compactación reemplazó el rango [from_seq, to_seq] por un
        # resumen — se registra en la tabla summaries (append-only) para que
        # load_session reconstruya la misma history al retomar la sesión.
        if self.store is not None and self.session_id is not None:
            self.store.record_summary(self.session_id, from_seq, to_seq, text)

    def _handle_event(self, kind: str, data: dict[str, Any]) -> None:
        """Consumidor de eventos del loop (mismo vocabulario que E2 --json)."""
        if self.ledger is not None and kind == "turn_end":
            self.ledger.turn = data["turn"]
            u = data["usage"]
            self.ledger.record_turn_cost(
                turn=data["turn"],
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read=u.cache_read_tokens,
                cost_usd=u.cost_usd,
            )
        if kind == "text":
            self._turn_text.append(str(data["text"]))
            self._update_stream()
        elif kind == "budget":
            bar = self.query_one("#ctxbar", Static)
            u_note = ""
            if self._last_result is not None:
                lu = self._last_result.usage
                u_note = (
                    f" | último: in={lu.input_tokens} out={lu.output_tokens} "
                    f"cache_read={lu.cache_read_tokens}"
                )
            bar.update(f"{data['breakdown']}{u_note}")
        elif kind == "tool_run":
            args = str(data["args"])
            self._note(f"[tool] {data['name']} {args[:160]}")
        elif kind == "tool_result":
            if data.get("is_error"):
                self._note("[tool] ERROR (ver transcript)", cls="tool-error")
        elif kind == "turn_end":
            u = data["usage"]
            self._note(
                f"[turn {data['turn']}] in={u.input_tokens} out={u.output_tokens} "
                f"cache_read={u.cache_read_tokens}"
            )
            self._flush_stream(force=True)  # vuelco final del turno (no dejar deltas pendientes)
            self._turn_md = None
            self._turn_text = []
        elif kind == "handoff_notice":
            self._note(
                f"[handoff-reset] aviso: {data['tokens']} tokens ≥ umbral "
                f"{data['threshold']} — el modelo escribe el handoff y la "
                f"sesión se compacta a cero ({data['path']})",
                cls="tool-error",
            )
        elif kind == "compaction":
            extra = ""
            if data.get("mode") == "handoff_reset":
                extra = f" (HANDOFF-RESET → {data.get('handoff_path')})"
            if data.get("summary_failed"):
                if data.get("dump_path"):
                    extra = f" (resumen FALLÓ → dump en {data['dump_path']})"
                else:
                    extra = " (resumen FALLÓ: ventana nueva)"
            self._note(
                f"[compaction] micro={data['microcompacted']} "
                f"resumidos={data['summarized']} tokens "
                f"{data['tokens_before']}→{data['tokens_after']}{extra}"
            )
        elif kind == "quasi_stall_warning":
            # T1: el aviso SOFT ya va inyectado al modelo; aquí solo la línea
            # técnica para que el usuario vea POR QUÉ el agente cambia de tono.
            self._note(
                f"[cuasi-stall] aviso al modelo: {data['matches']} llamadas "
                f"cuasi-idénticas (≥{data['similarity']:.0%}) en las últimas "
                f"{data['window']}",
                cls="note-line",
            )
        elif kind == "quasi_stall_ask":
            self._note(
                f"[cuasi-stall] umbral de ASK alcanzado ({data['matches']} "
                "cuasi-idénticas) — esperando tu decisión…",
                cls="note-line",
            )
        elif kind == "quasi_stall_stop":
            self._note(
                f"[cuasi-stall] corrida detenida ({data['matches']} llamadas cuasi-idénticas)",
                cls="tool-error",
            )
        elif kind == "turn_limit_reached":
            self._note(
                f"[muro] límite de {data['max_turns']} turnos alcanzado (turnos: {data['turns']})",
                cls="note-line",
            )
        elif kind == "turn_limit_extended":
            self._note(
                f"[muro] +{data['extra']} turnos concedidos (nuevo tope: {data['max_turns']})",
                cls="note-line",
            )
        elif kind == "turn_limit_handoff":
            self._note(
                f"[muro] generando handoff ({data['grace']} turnos de margen) "
                "— al terminar, cierra tú la sesión o dime 'continúa'",
                cls="note-line",
            )
        elif kind == "turn_limit_unbounded":
            self._note(
                "[muro] tope retirado — la corrida sigue sin muro de turnos "
                "(techo real: presupuesto de contexto + detectores de bucle)",
                cls="note-line",
            )

    # ------------------------------------------------------- transcript

    def _add_user(self, text: str) -> None:
        t = self.query_one("#transcript", VerticalScroll)
        t.mount(Static(f"» {text}", classes="user-line", markup=False))
        t.scroll_end(animate=False)

    def _note(self, text: str, cls: str = "tool-line") -> None:
        t = self.query_one("#transcript", VerticalScroll)
        follow = t.is_vertical_scroll_end  # solo seguir si el usuario está abajo
        t.mount(Static(text, classes=cls, markup=False))
        if follow:
            t.scroll_end(animate=False)

    def _update_stream(self) -> None:
        """Los deltas solo MARCAN sucio el buffer; el timer serializa el
        volcado al Markdown (ver comentario en on_mount — bug real de
        AwaitCompletes concurrentes)."""
        self._stream_dirty = True

    def _flush_stream(self, *, force: bool = False) -> None:
        """Vuelco throttled del stream al widget Markdown del turno.
        force=True = vuelco final incondicional (fin de turno/corrida)."""
        if not self._turn_text:
            return
        if not (force or self._stream_dirty):
            return
        self._stream_dirty = False
        t = self.query_one("#transcript", VerticalScroll)
        follow = t.is_vertical_scroll_end  # bug UX real (20-nov): el scroll del
        # stream arrastraba la pantalla aunque el usuario hubiera subido a leer.
        # Fix: solo seguir al final si YA estaba al final (patrón follow-tail).
        if self._turn_md is None:
            self._turn_md = Markdown("".join(self._turn_text))
            t.mount(self._turn_md)
        else:
            self._turn_md.update("".join(self._turn_text))
        if follow:
            t.scroll_end(animate=False)


def run_tui(
    workdir: Path | None = None,
    session_db: str | None = None,
    skills_extra_dirs: list[Path] | None = None,
    max_turns: int = 90,
    stall_repeats: int = 3,
    quasi_stall: QuasiStallConfig | None = None,
    sandbox: bool | None = None,
    sandbox_net: bool | None = None,
    mcp_config: str | None = None,
    no_mcp: bool = False,
    plugins_extra_dirs: list[Path] | None = None,
    no_plugins: bool = False,
    domain_selection: Any = None,
    run_skillopt: bool | None = None,
) -> int:
    """Entry point del CLI. `textual` es extra opcional (decisión #4).

    D3→TUI: la conexión MCP ocurre DENTRO del loop que Textual usará
    (run_tui_async + App.run_async), nunca antes: un subprocess stdio o el
    Lock del cliente HTTP atados a un loop muerto/cerrado fallan de formas
    silenciosas al ejecutarse en el loop de la app. Fail-soft idéntico al
    headless: servidor caído = aviso honesto + TUI sin él.

    C9 (handoff 11-dic): ``domain_selection`` llega PRE-RESUELTA desde
    main() (el menú interactivo corre ANTES de que Textual tome la
    terminal; resolverlo dentro del loop de la app rompería el stdin)."""
    try:
        import textual  # noqa: F401
    except ImportError:
        print(
            "tlamati: la TUI necesita el extra opcional — instala con: pip install 'tlamati[tui]'",
            file=sys.stderr,
        )
        return 2
    return asyncio.run(
        run_tui_async(
            workdir=workdir,
            session_db=session_db,
            skills_extra_dirs=skills_extra_dirs,
            max_turns=max_turns,
            stall_repeats=stall_repeats,
            quasi_stall=quasi_stall,
            sandbox=sandbox,
            sandbox_net=sandbox_net,
            mcp_config=mcp_config,
            no_mcp=no_mcp,
            plugins_extra_dirs=plugins_extra_dirs,
            no_plugins=no_plugins,
            domain_selection=domain_selection,
            run_skillopt=run_skillopt,
        )
    )


async def run_tui_async(
    workdir: Path | None = None,
    session_db: str | None = None,
    skills_extra_dirs: list[Path] | None = None,
    max_turns: int = 90,
    stall_repeats: int = 3,
    quasi_stall: QuasiStallConfig | None = None,
    sandbox: bool | None = None,
    sandbox_net: bool | None = None,
    mcp_config: str | None = None,
    no_mcp: bool = False,
    plugins_extra_dirs: list[Path] | None = None,
    no_plugins: bool = False,
    domain_selection: Any = None,
    run_skillopt: bool | None = None,
) -> int:
    """Cara asíncrona de la TUI: conecta MCP en ESTE loop (el mismo que
    correrá Textual), pasa las tools pre-cargadas a TlamatiApp y cierra los
    servidores al salir (nunca raise — close_mcp ya es fail-soft)."""
    from tlamati.cli import load_config, resolve_mcp_servers
    from tlamati.mcp.client import close_mcp, load_mcp_servers
    from tlamati.plugins import HookRegistry, load_plugins

    # D2→TUI: los plugins se cargan IGUAL que en headless (cli.py::_run_headless)
    # — discovery fail-soft + línea [plugins] por stderr. Se hace aquí (antes de
    # Textual) porque load_plugins es sync y no depende del loop. El registry
    # viaja a la app, que lo pasa al Registry de tools: sin esto la cara
    # interactiva no captura trayectoria ni aplica hooks de plugin alguno.
    hooks = HookRegistry()
    if not no_plugins:
        cfg = load_config()
        cfg_plugins = cfg.get("plugins") or {}
        extra_dirs = [
            Path(os.path.expanduser(str(d)))
            for d in list(plugins_extra_dirs or []) + list(cfg_plugins.get("extra_dirs") or [])
        ]
        plugin_report = load_plugins(hooks, project_root=Path.cwd(), extra_dirs=extra_dirs)
        print(
            f"[plugins] {len(plugin_report.loaded)} cargado(s), "
            f"{len(plugin_report.failed)} fallido(s)",
            file=sys.stderr,
        )

    # Tarea 4: paridad — skills.skillopt del config aplica también a la TUI
    # (None = decidir por config; True/False = forzado por el llamador).
    if run_skillopt is None:
        run_skillopt = bool((load_config().get("skills") or {}).get("skillopt"))

    mcp_tools: list[Any] = []
    mcp_clients: list[Any] = []
    mcp_load_errors: list[tuple[str, str]] = []
    if not no_mcp:
        servers, mcp_errors = resolve_mcp_servers(load_config(), mcp_config)
        for why in mcp_errors:
            print(f"[mcp] aviso de config: {why}", file=sys.stderr)
        if servers:
            report = await load_mcp_servers(servers)
            mcp_clients = list(report.clients)
            mcp_tools = list(report.tools)
            mcp_load_errors = list(report.errors)

    app = TlamatiApp(
        workdir=workdir,
        session_db=session_db,
        skills_extra_dirs=skills_extra_dirs,
        max_turns=max_turns,
        stall_repeats=stall_repeats,
        quasi_stall=quasi_stall,
        sandbox=sandbox,
        sandbox_net=sandbox_net,
        mcp_tools=mcp_tools,
        mcp_errors=mcp_load_errors,
        mcp_server_names=[c.config.name for c in mcp_clients],
        hooks=hooks,
        domain_selection=domain_selection,
        run_skillopt=bool(run_skillopt),
    )
    try:
        await app.run_async()
    finally:
        # C8 fallback: si la app salio por una via que NO disparo el pipeline
        # (crash, exit() programatico), el destilado de cierre igual corre una
        # vez — _closed lo hace idempotente con el worker de ctrl+q. Fakes y
        # apps sin el contrato C8 (attributo ausente) se saltan el paso.
        if getattr(app, "_closed", None) is False:
            app._closed = True
            from tlamati.memory.session_close import close_session

            summarizer = app.compactor.summarizer if app.compactor else None
            if summarizer is not None and app._history:
                # cierre degradado honesto: la DB ya esta persistida
                with contextlib.suppress(Exception):
                    await close_session(
                        library=app._skill_library,
                        user_root=app._skill_user_root,
                        mem_store=app._mem_store_ref,
                        summarizer=summarizer,
                        messages=app._history,
                        session_id=app.session_id or "tui",
                        run_dream=True,
                        run_skillopt=bool(run_skillopt),
                    )
        # D3: cierre limpio al salir de la TUI (terminate→wait→kill stdio;
        # DELETE de sesión HTTP). Nunca cuelga la salida.
        if mcp_clients:
            await close_mcp(mcp_clients)
    return 0
