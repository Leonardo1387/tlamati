"""C9 — Dominios (handoff 11-dic, Parte 3): carga/merge de domains.yaml,
selección explícita e interactiva, render del bloque de prompt.

Fail-soft total: yaml roto, archivo ausente o entrada inválida nunca
crashean — sin dominio = catálogo completo."""

from __future__ import annotations

from pathlib import Path

import pytest

from tlamati.context.domains import (
    DOMAINS_PROJECT,
    Domain,
    DomainSelection,
    DomainWorkspace,
    interactive_select,
    load_domains,
    render_for_prompt,
    resolve_explicit,
)

GLOBAL_YAML = """\
domains:
  docs:
    description: Documentación técnica (guías + API)
    workspaces:
      guias:
        description: Guías paso a paso
        skills:
          - doc-style-guide
          - api-reference-playbook
        context_file: docs/guias/CONTEXTO.md
      api:
        description: Referencia de API
        skills:
          - docs-toolchain-playbook
"""

PROJECT_YAML = """\
domains:
  docs:
    description: Docs del proyecto (pisa global)
    workspaces:
      tutoriales:
        description: Solo tutoriales de este proyecto
        skills:
          - api-reference-playbook
  otro-dominio:
    description: Dominio exclusivo del proyecto
    workspaces:
      unico:
        description: Único
        skills: []
"""


@pytest.fixture()
def global_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake_home = tmp_path / "home"
    cfg_dir = fake_home / ".config" / "tlamati"
    cfg_dir.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    return cfg_dir / "domains.yaml"


@pytest.fixture()
def cwd(tmp_path: Path) -> Path:
    d = tmp_path / "proyecto"
    d.mkdir()
    return d


class TestLoadDomains:
    def test_global_only(self, global_cfg: Path, cwd: Path) -> None:
        global_cfg.write_text(GLOBAL_YAML, encoding="utf-8")
        domains = load_domains(cwd)
        assert len(domains) == 1
        assert domains[0].name == "docs"
        assert [w.name for w in domains[0].workspaces] == ["guias", "api"]
        ws = domains[0].workspaces[0]
        assert ws.skills == ("doc-style-guide", "api-reference-playbook")
        assert ws.context_file == "docs/guias/CONTEXTO.md"

    def test_project_overrides_same_name(self, global_cfg: Path, cwd: Path) -> None:
        global_cfg.write_text(GLOBAL_YAML, encoding="utf-8")
        (cwd / ".tlamati").mkdir()
        (cwd / DOMAINS_PROJECT).write_text(PROJECT_YAML, encoding="utf-8")
        domains = load_domains(cwd)
        by_name = {d.name: d for d in domains}
        # proyecto PISA el dominio docs completo (no merge fino)
        assert [w.name for w in by_name["docs"].workspaces] == ["tutoriales"]
        assert "Docs del proyecto" in by_name["docs"].description
        # y añade su dominio exclusivo; orden: global primero
        assert [d.name for d in domains] == ["docs", "otro-dominio"]

    def test_no_files_empty(self, global_cfg: Path, cwd: Path) -> None:
        assert load_domains(cwd) == ()

    def test_broken_yaml_failsoft(self, global_cfg: Path, cwd: Path) -> None:
        global_cfg.write_text("domains: [roto\n  - :", encoding="utf-8")
        assert load_domains(cwd) == ()

    def test_workspace_without_skills_ok(self, global_cfg: Path, cwd: Path) -> None:
        global_cfg.write_text(
            "domains:\n  d:\n    workspaces:\n      w:\n        description: sin skills\n",
            encoding="utf-8",
        )
        domains = load_domains(cwd)
        assert domains[0].workspaces[0].skills == ()

    def test_domain_without_workspaces_skipped(self, global_cfg: Path, cwd: Path) -> None:
        global_cfg.write_text(
            "domains:\n  vacio:\n    description: sin workspaces\n", encoding="utf-8"
        )
        assert load_domains(cwd) == ()


class TestResolveExplicit:
    def _domains(self) -> tuple[Domain, ...]:
        return (
            Domain(
                name="docs",
                description="Documentación",
                workspaces=(
                    DomainWorkspace("guias", "Guías", ("sk-a", "sk-b"), "ctx.md"),
                    DomainWorkspace("api", "API", ("sk-c",)),
                ),
            ),
        )

    def test_valid_combo(self) -> None:
        sel = resolve_explicit(self._domains(), "docs", "api")
        assert sel is not None
        assert sel.domain.name == "docs"
        assert sel.workspace.name == "api"
        assert len(sel.version) == 12

    def test_unknown_domain(self) -> None:
        assert resolve_explicit(self._domains(), "nope", "x") is None

    def test_unknown_workspace(self) -> None:
        assert resolve_explicit(self._domains(), "docs", "nope") is None

    def test_version_stable(self) -> None:
        a = resolve_explicit(self._domains(), "docs", "guias")
        b = resolve_explicit(self._domains(), "docs", "guias")
        assert a is not None and b is not None and a.version == b.version


class TestInteractiveSelect:
    def _domains(self) -> tuple[Domain, ...]:
        return (
            Domain(
                name="docs",
                description="Documentación",
                workspaces=(
                    DomainWorkspace("guias", "Guías", ("sk-a",)),
                    DomainWorkspace("api", "API", ("sk-b",)),
                ),
            ),
            Domain(
                name="datos",
                description="Datos",
                workspaces=(DomainWorkspace("tablas", "Tablas", ()),),
            ),
        )

    def test_happy_path(self) -> None:
        answers = iter(["1", "2"])
        sel = interactive_select(self._domains(), input_fn=lambda _p: next(answers))
        assert sel is not None
        assert sel.domain.name == "docs"
        assert sel.workspace.name == "api"

    def test_zero_means_no_domain(self) -> None:
        sel = interactive_select(self._domains(), input_fn=lambda _p: "0")
        assert sel is None

    def test_empty_enter_means_no_domain(self) -> None:
        sel = interactive_select(self._domains(), input_fn=lambda _p: "")
        assert sel is None

    def test_out_of_range_then_none(self) -> None:
        sel = interactive_select(self._domains(), input_fn=lambda _p: "99")
        assert sel is None

    def test_eof_failsoft(self) -> None:
        def _eof(_p: str) -> str:
            raise EOFError

        assert interactive_select(self._domains(), input_fn=_eof) is None

    def test_second_stage_abandon(self) -> None:
        """Elige dominio pero abandona en el workspace (Enter) → None."""
        answers = iter(["1", ""])
        sel = interactive_select(self._domains(), input_fn=lambda _p: next(answers))
        assert sel is None

    def test_menu_prints_to_stderr_fn(self) -> None:
        lines: list[str] = []
        interactive_select(
            self._domains(),
            input_fn=lambda _p: "0",
            print_fn=lines.append,
        )
        assert any("docs" in ln for ln in lines)
        assert any("Sin dominio" in ln for ln in lines)


class TestRenderForPrompt:
    def test_block_contents(self) -> None:
        dom = Domain("docs", "Documentación", (DomainWorkspace("api", "API", ("sk-a", "sk-b")),))
        sel = DomainSelection(dom, dom.workspaces[0], "Contexto del workspace.", "abc123def456")
        block = render_for_prompt(sel)
        assert "DOMINIO ACTIVO" in block
        assert "docs" in block and "api" in block
        assert "sk-a, sk-b" in block
        assert "Contexto del workspace." in block

    def test_no_context_no_skills(self) -> None:
        dom = Domain("datos", "", (DomainWorkspace("tablas", "", ()),))
        sel = DomainSelection(dom, dom.workspaces[0], "", "v")
        block = render_for_prompt(sel)
        assert "ninguna cableada" in block

    def test_deterministic(self) -> None:
        dom = Domain("d", "", (DomainWorkspace("w", "", ("s",)),))
        sel = DomainSelection(dom, dom.workspaces[0], "", "v")
        assert render_for_prompt(sel) == render_for_prompt(sel)


class TestContextFileResolution:
    def test_context_file_read_from_dominios_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_home = tmp_path / "home"
        ctx_dir = fake_home / ".local" / "share" / "tlamati" / "dominios" / "docs" / "api"
        ctx_dir.mkdir(parents=True)
        (ctx_dir / "CONTEXTO.md").write_text("Guía del modo VR.", encoding="utf-8")
        monkeypatch.setattr(Path, "home", lambda: fake_home)

        from tlamati.context.domains import resolve_context_file

        ws = DomainWorkspace("api", "API", (), "docs/api/CONTEXTO.md")
        assert resolve_context_file(ws) == "Guía del modo VR."

    def test_missing_context_file_empty(self) -> None:
        from tlamati.context.domains import resolve_context_file

        ws = DomainWorkspace("api", "API", (), "no/existe/CONTEXTO.md")
        assert resolve_context_file(ws) == ""
