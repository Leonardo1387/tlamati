"""s28 — handoff en el muro (HANDOFF_REQUEST=-2) + skill `handoff` builtin.

Invariantes:
1. Handler del muro que devuelve -2 → el loop INYECTA HANDOFF_REQUEST_TEXT como
   user message (al final del turno, caching sacred), emite turn_limit_handoff
   y re-bloquea con tope = turnos + HANDOFF_GRACE_TURNS. NO quita el muro (no
   hay turn_limit_unbounded): si el modelo no cierra en el margen, el muro
   VUELVE a preguntar.
2. -1 sigue quitando el muro (contrato s23 intacto); el centinela -2 no lo
   confunde.
3. Skill builtin: el paquete trae src/tlamati/skills/handoff/SKILL.md, vive en
   builtin_skill_root() (última raíz), y una skill `handoff` de proyecto/usuario
   GANA por dedupe first-root-wins.
4. TurnLimitAskScreen: tecla h / botón handoff = -2; s=-1, c/escape=0, timer=-1
   (contratos s23 intactos).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from tests.test_turn_limit_t3 import NeverEndProvider

from tlamati.context.budget import Budget
from tlamati.core.loop import (
    HANDOFF_GRACE_TURNS,
    HANDOFF_REQUEST,
    HANDOFF_REQUEST_TEXT,
    run_loop,
)
from tlamati.core.messages import Message, MessageEnd, ToolCallArgsDelta, ToolCallStart, Usage
from tlamati.memory.skills import SkillLibrary, builtin_skill_root, default_skill_roots
from tlamati.providers.base import ToolSpec
from tlamati.tools.builtin import make_tools
from tlamati.tools.registry import Registry


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "a.txt").write_text("línea\n" * 50)
    return tmp_path


class HandoffAwareProvider:
    """Tool calls con args únicos hasta que ve HANDOFF_REQUEST_TEXT en el
    historial; entonces hace end_turn honesto (el comportamiento esperado del
    modelo tras la solicitud). Si pasan ``stop_after`` turnos sin haberla
    visto, revienta (el muro no hizo su trabajo)."""

    model = "handoff-aware"

    def __init__(self, stop_after: int = 60) -> None:
        self.n = 0
        self.stop_after = stop_after
        self.saw_request = False
        self.messages_at_request: Sequence[Message] | None = None

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Any]:
        self.n += 1
        if self.n > self.stop_after:
            raise AssertionError("el loop corrió sin muro demasiado rato")
        for m in messages:
            if not self.saw_request and m.role == "user" and m.content == HANDOFF_REQUEST_TEXT:
                self.saw_request = True
                self.messages_at_request = list(messages)
        if self.saw_request:
            yield MessageEnd(stop_reason="end_turn", usage=Usage(input_tokens=10, output_tokens=5))
            return
        tid = f"c{self.n}"
        yield ToolCallStart(id=tid, name="read_file")
        yield ToolCallArgsDelta(
            id=tid, args_json=json.dumps({"path": "a.txt", "offset": self.n * 3})
        )
        yield MessageEnd(stop_reason="tool_use", usage=Usage(input_tokens=10, output_tokens=5))


class TestHandoffWall:
    async def test_menos_dos_inyecta_solicitud_y_cierra_limpio(self, workdir: Path) -> None:
        """Golden path: -2 → solicitud como user message → el modelo ciende y
        hace end_turn. stop=end_turn, NO unbounded, request en history."""
        p = HandoffAwareProvider()
        events: list[tuple[str, dict[str, Any]]] = []
        asks = 0

        async def ask(turns: int) -> int:
            nonlocal asks
            asks += 1
            return HANDOFF_REQUEST

        result = await run_loop(
            p,
            system="s",
            user_prompt="x",
            tools=Registry(make_tools(workdir)),
            budget=Budget(10_000_000),
            max_turns=5,
            stall_repeats=0,
            turn_limit_ask=ask,
            on_event=lambda k, d: events.append((k, d)),
        )
        assert result.stop_reason == "end_turn"
        assert asks == 1  # un solo muro: la solicitud bastó
        kinds = [k for k, _ in events]
        assert kinds.count("turn_limit_handoff") == 1
        assert "turn_limit_unbounded" not in kinds  # -2 NO quita el muro
        assert "turn_limit_extended" not in kinds
        # caching sacred: el request entra al FINAL del turno — el mensaje
        # anterior es tool-result o assistant, y hay al menos uno de ambos.
        hist = result.history
        idx = max(
            i for i, m in enumerate(hist) if m.content == HANDOFF_REQUEST_TEXT
        )
        assert idx > 1 and hist[idx - 1].role in ("tool", "assistant")
        # el margen se refleja en el tope efectivo del muro
        assert result.turns == 6  # 5 del muro + 1 turno tras la inyección

    async def test_modelo_desobediente_el_muro_vuelve(self, workdir: Path) -> None:
        """Si tras la solicitud el modelo NO escribe el handoff (sigue haciendo
        otra cosa), el re-bloque con margen hace que el muro pregunte de nuevo."""
        p = NeverEndProvider(max_calls=60)
        answers = iter([HANDOFF_REQUEST, 0])  # mano: handoff; margen agotado: cerrar
        events: list[tuple[str, dict[str, Any]]] = []
        turns_at_ask: list[int] = []

        async def ask(turns: int) -> int:
            turns_at_ask.append(turns)
            return next(answers)

        result = await run_loop(
            p,
            system="s",
            user_prompt="x",
            tools=Registry(make_tools(workdir)),
            budget=Budget(10_000_000),
            max_turns=5,
            stall_repeats=0,
            turn_limit_ask=ask,
            on_event=lambda k, d: events.append((k, d)),
        )
        assert result.stop_reason == "max_turns"
        assert len(turns_at_ask) == 2
        assert turns_at_ask[0] == 5
        assert turns_at_ask[1] == 5 + HANDOFF_GRACE_TURNS  # margen respetado
        assert [k for k, _ in events if k == "turn_limit_handoff"] == ["turn_limit_handoff"]
        assert any(m.content == HANDOFF_REQUEST_TEXT for m in result.history)

    async def test_menos_uno_sigue_quitando_muro(self, workdir: Path) -> None:
        """Regresión s23: -1 NO se confunde con el centinela -2."""
        from tests.test_wall_s23 import EndsAtProvider

        p = EndsAtProvider(end_at=8)

        async def ask(turns: int) -> int:
            return -1

        events: list[tuple[str, dict[str, Any]]] = []
        result = await run_loop(
            p,
            system="s",
            user_prompt="x",
            tools=Registry(make_tools(workdir)),
            budget=Budget(10_000_000),
            max_turns=5,
            stall_repeats=0,
            turn_limit_ask=ask,
            on_event=lambda k, d: events.append((k, d)),
        )
        assert result.stop_reason == "end_turn"
        assert any(k == "turn_limit_unbounded" for k, _ in events)
        assert not any(k == "turn_limit_handoff" for k, _ in events)


class TestHandoffSkill:
    def test_builtin_contiene_handoff(self) -> None:
        root = builtin_skill_root()
        assert (root / "handoff" / "SKILL.md").is_file()
        lib = SkillLibrary([root])
        sk = lib.get("handoff")
        assert sk is not None
        assert "handoff" in sk.description.lower()
        # plantilla vinculada (linked_files) presente
        assert (sk.dir / "templates" / "HANDOFF-PLANTILLA.md").is_file()

    def test_skill_de_proyecto_gana_sobre_builtin(self, tmp_path: Path) -> None:
        custom = tmp_path / ".tlamati" / "skills" / "handoff"
        custom.mkdir(parents=True)
        (custom / "SKILL.md").write_text(
            "---\nname: handoff\ndescription: reglas del proyecto\n---\ncustom\n",
            encoding="utf-8",
        )
        roots = [tmp_path / ".tlamati" / "skills", builtin_skill_root()]
        lib = SkillLibrary(roots)
        sk = lib.get("handoff")
        assert sk is not None and sk.path.parent == custom

    def test_builtin_es_la_ultima_raiz(self, tmp_path: Path) -> None:
        roots = default_skill_roots(tmp_path)
        assert roots[-1] == builtin_skill_root()

    async def test_solicitud_apunta_a_reglas_del_proyecto(self) -> None:
        """La solicitud de handoff manda al modelo a leer HANDOFF-REGLAS.md del
        proyecto ANTES que la skill builtin (orden de autoridad)."""
        assert "HANDOFF-REGLAS.md" in HANDOFF_REQUEST_TEXT
        assert "skill_view" in HANDOFF_REQUEST_TEXT  # fallback: la skill handoff


class TestTurnLimitScreenHandoff:
    async def _verdict(self, key: str) -> int | None:
        from textual import work
        from textual.app import App as _App

        from tlamati.tui.app import TurnLimitAskScreen

        verdict: dict[str, int | None] = {"v": None}

        class _Host(_App[None]):
            def on_mount(self) -> None:
                self._ask()

            @work
            async def _ask(self) -> None:
                verdict["v"] = await self.push_screen_wait(TurnLimitAskScreen(90))

        async with _Host().run_test() as pilot:
            await pilot.pause()
            await pilot.press(key)
            await pilot.pause()
        return verdict["v"]

    async def test_tecla_h_devuelve_handoff(self) -> None:
        assert await self._verdict("h") == HANDOFF_REQUEST

    async def test_teclas_viejas_intactas(self) -> None:
        assert await self._verdict("s") == -1
        assert await self._verdict("c") == 0
