"""Tests for C7 skill authoring: create/patch/edit/delete, write-target
isolation (user root only), parse-gate (no broken files land), post-write
rescan visibility, linked-file guards."""

from __future__ import annotations

from pathlib import Path

import pytest

from tlamati.memory.skill_author import (
    SKILL_DISTILL_RULE,
    make_skill_authoring_tools,
    user_skill_root,
)
from tlamati.memory.skills import SkillLibrary, default_skill_roots


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake = tmp_path / "home"
    (fake / ".local" / "share" / "tlamati").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake)
    return fake


@pytest.fixture
def wired(home: Path, tmp_path: Path):
    """Library + authoring tools exactly as the CLI wires them."""
    roots = default_skill_roots(tmp_path / "proj", [])
    lib = SkillLibrary(roots)
    tools = {t.name: t for t in make_skill_authoring_tools(lib, user_skill_root(roots))}
    return lib, tools


async def run(tools, tool_name, **args):
    return await tools[tool_name].run(args)


class TestUserRoot:
    def test_resolves_to_user_library_not_project_or_hermes(self, home: Path) -> None:
        roots = default_skill_roots(Path("/x/proj"), [Path("/extra")])
        assert user_skill_root(roots) == home / ".local" / "share" / "tlamati" / "skills"


class TestCreate:
    async def test_create_lands_and_visible_in_catalog(self, wired) -> None:
        lib, tools = wired
        out = await run(
            tools,
            "skill_manage",
            action="create",
            name="blender-lighting",
            description="Setup HDRI lighting in Blender via MCP",
            content="# Lighting\n\n1. set world node\n2. render check\n",
        )
        assert out.startswith("OK")
        sk = lib.get("blender-lighting")
        assert sk is not None
        assert sk.path.is_file()
        assert "blender-lighting" in lib.catalog_text()

    async def test_create_with_category(self, wired) -> None:
        lib, tools = wired
        out = await run(
            tools,
            "skill_manage",
            action="create",
            name="umigrip",
            category="unreal",
            description="desc",
            content="body",
        )
        assert out.startswith("OK")
        sk = lib.get("umigrip")
        assert sk is not None and sk.category == "unreal"

    async def test_duplicate_create_refused(self, wired) -> None:
        lib, tools = wired
        await run(tools, "skill_manage", action="create", name="x", description="d", content="b")
        out = await run(
            tools, "skill_manage", action="create", name="x", description="d", content="b2"
        )
        assert "ERROR" in out and "ya existe" in out
        # content untouched
        assert "b2" not in (lib.get("x").path.read_text())

    async def test_bad_name_refused(self, wired) -> None:
        _, tools = wired
        for bad in ("Bad Name", "../evil", ".hidden", "a/b", "", "x" * 65):
            out = await run(
                tools, "skill_manage", action="create", name=bad, description="d", content="b"
            )
            assert out.startswith("ERROR"), bad

    async def test_missing_fields_refused(self, wired) -> None:
        lib, tools = wired
        mk = {"action": "create", "name": "y"}
        assert "description" in await run(tools, "skill_manage", content="b", **mk)
        assert "content" in await run(tools, "skill_manage", description="d", **mk)
        assert lib.get("y") is None

    async def test_frontmatter_special_chars_survive_parse_gate(self, wired) -> None:
        """The bug class that killed the old workflow: YAML-hostile description."""
        lib, tools = wired
        out = await run(
            tools,
            "skill_manage",
            action="create",
            name="tricky",
            description='When the "quote": breaks [yaml], use this',
            content="body",
        )
        assert out.startswith("OK")
        assert lib.get("tricky") is not None


class TestPatchEdit:
    async def _mk(self, tools) -> None:
        await run(
            tools,
            "skill_manage",
            action="create",
            name="s",
            description="d",
            content="# H\n\nline one\nline two\n",
        )

    async def test_patch_unique(self, wired) -> None:
        lib, tools = wired
        await self._mk(tools)
        out = await run(
            tools,
            "skill_manage",
            action="patch",
            name="s",
            old_string="line one",
            new_string="line UNO",
        )
        assert out.startswith("OK")
        assert "line UNO" in lib.get("s").path.read_text()

    async def test_patch_ambiguous_refused(self, wired) -> None:
        lib, tools = wired
        await self._mk(tools)
        out = await run(
            tools, "skill_manage", action="patch", name="s", old_string="line", new_string="X"
        )
        assert out.startswith("ERROR") and "2 veces" in out
        assert "X" not in lib.get("s").path.read_text()

    async def test_patch_replace_all(self, wired) -> None:
        lib, tools = wired
        await self._mk(tools)
        out = await run(
            tools,
            "skill_manage",
            action="patch",
            name="s",
            old_string="line",
            new_string="X",
            replace_all=True,
        )
        assert out.startswith("OK")
        assert lib.get("s").path.read_text().count("X") == 2

    async def test_edit_replaces_body_keeps_catalog(self, wired) -> None:
        lib, tools = wired
        await self._mk(tools)
        out = await run(tools, "skill_manage", action="edit", name="s", content="nuevo cuerpo")
        assert out.startswith("OK")
        assert "line one" not in lib.get("s").path.read_text()
        assert lib.get("s") is not None

    async def test_patch_on_readonly_root_refused(self, home: Path, tmp_path: Path) -> None:
        # hermes-style fallback root visible but NOT writable via these tools
        hd = home / ".hermes" / "skills" / "legacy"
        hd.mkdir(parents=True)
        (hd / "SKILL.md").write_text(
            "---\nname: legacy\ndescription: d\n---\n\nbody\n", encoding="utf-8"
        )
        roots = default_skill_roots(tmp_path / "proj", [])
        lib = SkillLibrary(roots)
        assert lib.get("legacy") is not None  # readable via fallback
        tools = {t.name: t for t in make_skill_authoring_tools(lib, user_skill_root(roots))}
        out = await run(
            tools, "skill_manage", action="patch", name="legacy", old_string="body", new_string="x"
        )
        assert out.startswith("ERROR") and "solo-lectura" in out


class TestDeleteAndFiles:
    async def test_delete_removes_from_catalog(self, wired) -> None:
        lib, tools = wired
        await run(tools, "skill_manage", action="create", name="d1", description="x", content="b")
        out = await run(tools, "skill_manage", action="delete", name="d1")
        assert out.startswith("OK") and lib.get("d1") is None

    async def test_write_file_after_create(self, wired) -> None:
        lib, tools = wired
        await run(tools, "skill_manage", action="create", name="s", description="d", content="b")
        out = await run(
            tools,
            "skill_write_file",
            name="s",
            file_path="references/notes.md",
            file_content="# notes",
        )
        assert out.startswith("OK")
        assert (lib.get("s").dir / "references" / "notes.md").is_file()

    async def test_write_file_bad_subdir_refused(self, wired) -> None:
        _lib, tools = wired
        await run(tools, "skill_manage", action="create", name="s", description="d", content="b")
        assert "ERROR" in await run(
            tools, "skill_write_file", name="s", file_path="../../etc/x", file_content=""
        )
        assert "ERROR" in await run(
            tools, "skill_write_file", name="s", file_path="scripts/../../../y", file_content=""
        )

    async def test_write_file_needs_skill(self, wired) -> None:
        _, tools = wired
        out = await run(
            tools, "skill_write_file", name="ghost", file_path="references/a.md", file_content="x"
        )
        assert "ERROR" in out

    async def test_remove_file(self, wired) -> None:
        lib, tools = wired
        await run(tools, "skill_manage", action="create", name="s", description="d", content="b")
        await run(
            tools, "skill_write_file", name="s", file_path="assets/a.png.txt", file_content="x"
        )
        out = await run(tools, "skill_remove_file", name="s", file_path="assets/a.png.txt")
        assert out.startswith("OK")
        assert not (lib.get("s").dir / "assets" / "a.png.txt").exists()


class TestPromptRule:
    def test_rule_text_mentions_tool_and_honesty(self) -> None:
        assert "skill_manage" in SKILL_DISTILL_RULE
        assert "NUNCA" in SKILL_DISTILL_RULE
        assert "~/.local/share/tlamati" in SKILL_DISTILL_RULE


class TestCategoryWriteFile:
    """Bug real dogfooding 12-dic: skill con category vive en
    user_root/<cat>/<name>; skill_write_file buscaba user_root/<name> y daba
    'raíz de solo-lectura' FALSA para skills de la librería de usuario."""

    async def test_write_file_into_categorized_skill(self, wired) -> None:
        lib, tools = wired
        await run(
            tools,
            "skill_manage",
            action="create",
            name="sk",
            category="creative",
            description="d",
            content="b",
        )
        out = await run(
            tools, "skill_write_file", name="sk", file_path="references/x.md", file_content="# x"
        )
        assert out.startswith("OK")
        assert (lib.get("sk").dir / "references" / "x.md").is_file()

    async def test_write_file_still_refuses_readonly_root(self, home: Path, tmp_path: Path) -> None:
        hd = home / ".hermes" / "skills" / "legacy"
        hd.mkdir(parents=True)
        (hd / "SKILL.md").write_text(
            "---\nname: legacy\ndescription: d\n---\n\nbody\n", encoding="utf-8"
        )
        roots = default_skill_roots(tmp_path / "proj", [])
        lib = SkillLibrary(roots)
        assert lib.get("legacy") is not None
        tools = {t.name: t for t in make_skill_authoring_tools(lib, user_skill_root(roots))}
        out = await run(
            tools, "skill_write_file", name="legacy", file_path="references/z.md", file_content="x"
        )
        assert out.startswith("ERROR")


class TestCategoryPatchEdit:
    """Bug real dogfooding 12-dic #2: skill_manage patch/edit sobre skill con
    category caía en user_root/<name> (inexistente) y devolvía
    'raíz de solo-lectura' FALSA aunque la skill SÍ está en la librería de
    usuario. Mismo fix que skill_write_file."""

    async def test_patch_into_categorized_skill(self, wired) -> None:
        lib, tools = wired
        await run(
            tools,
            "skill_manage",
            action="create",
            name="sk",
            category="creative",
            description="d",
            content="# H\n\nline one\n",
        )
        out = await run(
            tools,
            "skill_manage",
            action="patch",
            name="sk",
            old_string="line one",
            new_string="line UNO",
        )
        assert out.startswith("OK")
        assert "line UNO" in lib.get("sk").path.read_text()

    async def test_edit_into_categorized_skill(self, wired) -> None:
        lib, tools = wired
        await run(
            tools,
            "skill_manage",
            action="create",
            name="sk",
            category="creative",
            description="d",
            content="old body",
        )
        out = await run(tools, "skill_manage", action="edit", name="sk", content="new body")
        assert out.startswith("OK")
        assert "new body" in lib.get("sk").path.read_text()

    async def test_patch_still_refuses_readonly_root(self, home: Path, tmp_path: Path) -> None:
        hd = home / ".hermes" / "skills" / "legacy"
        hd.mkdir(parents=True)
        (hd / "SKILL.md").write_text(
            "---\nname: legacy\ndescription: d\n---\n\nbody\n", encoding="utf-8"
        )
        roots = default_skill_roots(tmp_path / "proj", [])
        lib = SkillLibrary(roots)
        tools = {t.name: t for t in make_skill_authoring_tools(lib, user_skill_root(roots))}
        out = await run(
            tools, "skill_manage", action="patch", name="legacy", old_string="body", new_string="x"
        )
        assert out.startswith("ERROR") and "solo-lectura" in out


class TestPromoteReadOnlySkill:
    """Catch-22 dogfood 10-dic: patch/edit rechazan una skill de raíz
    read-only con 'créala con create'... y create la rechazaba con 'ya
    existe' (el catálogo ve TODAS las raíces). Skill eternamente ineditable.
    Fix: create PROMUEVE — copia nueva en la user root, la original intacta."""

    @staticmethod
    def _readonly_lib(home: Path, tmp_path: Path):
        hd = home / ".hermes" / "skills" / "legacy"
        hd.mkdir(parents=True)
        (hd / "SKILL.md").write_text(
            "---\nname: legacy\ndescription: d vieja\n---\n\nbody viejo\n",
            encoding="utf-8",
        )
        roots = default_skill_roots(tmp_path / "proj", [])
        lib = SkillLibrary(roots)
        tools = {t.name: t for t in make_skill_authoring_tools(lib, user_skill_root(roots))}
        return lib, tools, hd

    async def test_create_promotes_readonly_skill_to_user_root(
        self, home: Path, tmp_path: Path
    ) -> None:
        lib, tools, hd = self._readonly_lib(home, tmp_path)
        assert lib.get("legacy") is not None
        out = await run(
            tools,
            "skill_manage",
            action="create",
            name="legacy",
            description="d mejorada",
            content="body nuevo",
        )
        assert out.startswith("OK"), out
        sk = lib.get("legacy")
        # la copia nueva vive en la user root y sombrea a la read-only
        assert sk is not None and str(sk.path).startswith(str(user_skill_root(lib.roots)))
        assert "body nuevo" in sk.path.read_text()
        # NO destructivo: la original sigue intacta para otros consumidores
        assert "body viejo" in (hd / "SKILL.md").read_text()
        # y ahora SÍ es editable (el Catch-22 murió)
        out2 = await run(
            tools,
            "skill_manage",
            action="patch",
            name="legacy",
            old_string="body nuevo",
            new_string="body editado",
        )
        assert out2.startswith("OK"), out2

    async def test_create_with_category_also_promotes(self, home: Path, tmp_path: Path) -> None:
        lib, tools, _ = self._readonly_lib(home, tmp_path)
        out = await run(
            tools,
            "skill_manage",
            action="create",
            name="legacy",
            category="devops",
            description="d",
            content="b",
        )
        assert out.startswith("OK"), out
        assert lib.get("legacy").category == "devops"

    async def test_create_still_refused_when_in_user_root(self, wired) -> None:
        """La colisión REAL (misma raíz) sigue rechazada — sin doble escritura."""
        lib, tools = wired
        await run(tools, "skill_manage", action="create", name="x", description="d", content="b1")
        out = await run(
            tools, "skill_manage", action="create", name="x", description="d", content="b2"
        )
        assert "ERROR" in out and "ya existe" in out
        assert "b2" not in lib.get("x").path.read_text()
