"""Pieza A (handoff 09-dic): las skills destiladas nacen con status
``unverified`` — el auto-reporte del agente NO es evidencia. Promoción a
verificada solo por acción explícita (``verified: true`` tras evidencia real).
Visibilidad en catálogo + advisory del injector + lint advisory.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tlamati.memory.lint import lint_unverified_skills
from tlamati.memory.skill_author import make_skill_authoring_tools, user_skill_root
from tlamati.memory.skill_triggers import SkillTriggerInjector
from tlamati.memory.skills import SkillLibrary, default_skill_roots


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake = tmp_path / "home"
    (fake / ".local" / "share" / "tlamati").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake)
    return fake


@pytest.fixture()
def wired(home: Path, tmp_path: Path):
    roots = default_skill_roots(tmp_path / "proj", [])
    lib = SkillLibrary(roots)
    uroot = user_skill_root(roots)
    tools = make_skill_authoring_tools(lib, uroot, {"session_id": "sess-A", "cwd": str(tmp_path)})
    return lib, uroot, {t.name: t for t in tools}


class TestNacimientoUnverified:
    async def test_create_nace_unverified_en_frontmatter(self, wired) -> None:
        lib, _uroot, tools = wired
        out = await tools["skill_manage"].run(
            {"action": "create", "name": "fix-cuadro", "description": "d", "content": "# b"}
        )
        assert out.startswith("OK")
        sk = lib.get("fix-cuadro")
        assert sk is not None
        assert sk.status == "unverified"
        assert "status: unverified" in sk.path.read_text(encoding="utf-8")

    async def test_catalogo_marca_unverified(self, wired) -> None:
        lib, _uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "marcada", "description": "desc", "content": "b"}
        )
        text = lib.catalog_text()
        assert "(unverified)" in text
        line = next(ln for ln in text.splitlines() if "marcada" in ln)
        assert line.endswith("(unverified)")

    async def test_candidate_y_retired_no_se_rompen(self, wired) -> None:
        lib, uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "cand", "description": "d", "content": "b"}
        )
        # mutación directa al vocabulario existente (lo que hace el juez C8)
        from tlamati.memory.session_close import _set_status

        _set_status(uroot / "cand" / "SKILL.md", "candidate")
        lib.rescan()
        sk = lib.get("cand")
        assert sk is not None
        assert sk.status == "candidate"
        assert "(candidate)" in lib.catalog_text()


class TestPromocionVerificada:
    async def test_patch_con_verified_true_promueve(self, wired) -> None:
        lib, _uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "promo", "description": "d", "content": "base"}
        )
        out = await tools["skill_manage"].run(
            {
                "action": "patch",
                "name": "promo",
                "old_string": "base",
                "new_string": "v2",
                "verified": True,
            }
        )
        assert out.startswith("OK")
        sk = lib.get("promo")
        assert sk is not None
        assert sk.status == ""

    async def test_patch_sin_verified_deja_unverified(self, wired) -> None:
        lib, _uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "nopromo", "description": "d", "content": "base"}
        )
        out = await tools["skill_manage"].run(
            {"action": "patch", "name": "nopromo", "old_string": "base", "new_string": "v2"}
        )
        assert out.startswith("OK")
        sk = lib.get("nopromo")
        assert sk is not None
        assert sk.status == "unverified"

    async def test_edit_preserva_unverified_salvo_verified_true(self, wired) -> None:
        lib, _uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "ed", "description": "d", "content": "b"}
        )
        await tools["skill_manage"].run({"action": "edit", "name": "ed", "content": "cuerpo nuevo"})
        sk = lib.get("ed")
        assert sk is not None
        assert sk.status == "unverified"
        await tools["skill_manage"].run(
            {"action": "edit", "name": "ed", "content": "cuerpo final", "verified": True}
        )
        sk = lib.get("ed")
        assert sk is not None
        assert sk.status == ""


class TestVisibilidadInjector:
    async def test_destilado_anteponer_advisory_unverified(self, wired, tmp_path: Path) -> None:
        lib, uroot, tools = wired
        await tools["skill_manage"].run(
            {
                "action": "create",
                "name": "con-trigger",
                "description": "d",
                "content": "pasos probados del dominio",
            }
        )
        # añadir triggers al frontmatter (simula skill gatillable)
        md = uroot / "con-trigger" / "SKILL.md"
        text = md.read_text(encoding="utf-8")
        md.write_text(text.replace("---\n\n", "triggers: [cuadro]\n---\n\n", 1), encoding="utf-8")
        lib.rescan()
        inj = SkillTriggerInjector(lib)
        out = inj.maybe_inject("mcp_call", {"op": "arreglar el cuadro"})
        assert out is not None
        assert "unverified" in out
        assert "NO validada por humano" in out
        # el advisory va ANTES del destilado
        assert out.index("unverified") < out.index("pasos probados")


class TestLintAdvisory:
    async def test_lint_senala_unverified(self, wired) -> None:
        lib, _uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "vieja", "description": "d", "content": "b"}
        )
        findings = lint_unverified_skills(lib)
        assert [f.entry_a for f in findings] == ["vieja"]
        assert findings[0].kind == "unverified_skill"

    async def test_lint_ignora_verificadas(self, wired) -> None:
        lib, _uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "ok", "description": "d", "content": "cuerpo-base"}
        )
        out = await tools["skill_manage"].run(
            {
                "action": "patch",
                "name": "ok",
                "old_string": "cuerpo-base",
                "new_string": "cuerpo-v2",
                "verified": True,
            }
        )
        assert out.startswith("OK")
        assert lint_unverified_skills(lib) == []
