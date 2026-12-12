"""SkillTriggerInjector — presencia de skills por gatillo (handoff 08-dic §2).

Auditoría ryders 08-dic: 26 skill_view en 57 sesiones; el conocimiento
destilado crece pero el ACCESO no (Qwen no llama skill_view voluntariamente).
Fix: al tocar un tool cuyo nombre/args contienen un trigger de una skill no
cargada, se inyecta su DESTILADO adjunto al tool result (donor:
late_instructions NIVEL 1a — advisory, dedup por versión, prefijo intacto).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tlamati.memory.skill_triggers import (
    DESTILADO_MAX,
    SkillTriggerInjector,
    distill,
    skill_triggers,
)
from tlamati.memory.skills import SkillLibrary
from tlamati.tools.registry import Permission, Registry, Tool


def _mk_skill(
    root: Path, name: str, body: str, triggers: list[str] | None = None, category: str = ""
) -> Path:
    d = root / category / name if category else root / name
    d.mkdir(parents=True, exist_ok=True)
    fm = f"---\nname: {name}\ndescription: skill {name} de prueba\n"
    if triggers is not None:
        fm += "triggers:\n" + "".join(f"  - {t}\n" for t in triggers)
    fm += "---\n\n"
    p = d / "SKILL.md"
    p.write_text(fm + body, encoding="utf-8")
    return p


@pytest.fixture()
def lib(tmp_path: Path) -> SkillLibrary:
    root = tmp_path / "skills"
    _mk_skill(
        root,
        "puentes-mcp",
        "Firmas MCP medidas:\n- toolset_name CUALIFICADO completo.\n"
        '- arguments: {"actor": {"refPath": "..."}}.\n',
        triggers=["mcp_unreal_", ":8000", "unreal"],
    )
    _mk_skill(root, "sin-triggers", "Cuerpo cualquiera.\n")
    _mk_skill(
        root,
        "con-destilado",
        "intro ignorada\n\n<!-- destilado -->\nSOLO ESTO entra."
        "\n<!-- /destilado -->\n\nresto ignorado\n",
        triggers=["destilame"],
    )
    return SkillLibrary([root])


class TestTriggersYDestilado:
    def test_skill_sin_triggers_es_silenciosa(self, lib: SkillLibrary) -> None:
        sk = lib.get("sin-triggers")
        assert sk is not None
        assert skill_triggers(sk) == ()
        inj = SkillTriggerInjector(lib)
        # ningún trigger declarado → jamás detona, toque lo que toque
        assert inj.maybe_inject("terminal", {"command": "sin-triggers por todos lados"}) is None

    def test_destilado_bloque_marcado(self, lib: SkillLibrary) -> None:
        sk = lib.get("con-destilado")
        assert sk is not None
        d = distill(sk)
        assert d == "SOLO ESTO entra."
        assert "intro ignorada" not in d
        assert "resto ignorado" not in d

    def test_destilado_fallback_primeras_lineas(self, lib: SkillLibrary) -> None:
        sk = lib.get("puentes-mcp")
        assert sk is not None
        d = distill(sk)
        assert "toolset_name CUALIFICADO" in d  # sin bloque → cuerpo completo

    def test_destilado_capado_honesto(self, tmp_path: Path) -> None:
        root = tmp_path / "skills"
        _mk_skill(root, "gorda", "X" * (DESTILADO_MAX + 5000), triggers=["gorda"])
        sk = SkillLibrary([root]).get("gorda")
        assert sk is not None
        d = distill(sk)
        assert len(d) <= DESTILADO_MAX + 40  # cap + marcador
        assert "truncado" in d


class TestMatcher:
    def test_trigger_por_nombre_de_tool(self, lib: SkillLibrary) -> None:
        inj = SkillTriggerInjector(lib)
        out = inj.maybe_inject("mcp_unreal_call_tool", {"tool_name": "find_actors"})
        assert out is not None
        assert "puentes-mcp" in out
        assert "SKILL DETONADA" in out
        assert "skill_view" in out  # sugiere carga completa, no la fuerza

    def test_trigger_por_args(self, lib: SkillLibrary) -> None:
        inj = SkillTriggerInjector(lib)
        out = inj.maybe_inject("terminal", {"command": "curl -s http://127.0.0.1:8000/mcp"})
        assert out is not None
        assert "puentes-mcp" in out

    def test_dedup_una_vez_por_corrida(self, lib: SkillLibrary) -> None:
        inj = SkillTriggerInjector(lib)
        first = inj.maybe_inject("mcp_unreal_call_tool", {})
        assert first is not None
        second = inj.maybe_inject("mcp_unreal_call_tool", {})
        assert second is None  # ya inyectada: silencio

    def test_sin_match_sin_inyeccion(self, lib: SkillLibrary) -> None:
        inj = SkillTriggerInjector(lib)
        assert inj.maybe_inject("read_file", {"path": "/tmp/x.txt"}) is None

    def test_skill_view_marca_como_cargada(self, lib: SkillLibrary) -> None:
        """Si el modelo ya pidió el cuerpo completo, no re-inyectar destilado."""
        inj = SkillTriggerInjector(lib)
        assert inj.maybe_inject("skill_view", {"name": "puentes-mcp"}) is None
        assert inj.maybe_inject("mcp_unreal_call_tool", {}) is None

    def test_case_insensitive(self, lib: SkillLibrary) -> None:
        inj = SkillTriggerInjector(lib)
        out = inj.maybe_inject("terminal", {"command": "UNREAL BuildCookRun"})
        assert out is not None and "puentes-mcp" in out

    def test_reinyeccion_si_el_skill_cambia(self, lib: SkillLibrary) -> None:
        """Dedup por VERSIÓN (sha256[:12]): SKILL.md editado → nueva versión
        → se re-inyecta (contrato LateInstructions)."""
        inj = SkillTriggerInjector(lib)
        assert inj.maybe_inject("mcp_unreal_call_tool", {}) is not None
        assert inj.maybe_inject("mcp_unreal_call_tool", {}) is None
        sk = lib.get("puentes-mcp")
        assert sk is not None
        sk.path.write_text(
            sk.path.read_text(encoding="utf-8") + "\nTrampa NUEVA pagada hoy.\n",
            encoding="utf-8",
        )
        inj2_specs = inj._build_specs()  # caché perezosa construida ANTES del cambio
        # nueva corrida ve la versión nueva:
        inj2 = SkillTriggerInjector(lib)
        out = inj2.maybe_inject("mcp_unreal_call_tool", {})
        assert out is not None and "Trampa NUEVA" in out
        assert inj2_specs  # sanity: la caché vieja sigue viva sin romper

    def test_libreria_none_silencio_total(self) -> None:
        inj = SkillTriggerInjector(None)
        assert inj.maybe_inject("mcp_unreal_call_tool", {}) is None
        assert inj.preload(["x"]) == ""

    def test_preload_workspace_auto_inyecta(self, lib: SkillLibrary) -> None:
        inj = SkillTriggerInjector(lib)
        bloque = inj.preload(["puentes-mcp", "no-existe"])
        assert "SKILLS AUTO-CARGADAS" in bloque
        assert "toolset_name CUALIFICADO" in bloque
        assert "no-existe" not in bloque  # fail-soft: skill ausente = silencio
        # preload marca como cargada: el trigger no la repite
        assert inj.maybe_inject("mcp_unreal_call_tool", {}) is None

    def test_args_no_serializables_no_rompen(self, lib: SkillLibrary) -> None:
        inj = SkillTriggerInjector(lib)
        out = inj.maybe_inject("terminal", {"command": object()})
        assert out is None or isinstance(out, str)  # nunca raise


class TestRegistryIntegracion:
    async def test_el_destilado_llega_al_tool_result(self, lib: SkillLibrary) -> None:
        """E2E sin modelo: Registry.run adjunta el destilado al content del
        tool result (mismo mecanismo que late_instructions NIVEL 1a)."""

        async def fake_run(args):
            return "OK"

        tool = Tool(
            name="mcp_unreal_call_tool",
            description="fake",
            input_schema={"type": "object", "properties": {}},
            run=fake_run,
            permission=Permission.AUTO,
        )
        reg = Registry([tool], skill_triggers=SkillTriggerInjector(lib))
        res = await reg.execute("mcp_unreal_call_tool", {}, tool_call_id="t1")
        assert res.content.startswith("OK")
        assert "SKILL DETONADA" in res.content
        assert "puentes-mcp" in res.content

    async def test_segunda_llamada_sin_recordatorio(self, lib: SkillLibrary) -> None:
        async def fake_run(args):
            return "OK"

        tool = Tool(
            name="mcp_unreal_call_tool",
            description="fake",
            input_schema={"type": "object", "properties": {}},
            run=fake_run,
            permission=Permission.AUTO,
        )
        reg = Registry([tool], skill_triggers=SkillTriggerInjector(lib))
        await reg.execute("mcp_unreal_call_tool", {}, tool_call_id="t1")
        res2 = await reg.execute("mcp_unreal_call_tool", {}, tool_call_id="t2")
        assert "SKILL DETONADA" not in res2.content

    async def test_sin_injector_prefijo_intacto(self) -> None:
        """Sin skill_triggers (None) el Registry se comporta exacto igual."""

        async def fake_run(args):
            return "OK"

        tool = Tool(
            name="mcp_unreal_call_tool",
            description="fake",
            input_schema={"type": "object", "properties": {}},
            run=fake_run,
            permission=Permission.AUTO,
        )
        reg = Registry([tool])
        res = await reg.execute("mcp_unreal_call_tool", {}, tool_call_id="t1")
        assert res.content == "OK"


class TestE2EFakeMCP:
    """E2E con el servidor fake de MCP (FakeUEServer de test_mcp_http_v2):
    el escenario real del dogfood ryders — la primera llamada nativa
    mcp_unreal_call_tool debe traer el destilado de la skill de puentes
    adjunto (criterio de éxito del handoff §2.5: 0 re-pagos de firma)."""

    async def test_call_tool_nativa_detona_destilado(self, lib: SkillLibrary) -> None:
        from tests.test_mcp_http_v2 import FakeUEServer, _client

        from tlamati.mcp.client import make_mcp_tools
        from tlamati.policy.config import Policy, PolicyConfig

        server = FakeUEServer()
        client = _client(server)
        await client.connect()
        tools = make_mcp_tools(client)
        # como el config real P0-c: el dueño relaja las mcp_unreal_* a auto
        policy = Policy(PolicyConfig.from_dict({"tools": {"mcp_unreal_call_tool": "auto"}}))
        reg = Registry(tools, policy=policy, skill_triggers=SkillTriggerInjector(lib))
        res = await reg.execute(
            "mcp_unreal_call_tool",
            {
                "toolset_name": "editor_toolset.toolsets.scene.SceneTools",
                "tool_name": "get_current_level",
                "arguments": {},
            },
            tool_call_id="t1",
        )
        assert not res.is_error
        assert "SKILL DETONADA" in res.content
        assert "puentes-mcp" in res.content
        # segunda llamada: dedup por corrida, sin recordatorio
        res2 = await reg.execute(
            "mcp_unreal_call_tool",
            {
                "toolset_name": "editor_toolset.toolsets.scene.SceneTools",
                "tool_name": "get_current_level",
                "arguments": {},
            },
            tool_call_id="t2",
        )
        assert "SKILL DETONADA" not in res2.content
        await client.close()


class TestDisableModelInvocationTriggers:
    """T2 (handoff 11-dic): disable-model-invocation también silencia los
    triggers — el destilado de una skill reservada al humano no se inyecta
    ni por tool ni por mensaje de usuario."""

    @pytest.fixture()
    def flagged_lib(self, tmp_path: Path) -> SkillLibrary:
        root = tmp_path / "skills"
        d = root / "privada"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: privada\ndescription: skill privada de prueba\n"
            "disable-model-invocation: true\ntriggers:\n  - unreal\n---\n\n"
            "<!-- destilado -->\nSECRETO que no debe inyectarse.\n"
            "<!-- /destilado -->\n",
            encoding="utf-8",
        )
        return SkillLibrary([root])

    def test_maybe_inject_skips_flagged(self, flagged_lib: SkillLibrary) -> None:
        inj = SkillTriggerInjector(flagged_lib)
        assert inj.maybe_inject("terminal", {"command": "unreal build"}) is None

    def test_scan_user_message_skips_flagged(self, flagged_lib: SkillLibrary) -> None:
        inj = SkillTriggerInjector(flagged_lib)
        assert inj.scan_user_message("abre unreal por favor") is None

    def test_preload_skips_flagged(self, flagged_lib: SkillLibrary) -> None:
        """Aunque un workspace la cablee, el preload respeta la restricción."""
        inj = SkillTriggerInjector(flagged_lib)
        assert inj.preload(["privada"]) == ""


class TestSkillsWithoutTriggersList:
    """T3 (handoff 11-dic): skills_without_triggers alimenta el aviso del CLI."""

    def test_excludes_triggered(self, lib: SkillLibrary) -> None:
        # fixture lib: puentes-mcp (triggers), sin-triggers, con-destilado (triggers)
        assert lib.skills_without_triggers() == ["sin-triggers"]
