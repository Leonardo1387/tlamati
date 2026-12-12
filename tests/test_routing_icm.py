"""Tests ICM paso 3 — motor ICM nativo en C6 (handoff PASO2→3 §3).

El contrato gana sobre la prosa libre: si el context_file del workspace es
un ``CONTEXT.md`` (o hay uno junto a él), la capa 2 inyecta el contrato
ESTRUCTURADO (Inputs/Process/Outputs/Check) en vez de prosa. Tolerante y
fail-soft: roto/vacío/ilegible = degradación honesta, NUNCA rompe la
corrida. Invariante duro: SIN contrato el prefijo queda BYTE-IDÉNTICO al
paso 2 (ratchet literal capturado el 11-dic antes del cambio).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tlamati.context.routing import (
    IcmContract,
    load_routing,
    parse_icm_contract,
    render_for_prompt,
    render_icm_contract,
)

# Tabla mínima con workspace "docs" (mismo fixture del paso 2).
TABLE = (
    "| patrón | workspace | contexto |\n"
    "|---|---|---|\n"
    "| *docs* | documentacion | docs/contexto.md |\n"
)
TABLE_CTX_MD = (
    "| patrón | workspace | contexto |\n"
    "|---|---|---|\n"
    "| *docs* | documentacion | docs/CONTEXT.md |\n"
)

CONTRATO_VALIDO = """\
# documentacion — mantener las guías al día

One job: que la documentación refleje el código real.

## Inputs
- Working (this run): `src/tlamati/` (el código bajo documentación)
- Reference (every run): `docs/ICM.md`

Do NOT load: fixtures/, bench/

## Process
1. Leer el código tocado por el cambio.
2. Actualizar la guía correspondiente.

## Outputs
- `docs/*.md` -> actualizado

## Check
- `python -I scripts/links.py` pasa.
"""

CONTRATO_ROTO = """\
# documentacion

Este contrato se rompió: alguien borró las secciones
y dejó solo prosa sin Inputs/Process/Outputs/Check.
"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".tlamati").mkdir(parents=True)
    (root / ".git").mkdir()
    return root


def _write(root: Path, table: str) -> None:
    (root / ".tlamati" / "routing.md").write_text(table, encoding="utf-8")


class TestParserContrato:
    def test_contrato_valido_secciones_orden(self) -> None:
        c = parse_icm_contract(CONTRATO_VALIDO)
        assert c.broken == ""
        assert not c.empty
        assert c.title == "documentacion — mantener las guías al día"
        # "Do NOT load:" vive DENTRO de Inputs (así lo trae la plantilla
        # stage-CONTEXT.md del skill): el parser lo conserva como ítem.
        assert len(c.inputs) == 3
        assert "src/tlamati/" in c.inputs[0]
        assert "Do NOT load" in c.inputs[2]
        assert len(c.process) == 2
        assert c.outputs == ("`docs/*.md` -> actualizado",)
        assert c.check == ("`python -I scripts/links.py` pasa.",)

    def test_sin_secciones_vacio_y_nota_honesta(self) -> None:
        c = parse_icm_contract(CONTRATO_ROTO)
        assert c.empty
        assert c.broken  # degradación honesta, nunca excepción

    def test_texto_vacio_es_vacio(self) -> None:
        assert parse_icm_contract("").empty

    def test_prosa_simple_no_es_contrato(self) -> None:
        assert parse_icm_contract("Prosa libre del workspace docs.").empty

    def test_render_canonico_orden_y_prefijos(self) -> None:
        c = parse_icm_contract(CONTRATO_VALIDO)
        out = render_icm_contract(c)
        assert out.startswith("documentacion")
        for header in ("## Inputs", "## Process", "## Outputs", "## Check"):
            assert header in out
        # orden canónico Inputs → Process → Outputs → Check
        assert out.index("## Inputs") < out.index("## Process")
        assert out.index("## Process") < out.index("## Outputs")
        assert out.index("## Outputs") < out.index("## Check")
        assert "- Working (this run): `src/tlamati/`" in out


class TestContratoEnCapa2:
    def test_context_md_directo_inyecta_contrato(self, repo: Path) -> None:
        _write(repo, TABLE_CTX_MD)
        docs = repo / "docs"
        docs.mkdir()
        (docs / "CONTEXT.md").write_text(CONTRATO_VALIDO, encoding="utf-8")
        r = load_routing(repo, task="escribir docs")
        assert r.active is not None
        assert r.active.contract is not None and not r.active.contract.empty
        out = render_for_prompt(r)
        assert "Contrato ICM del workspace (capa 2):" in out
        assert "## Inputs" in out and "## Check" in out
        # la guía "Do NOT load" de la plantilla vive en Inputs y se conserva
        assert "Do NOT load" in out
        # el encabezado "# One job" de la plantilla NO se inyecta como sección
        assert "One job:" not in out

    def test_sibling_context_md_gana_sobre_prosa(self, repo: Path) -> None:
        _write(repo, TABLE)  # context_file = docs/contexto.md (prosa)
        docs = repo / "docs"
        docs.mkdir()
        (docs / "contexto.md").write_text("PROSA-LEGACY que debería perder", encoding="utf-8")
        (docs / "CONTEXT.md").write_text(CONTRATO_VALIDO, encoding="utf-8")
        r = load_routing(repo, task="escribir docs")
        assert r.active is not None and r.active.contract is not None
        assert "PROSA-LEGACY" not in r.context_block
        assert "## Inputs" in r.context_block

    def test_version_cambia_al_aparecer_contrato(self, repo: Path) -> None:
        _write(repo, TABLE)
        docs = repo / "docs"
        docs.mkdir()
        (docs / "contexto.md").write_text("PROSA-LEGACY", encoding="utf-8")
        v_prosa = load_routing(repo, task="docs").version
        (docs / "CONTEXT.md").write_text(CONTRATO_VALIDO, encoding="utf-8")
        r = load_routing(repo, task="docs")
        assert r.version != v_prosa  # el contrato mueve el hash del prefijo


class TestFailSoftNuncaRompe:
    def test_contrato_roto_degrada_a_prosa_con_nota(self, repo: Path) -> None:
        _write(repo, TABLE)
        docs = repo / "docs"
        docs.mkdir()
        (docs / "contexto.md").write_text("PROSA-DE-RESPALDO", encoding="utf-8")
        (docs / "CONTEXT.md").write_text(CONTRATO_ROTO, encoding="utf-8")
        r = load_routing(repo, task="docs")
        # sin contrato reconocible → prosa legacy + nota honesta
        assert r.active is not None and r.active.contract is None
        assert r.context_block == "PROSA-DE-RESPALDO"
        assert "ilegible o vacío" in r.error
        # la corrida sigue viva (no lanzó)

    def test_context_md_ilegible_degrada_a_prosa(self, repo: Path) -> None:
        _write(repo, TABLE)
        docs = repo / "docs"
        docs.mkdir()
        (docs / "contexto.md").write_text("PROSA-DE-RESPALDO", encoding="utf-8")
        f = docs / "CONTEXT.md"
        f.write_text(CONTRATO_VALIDO, encoding="utf-8")
        f.chmod(0o000)
        try:
            r = load_routing(repo, task="docs")
            assert r.active is not None and r.active.contract is None
            assert r.context_block == "PROSA-DE-RESPALDO"
            assert "ilegible o vacío" in r.error
        finally:
            f.chmod(0o644)

    def test_context_md_directo_roto_sin_prosa_de_respaldo(self, repo: Path) -> None:
        # context_file = CONTEXT.md directamente, y está vacío: no hay prosa
        # de respaldo → context_block vacío + nota honesta, NUNCA excepción.
        _write(repo, TABLE_CTX_MD)
        docs = repo / "docs"
        docs.mkdir()
        (docs / "CONTEXT.md").write_text(CONTRATO_ROTO, encoding="utf-8")
        r = load_routing(repo, task="docs")
        assert r.active is not None and r.active.contract is None
        assert r.context_block == CONTRATO_ROTO.strip()  # prosa fiel, sin parseo
        assert "ilegible o vacío" in r.error

    def test_path_escape_con_contrato_fuera_del_repo(self, repo: Path, tmp_path: Path) -> None:
        (tmp_path / "CONTEXT.md").write_text(CONTRATO_VALIDO, encoding="utf-8")
        _write(repo, "| patrón | workspace | contexto |\n|-|-|-|\n| * | a | ../CONTEXT.md |\n")
        r = load_routing(repo, task="x")
        assert r.context_block == ""
        assert r.active is not None and r.active.contract is None
        assert "fuera del proyecto" in r.error


class TestByteIdenticidadSinContrato:
    """Invariante duro del paso 3: sin contrato → prefijo BYTE-IDÉNTICO.

    Ratchet literal capturado el 11-dic con el código del paso 2 (a077f7d):
    fixture docs/contexto.md con prosa simple, BASE fija. Si este test falla,
    alguien rompió la caché del paso 2: revisar ANTES de merge."""

    def test_prosa_byte_identica_al_paso2(self, repo: Path) -> None:
        _write(repo, TABLE)
        docs = repo / "docs"
        docs.mkdir()
        (docs / "contexto.md").write_text("Prosa libre del workspace docs.", encoding="utf-8")
        r = load_routing(repo, task="escribir docs")
        assert r.active is not None and r.active.contract is None
        out = render_for_prompt(r)
        assert out == (
            "\n\n# ROUTING (workspaces — mapa del proyecto)\n"
            f"<!-- routing v:{r.version} -->\n"
            "\n"
            "Mapa completo (capa 1):\n"
            "| patrón | workspace | contexto |\n"
            "|---|---|---|\n"
            "| *docs* | documentacion | docs/contexto.md |\n"
            "\n"
            "Workspace ACTIVO: documentacion (patrón '*docs*').\n"
            "\n"
            "Contexto del workspace (capa 2):\n"
            "Prosa libre del workspace docs."
        )

    def test_version_estable_entre_corridas(self, repo: Path) -> None:
        _write(repo, TABLE)
        docs = repo / "docs"
        docs.mkdir()
        (docs / "contexto.md").write_text("Prosa libre del workspace docs.", encoding="utf-8")
        v1 = load_routing(repo, task="escribir docs").version
        v2 = load_routing(repo, task="escribir docs").version
        assert v1 == v2 == "1feaea64bbb1"  # hash del paso 2, inmóvil sin contrato

    def test_sin_routing_prefijo_intacto(self, repo: Path) -> None:
        r = load_routing(repo)
        assert render_for_prompt(r) == ""


class TestContractoDataclass:
    def test_empty_property(self) -> None:
        vacio = IcmContract(title="t", inputs=(), process=(), outputs=(), check=())
        assert vacio.empty
        lleno = IcmContract(title="t", inputs=("x",), process=(), outputs=(), check=())
        assert not lleno.empty

    def test_render_vacio_da_vacio(self) -> None:
        assert (
            render_icm_contract(IcmContract(title="", inputs=(), process=(), outputs=(), check=()))
            == ""
        )
