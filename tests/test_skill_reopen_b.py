"""Pieza B (handoff 09-dic): la corrección humana RE-ABRE la skill culpable.

Escenario real (dogfood 09-dic): el humano pega el nombre exacto de un objeto
desde la app y dice "sigue mal". Hoy eso llega en el PROMPT (no en args de tool)
→ el injector no lo veía, y la sesión siguiente creaba una skill PARALELA
mientras la skill falsa seguía viva. Fix: (1) scan de triggers sobre el
mensaje del usuario, (2) rechazo humano + skill unverified → advisory FUERTE
de reopen (patch/edit a la original, nunca create), (3) juez de cierre con
revert_unverified como red.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tlamati.core.messages import Message, ToolCall, Usage
from tlamati.memory.session_close import judge_skills
from tlamati.memory.skill_author import make_skill_authoring_tools, user_skill_root
from tlamati.memory.skill_triggers import SkillTriggerInjector, has_rejection
from tlamati.memory.skills import SkillLibrary, default_skill_roots


def _mk_skill(
    root: Path,
    name: str,
    body: str,
    triggers: list[str] | None = None,
    status: str = "",
    source_session: str = "",
) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    fm = f"---\nname: {name}\ndescription: skill {name} de prueba\n"
    if triggers is not None:
        fm += "triggers:\n" + "".join(f"  - {t}\n" for t in triggers)
    if status:
        fm += f"status: {status}\n"
    if source_session:
        fm += f"provenance:\n  source_session: {source_session}\n"
    fm += "---\n\n"
    p = d / "SKILL.md"
    p.write_text(fm + body, encoding="utf-8")
    return p


class TestRechazoHumano:
    @pytest.mark.parametrize(
        "text",
        [
            "este actor PointLight_UAID_123 sigue mal",
            "no funcionó lo que hiciste",
            "el cuadro no hizo nada",
            "SM_LIB_sofa_3p_01 está mal todavía",
            "the mesh is still broken",
        ],
    )
    def test_frases_detectadas(self, text: str) -> None:
        assert has_rejection(text.lower())

    @pytest.mark.parametrize(
        "text",
        ["arregla el cuadro por favor", "mueve la luz 2 metros", "guarda el nivel"],
    )
    def test_sin_falsos_positivos_obvios(self, text: str) -> None:
        assert not has_rejection(text.lower())


class TestScanMensajeUsuario:
    def test_trigger_en_mensaje_detona_destilado(self, tmp_path: Path) -> None:
        root = tmp_path / "skills"
        _mk_skill(
            root,
            "fix-cuadro",
            "Receta: borrar actor, re-importar, re-asignar MIs.\n",
            triggers=["cuadro", "SM_LIB_"],
        )
        lib = SkillLibrary([root])
        inj = SkillTriggerInjector(lib)
        out = inj.scan_user_message("revisa el cuadro de la sala")
        assert out is not None
        assert "fix-cuadro" in out
        assert "borrar actor" in out

    def test_rechazo_mas_unverified_advisory_fuerte(self, tmp_path: Path) -> None:
        root = tmp_path / "skills"
        _mk_skill(
            root,
            "fix-cuadro",
            "Pasos viejos (falsos).\n",
            triggers=["cuadro"],
            status="unverified",
            source_session="20261209-182609-32af2cb5",
        )
        lib = SkillLibrary([root])
        inj = SkillTriggerInjector(lib)
        out = inj.scan_user_message("el cuadro sigue mal, no hizo nada")
        assert out is not None
        assert "RECHAZO HUMANO" in out
        assert "NO crees una skill nueva" in out
        assert "fix-cuadro" in out
        # provenance como puente: la sesión original es auditable
        assert "20261209-182609-32af2cb5" in out
        assert "skill_manage action=patch/edit" in out

    def test_rechazo_sin_unverified_no_es_advisory_fuerte(self, tmp_path: Path) -> None:
        root = tmp_path / "skills"
        _mk_skill(
            root,
            "verificada",
            "Cuerpo.\n",
            triggers=["cuadro"],
            status="",
        )
        lib = SkillLibrary([root])
        inj = SkillTriggerInjector(lib)
        out = inj.scan_user_message("el cuadro sigue mal")
        assert out is not None
        assert "RECHAZO HUMANO" not in out  # skill verificada: recordatorio normal

    def test_dedup_reopen_por_corrida(self, tmp_path: Path) -> None:
        root = tmp_path / "skills"
        _mk_skill(
            root,
            "fix-cuadro",
            "Pasos.\n",
            triggers=["cuadro"],
            status="unverified",
        )
        lib = SkillLibrary([root])
        inj = SkillTriggerInjector(lib)
        first = inj.scan_user_message("el cuadro sigue mal")
        second = inj.scan_user_message("sigue mal el cuadro, de verdad")
        assert first is not None and "RECHAZO HUMANO" in first
        assert second is None  # una vez por corrida


class TestJuezReopen:
    """El juez de cierre como red: rechazo + create nueva del dominio →
    discard nueva + revert-status de la vieja a unverified."""

    @pytest.fixture()
    def wired(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        fake_home = tmp_path / "home"
        (fake_home / ".local" / "share" / "tlamati" / "skills").mkdir(parents=True)
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        roots = default_skill_roots(tmp_path / "proj", [])
        lib = SkillLibrary(roots)
        uroot = user_skill_root(roots)
        tools = make_skill_authoring_tools(
            lib, uroot, {"session_id": "sess-B", "cwd": str(tmp_path)}
        )
        return lib, uroot, {t.name: t for t in tools}

    async def test_reject_scenario_discard_new_revert_old(self, wired) -> None:
        lib, uroot, tools = wired
        # skill ORIGINAL de una sesión anterior, ya promovida (status "")
        _mk_skill(
            uroot,
            "fix-cuadro",
            "receta vieja\n",
            triggers=["cuadro"],
            status="",
            source_session="sess-OLD",
        )
        lib.rescan()
        # la sesión 2 crea una PARALELA en vez de parchear la original
        await tools["skill_manage"].run(
            {
                "action": "create",
                "name": "fix-cuadro-v2",
                "description": "d",
                "content": "receta nueva paralela",
            }
        )

        def _tc(name: str, args: dict) -> ToolCall:
            return ToolCall(id=f"t-{name}", name=name, arguments=args)

        msgs = [
            Message(role="user", content="SM_Cuadro_UAID_99 sigue mal, no hizo nada"),
            Message(
                role="assistant",
                content="destilo la nueva",
                tool_calls=(
                    _tc(
                        "skill_manage",
                        {
                            "action": "create",
                            "name": "fix-cuadro-v2",
                            "description": "d",
                            "content": "receta nueva paralela",
                        },
                    ),
                ),
            ),
        ]

        class _FakeSummarizer:
            def __init__(self, reply: str) -> None:
                self.reply = reply
                self.calls: list[str] = []

            async def summarize(self, t: str) -> tuple[str | None, Usage]:
                self.calls.append(t)
                return self.reply, Usage(input_tokens=1, output_tokens=1)

        fake = _FakeSummarizer(
            json.dumps(
                {
                    "verdicts": [
                        {
                            "name": "fix-cuadro-v2",
                            "verdict": "discard",
                            "reason": "paralela a fix-cuadro",
                        }
                    ],
                    "revert_unverified": ["fix-cuadro"],
                }
            )
        )
        _verdicts, archived, skipped = await judge_skills(fake, lib, uroot, msgs)
        assert skipped is None
        # la nueva fue archivada
        assert any("fix-cuadro-v2" in p for p in archived)
        assert lib.get("fix-cuadro-v2") is None
        # la original volvió a unverified (red del juez)
        lib.rescan()
        sk = lib.get("fix-cuadro")
        assert sk is not None
        assert sk.status == "unverified"
        # y el extracto del juez CONTUVO el rechazo del humano (Pieza B)
        assert any("sigue mal" in c for c in fake.calls)

    async def test_revert_sobre_skill_inexistente_no_rompe(self, wired) -> None:
        lib, uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "viva", "description": "d", "content": "b"}
        )

        class _FakeSummarizer:
            async def summarize(self, t: str) -> tuple[str | None, Usage]:
                return json.dumps(
                    {
                        "verdicts": [{"name": "viva", "verdict": "keep"}],
                        "revert_unverified": ["fantasma-que-no-existe"],
                    }
                ), Usage(input_tokens=1, output_tokens=1)

        msgs = [
            Message(role="user", content="trabajo"),
            Message(
                role="assistant",
                content="ok",
                tool_calls=(
                    ToolCall(
                        id="t1",
                        name="skill_manage",
                        arguments={"action": "create", "name": "viva"},
                    ),
                ),
            ),
        ]
        _verdicts, _archived, skipped = await judge_skills(_FakeSummarizer(), lib, uroot, msgs)
        assert skipped is None
        sk = lib.get("viva")
        assert sk is not None
        assert sk.status == ""  # keep promovió
