"""Tests for C3 skills: SKILL.md parsing, catalog stability, skill_view tool,
hermes-library compatibility."""

from __future__ import annotations

from pathlib import Path

import pytest

from tlamati.memory.skills import (
    Skill,
    SkillLibrary,
    builtin_skill_root,
    default_skill_roots,
    hermes_skill_root,
    make_skill_tools,
    parse_skill,
)


def _make_skill(
    root: Path, name: str, desc: str = "Una skill de prueba", category: str = ""
) -> Path:
    d = root / category / name if category else root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n\nCuerpo de la skill.\n",
        encoding="utf-8",
    )
    return d


@pytest.fixture
def lib_root(tmp_path: Path) -> Path:
    root = tmp_path / "skills"
    root.mkdir()
    return root


class TestParsing:
    def test_parse_valid(self, lib_root: Path) -> None:
        d = _make_skill(lib_root, "deploy")
        sk = parse_skill(d / "SKILL.md")
        assert sk is not None
        assert sk.name == "deploy"
        assert sk.description == "Una skill de prueba"
        assert sk.dir == d

    def test_parse_missing_frontmatter_is_none(self, lib_root: Path) -> None:
        d = lib_root / "rota"
        d.mkdir()
        (d / "SKILL.md").write_text("sin frontmatter\n", encoding="utf-8")
        assert parse_skill(d / "SKILL.md") is None

    def test_parse_bad_yaml_is_none(self, lib_root: Path) -> None:
        d = lib_root / "mala"
        d.mkdir()
        (d / "SKILL.md").write_text("---\nname: [roto\n---\n", encoding="utf-8")
        assert parse_skill(d / "SKILL.md") is None

    def test_parse_missing_name_is_none(self, lib_root: Path) -> None:
        d = lib_root / "sin_nombre"
        d.mkdir()
        (d / "SKILL.md").write_text("---\ndescription: x\n---\n", encoding="utf-8")
        assert parse_skill(d / "SKILL.md") is None


class TestLibrary:
    def test_scan_flat_and_nested(self, lib_root: Path) -> None:
        _make_skill(lib_root, "alpha")
        _make_skill(lib_root, "beta", category="devops")
        lib = SkillLibrary([lib_root])
        names = [s.name for s in lib.catalog()]
        assert names == ["alpha", "beta"]
        beta = lib.get("beta")
        assert beta is not None
        assert beta.category == "devops"

    def test_missing_root_skipped(self, lib_root: Path, tmp_path: Path) -> None:
        _make_skill(lib_root, "alpha")
        lib = SkillLibrary([tmp_path / "no-existe", lib_root])
        assert [s.name for s in lib.catalog()] == ["alpha"]

    def test_first_root_wins_on_duplicate(self, lib_root: Path, tmp_path: Path) -> None:
        root2 = tmp_path / "skills2"
        root2.mkdir()
        _make_skill(lib_root, "deploy", desc="proyecto")
        _make_skill(root2, "deploy", desc="usuario")
        lib = SkillLibrary([lib_root, root2])
        deploy = lib.get("deploy")
        assert deploy is not None
        assert deploy.description == "proyecto"

    def test_catalog_text_is_stable_order(self, lib_root: Path) -> None:
        _make_skill(lib_root, "zeta")
        _make_skill(lib_root, "alfa")
        lib = SkillLibrary([lib_root])
        t1 = lib.catalog_text()
        t2 = lib.catalog_text()
        assert t1 == t2  # byte-stable → prefix cache intact
        assert t1.index("alfa") < t1.index("zeta")

    def test_hidden_dirs_skipped(self, lib_root: Path) -> None:
        """hermes compat: .archive/ holds retired skills — never inject them."""
        _make_skill(lib_root, "activa")
        _make_skill(lib_root, "jubilada", category=".archive")
        lib = SkillLibrary([lib_root])
        assert [s.name for s in lib.catalog()] == ["activa"]

    def test_rescan_picks_up_new(self, lib_root: Path) -> None:
        lib = SkillLibrary([lib_root])
        assert lib.catalog() == []
        _make_skill(lib_root, "nueva")
        lib.rescan()
        assert [s.name for s in lib.catalog()] == ["nueva"]

    def test_get_accepts_category_prefixed_name(self, lib_root: Path) -> None:
        """Bug real dogfooding #2: catalog_text publica "creative/x" (con
        prefijo de categoría) pero get() solo aceptaba el nombre pelado →
        4 errores is_error en la sesión. get() debe aceptar ambas formas."""
        _make_skill(lib_root, "doodle", category="creative")
        lib = SkillLibrary([lib_root])
        # el catálogo publica el nombre con prefijo…
        assert "creative/doodle" in lib.catalog_text()
        # …y get() acepta AMBAS formas
        assert lib.get("doodle") is not None
        assert lib.get("creative/doodle") is not None
        prefixed = lib.get("creative/doodle")
        assert prefixed is not None
        assert prefixed.name == "doodle"
        # categoría equivocada también resuelve (el prefijo es informativo)
        assert lib.get("otra-categoria/doodle") is not None
        # inexistente sigue siendo None honesto
        assert lib.get("creative/nope") is None


class TestSkillTools:
    async def test_skill_view_body_and_linked(self, lib_root: Path) -> None:
        d = _make_skill(lib_root, "deploy")
        (d / "references").mkdir()
        (d / "references" / "api.md").write_text("# API\nendpoints", encoding="utf-8")
        lib = SkillLibrary([lib_root])
        view = next(t for t in make_skill_tools(lib) if t.name == "skill_view")
        out = await view.run({"name": "deploy"})
        assert "Cuerpo de la skill" in out
        assert "references/api.md" in out  # linked inventory shown
        out2 = await view.run({"name": "deploy", "file_path": "references/api.md"})
        assert "endpoints" in out2

    async def test_skill_view_unknown_is_honest(self, lib_root: Path) -> None:
        _make_skill(lib_root, "deploy")
        lib = SkillLibrary([lib_root])
        view = next(t for t in make_skill_tools(lib) if t.name == "skill_view")
        out = await view.run({"name": "nope"})
        assert out.startswith("ERROR")
        assert "deploy" in out  # suggests what exists

    async def test_skill_view_empty_library_is_honest(self, tmp_path: Path) -> None:
        """E3d bug menor: con la librería vacía el error decía 'Disponibles: '
        (nada). Ahora explica que no hay raíces configuradas + hint del flag."""
        lib = SkillLibrary([tmp_path / "inexistente"])
        view = next(t for t in make_skill_tools(lib) if t.name == "skill_view")
        out = await view.run({"name": "cualquiera"})
        assert out.startswith("ERROR")
        assert "Disponibles: " not in out
        assert "--skills-dir" in out  # hint accionable

    async def test_skill_view_path_escape_blocked(self, lib_root: Path, tmp_path: Path) -> None:
        secret = tmp_path / "secret.txt"
        secret.write_text("TOP SECRET", encoding="utf-8")
        _make_skill(lib_root, "deploy")
        lib = SkillLibrary([lib_root])
        view = next(t for t in make_skill_tools(lib) if t.name == "skill_view")
        out = await view.run({"name": "deploy", "file_path": "../../secret.txt"})
        assert out.startswith("ERROR")
        assert "TOP SECRET" not in out

    async def test_skill_list_tool(self, lib_root: Path) -> None:
        _make_skill(lib_root, "deploy")
        lib = SkillLibrary([lib_root])
        lst = next(t for t in make_skill_tools(lib) if t.name == "skill_list")
        out = await lst.run({})
        assert "deploy" in out and "(1 skills)" in out

    def test_tools_are_auto_and_not_untrusted(self, lib_root: Path) -> None:
        from tlamati.tools.registry import Permission

        lib = SkillLibrary([lib_root])
        for t in make_skill_tools(lib):
            assert t.permission == Permission.AUTO
            assert not t.produces_untrusted  # local read-only, re-fetchable


class TestT6Ergonomia:
    """T6 — ergonomía de errores: 50% de los errores reales de dogfooding
    venían de skill_view (nombre mal transcrito del catálogo)."""

    def test_get_case_insensitive(self, lib_root: Path) -> None:
        _make_skill(lib_root, "doodle-blackboard-video", category="creative")
        lib = SkillLibrary([lib_root])
        assert lib.get("DOODLE-BLACKBOARD-VIDEO") is not None
        assert lib.get("Creative/doodle-blackboard-video") is not None
        assert lib.get("CREATIVE/Doodle-Blackboard-Video") is not None
        # inexistente sigue siendo None honesto (nunca inventa)
        assert lib.get("video-inexistente") is None

    def test_suggestions_close_matches(self, lib_root: Path) -> None:
        _make_skill(lib_root, "unreal-engine-playbook", category="creative")
        _make_skill(lib_root, "pixel-art", category="creative")
        lib = SkillLibrary([lib_root])
        sugg = lib.suggestions("unreal-engine-playbookk")  # typo de una letra
        assert "unreal-engine-playbook" in sugg
        # nombre sin esperanza → lista vacía (nunca ruido irrelevante)
        assert lib.suggestions("zzz-qqq-xxx") == []

    async def test_skill_view_error_sugiere_candidato(self, lib_root: Path) -> None:
        _make_skill(lib_root, "pixel-art", category="creative")
        lib = SkillLibrary([lib_root])
        view = next(t for t in make_skill_tools(lib) if t.name == "skill_view")
        out = await view.run({"name": "pixel-artt"})
        assert out.startswith("ERROR")
        assert "¿quisiste decir: pixel-art" in out

    async def test_skill_view_error_sin_sugerencia_sigue_listando(self, lib_root: Path) -> None:
        _make_skill(lib_root, "deploy")
        lib = SkillLibrary([lib_root])
        view = next(t for t in make_skill_tools(lib) if t.name == "skill_view")
        out = await view.run({"name": "zzz-inexistente-total"})
        assert out.startswith("ERROR")
        assert "¿quisiste" not in out
        assert "deploy" in out  # el listado plano sigue ahí


class TestRootsAndHermesCompat:
    def test_default_roots_order(self, tmp_path: Path) -> None:
        roots = default_skill_roots(tmp_path, [Path("/extra")])
        assert roots[0] == tmp_path / ".tlamati" / "skills"
        assert Path("/extra") in roots
        # s28: la raíz builtin SIEMPRE es la última (fallback del arnés, nunca
        # autoridad sobre lo que escribió el usuario). E3d: extra va ANTES de
        # hermes; hermes (si existe) queda último ENTRE LAS AJENAS.
        assert roots[-1] == builtin_skill_root()
        if hermes_skill_root().is_dir():
            assert roots[-2] == hermes_skill_root()
            assert roots.index(Path("/extra")) < len(roots) - 2
        else:
            assert Path("/extra") == roots[-2]

    def test_hermes_root_appended_when_present(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "home"
        hermes_dir = fake_home / ".hermes" / "skills"
        hermes_dir.mkdir(parents=True)
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        roots = default_skill_roots(tmp_path / "proj")
        assert (fake_home / ".hermes" / "skills") in roots
        assert roots[-2] == hermes_dir  # s28: builtin ocupa el último asiento

    def test_hermes_root_absent_when_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "home-sin-hermes"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        roots = default_skill_roots(tmp_path / "proj", [Path("/extra")])
        assert (fake_home / ".hermes" / "skills") not in roots
        assert roots[-1] == builtin_skill_root()  # s28: builtin siempre al final
        assert roots[-2] == Path("/extra")

    def test_reads_real_hermes_library_format(self, lib_root: Path) -> None:
        """Compat proof: a skill written EXACTLY like hermes writes them
        (frontmatter + tags + related_skills + body) parses without changes."""
        d = lib_root / "hermes-style"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\n"
            "name: hermes-style\n"
            "description: Formato real de hermes con campos extra.\n"
            "tags: [devops, ci]\n"
            "related_skills: []\n"
            "required_environment_variables: []\n"
            "---\n\n# Body\n\nPasos exactos.\n",
            encoding="utf-8",
        )
        lib = SkillLibrary([lib_root])
        sk: Skill | None = lib.get("hermes-style")
        assert sk is not None
        assert "Formato real" in sk.description


class TestResolveRelevant:
    """T1 (handoff 11-dic): auto-carga al arranque — el harness decide."""

    def test_matches_by_name_token(self, lib_root: Path) -> None:
        _make_skill(lib_root, "blender-game-art", desc="Low-poly assets para juegos")
        _make_skill(lib_root, "deploy", desc="Despliegue a producción")
        lib = SkillLibrary([lib_root])
        hits = lib.resolve_relevant("necesito modelar en blender")
        assert [s.name for s in hits] == ["blender-game-art"]

    def test_matches_by_description(self, lib_root: Path) -> None:
        _make_skill(lib_root, "prod-ops", desc="Despliegue a producción con docker")
        lib = SkillLibrary([lib_root])
        hits = lib.resolve_relevant("quiero un despliegue docker")
        assert [s.name for s in hits] == ["prod-ops"]

    def test_top_limit_and_order(self, lib_root: Path) -> None:
        _make_skill(lib_root, "unreal-a", desc="unreal engine nivel uno")
        _make_skill(lib_root, "unreal-b", desc="unreal engine nivel dos")
        _make_skill(lib_root, "unreal-c", desc="unreal engine nivel tres")
        _make_skill(lib_root, "unreal-d", desc="unreal engine nivel cuatro")
        lib = SkillLibrary([lib_root])
        hits = lib.resolve_relevant("unreal engine", limit=3)
        assert len(hits) == 3
        # límite respeta el orden determinístico (categoría, nombre)
        assert [s.name for s in hits] == ["unreal-a", "unreal-b", "unreal-c"]

    def test_empty_query_no_hits(self, lib_root: Path) -> None:
        _make_skill(lib_root, "deploy", desc="despliegue producción")
        lib = SkillLibrary([lib_root])
        assert lib.resolve_relevant("") == []
        # solo stopwords → sin tokens discriminantes → sin hits
        assert lib.resolve_relevant("que para con una") == []

    def test_skip_excludes_workspace_skills(self, lib_root: Path) -> None:
        _make_skill(lib_root, "unreal-a", desc="unreal engine")
        _make_skill(lib_root, "unreal-b", desc="unreal engine")
        lib = SkillLibrary([lib_root])
        hits = lib.resolve_relevant("unreal engine", skip=["unreal-a"])
        assert [s.name for s in hits] == ["unreal-b"]

    def test_excludes_disable_model_invocation(self, lib_root: Path) -> None:
        d = lib_root / "secreta"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\nname: secreta\ndescription: unreal engine privada\n"
            "disable-model-invocation: true\n---\n\n# Cuerpo\n",
            encoding="utf-8",
        )
        lib = SkillLibrary([lib_root])
        assert lib.resolve_relevant("unreal engine") == []


class TestDisableModelInvocation:
    """T2 (handoff 11-dic): frontmatter disable-model-invocation."""

    def _make_flagged(self, lib_root: Path, name: str, flag: str) -> Skill | None:
        d = lib_root / name
        d.mkdir()
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: skill de prueba\n{flag}\n---\n\n# Cuerpo\n",
            encoding="utf-8",
        )
        return parse_skill(d / "SKILL.md")

    def test_parse_hyphen_form_bool(self, lib_root: Path) -> None:
        sk = self._make_flagged(lib_root, "a", "disable-model-invocation: true")
        assert sk is not None and sk.disable_model_invocation is True
        assert "disable-model-invocation" not in sk.fm_extra  # clave consumida

    def test_parse_underscore_form_string(self, lib_root: Path) -> None:
        sk = self._make_flagged(lib_root, "b", 'disable_model_invocation: "true"')
        assert sk is not None and sk.disable_model_invocation is True

    def test_parse_string_false(self, lib_root: Path) -> None:
        sk = self._make_flagged(lib_root, "c", "disable-model-invocation: false")
        assert sk is not None and sk.disable_model_invocation is False

    def test_default_false(self, lib_root: Path) -> None:
        d = _make_skill(lib_root, "normal")
        sk = parse_skill(d / "SKILL.md")
        assert sk is not None and sk.disable_model_invocation is False

    async def test_skill_view_rejects_flagged(self, lib_root: Path) -> None:
        self._make_flagged(lib_root, "restringida", "disable-model-invocation: true")
        lib = SkillLibrary([lib_root])
        view = next(t for t in make_skill_tools(lib) if t.name == "skill_view")
        out = await view.run({"name": "restringida"})
        assert out.startswith("ERROR")
        assert "disable-model-invocation" in out
        assert "Cuerpo" not in out  # el contenido NO se filtra

    def test_catalog_marks_user_only(self, lib_root: Path) -> None:
        self._make_flagged(lib_root, "restringida", "disable-model-invocation: true")
        _make_skill(lib_root, "libre")
        lib = SkillLibrary([lib_root])
        text = lib.catalog_text()
        line = next(ln for ln in text.splitlines() if "restringida" in ln)
        assert "(solo usuario)" in line
        libre_line = next(ln for ln in text.splitlines() if "libre" in ln)
        assert "(solo usuario)" not in libre_line

    async def test_skill_list_keeps_catalog_visible(self, lib_root: Path) -> None:
        """La skill restringida SÍ aparece en skill_list (transparencia)."""
        self._make_flagged(lib_root, "restringida", "disable-model-invocation: true")
        lib = SkillLibrary([lib_root])
        lst = next(t for t in make_skill_tools(lib) if t.name == "skill_list")
        out = await lst.run({})
        assert "restringida" in out


class TestSkillsWithoutTriggers:
    """T3 (handoff 11-dic): aviso de skills sin triggers declarados."""

    def test_lists_only_triggerless(self, lib_root: Path) -> None:
        _make_skill(lib_root, "sin-triggers")
        d = lib_root / "con-triggers"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\nname: con-triggers\ndescription: x\ntriggers: [unreal, blender]\n"
            "---\n\n# Cuerpo\n",
            encoding="utf-8",
        )
        lib = SkillLibrary([lib_root])
        assert lib.skills_without_triggers() == ["sin-triggers"]


class TestDominiosRoot:
    """Parte 3 (handoff 11-dic): raíz dominios/ en default_skill_roots."""

    def test_dominios_root_in_defaults(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "home"
        (fake_home / ".local" / "share" / "tlamati" / "dominios").mkdir(parents=True)
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        roots = default_skill_roots(tmp_path / "proj")
        assert fake_home / ".local" / "share" / "tlamati" / "dominios" in roots
        # orden: proyecto, usuario, dominios (antes de extra/hermes)
        assert roots.index(fake_home / ".local" / "share" / "tlamati" / "dominios") == 2

    def test_dominios_nested_skill_discovered(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """dominios/<dominio>/<workspace>/tareas/<skill>/SKILL.md es nivel 4
        bajo la raíz → el glob */*/SKILL.md NO lo cubre; el scanner debe
        encontrarlo igual (handoff Parte 3, estructura de carpetas)."""
        fake_home = tmp_path / "home"
        skill_dir = (
            fake_home
            / ".local"
            / "share"
            / "tlamati"
            / "dominios"
            / "archviz"
            / "recorrido-1p"
            / "tareas"
            / "modelado-cascaron"
        )
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: modelado-cascaron\ndescription: Modelado de cascarón\n---\n\n# Cuerpo\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        lib = SkillLibrary([fake_home / ".local" / "share" / "tlamati" / "dominios"])
        assert lib.get("modelado-cascaron") is not None
