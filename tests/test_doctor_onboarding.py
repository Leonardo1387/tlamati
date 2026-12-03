"""Doctor + diagnóstico de API key — regression del onboarding del primer cliente.

Causa raíz: _resolve_api_key tenía un fallback dev invisible (~/.hermes/.env)
y el mensaje de error no listaba las rutas revisadas; el usuario no podía
saber que su yaml no se estaba leyendo. Zero network: el paso de proveedor
se monkeypachea.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tlamati import cli
from tlamati.cli import _api_key_missing_message, _resolve_api_key_with_source, _run_doctor


class TestResolveApiKeyWithSource:
    def test_direct_key_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-env")
        key, fuente = _resolve_api_key_with_source({"api_key": "sk-direct"})
        assert (key, fuente) == ("sk-direct", "provider.api_key")

    def test_env_var_second(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MI_VAR", "sk-env")
        key, fuente = _resolve_api_key_with_source({"api_key_env": "MI_VAR"})
        assert (key, fuente) == ("sk-env", "env:MI_VAR")

    def test_hermes_env_fallback_flagged(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        home = tmp_path
        (home / ".hermes").mkdir()
        (home / ".hermes" / ".env").write_text('OPENROUTER_API_KEY="sk-hidden"\n')
        monkeypatch.setattr(Path, "home", lambda: home)
        key, fuente = _resolve_api_key_with_source({})
        assert key == "sk-hidden"
        assert fuente == "~/.hermes/.env"  # el doctor usa esta marca para el aviso

    def test_nothing_resolves_empty(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        assert _resolve_api_key_with_source({}) == ("", "")


class TestMissingKeyMessage:
    def test_lists_checked_paths_and_doctor(self) -> None:
        msg = _api_key_missing_message({})
        assert "tlamati.yaml" in msg  # ruta relativa revisada (cwd)
        assert ".config/tlamati/config.yaml" in msg
        assert "OPENROUTER_API_KEY" in msg
        assert "tlamati doctor" in msg

    def test_honors_custom_env_var(self) -> None:
        assert "MI_VAR" in _api_key_missing_message({"api_key_env": "MI_VAR"})


class TestDoctor:
    @pytest.fixture()
    def offline(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
        """HOME aislado sin config ni key; proveedor stub (zero network).

        CONFIG_PATHS es una tupla de módulo calculada con el home REAL en
        import time — hay que reemplazarla o el test lee ~/.config de verdad."""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setattr(
            cli,
            "CONFIG_PATHS",
            (Path("tlamati.yaml"), tmp_path / ".config" / "tlamati" / "config.yaml"),
        )
        state: dict[str, Any] = {"calls": 0}

        def fake_fetch(base_url: str, api_key: str) -> list[dict[str, Any]]:
            state["calls"] += 1
            return [{"id": cli.DEFAULT_MODEL}]

        monkeypatch.setattr(cli, "_fetch_openrouter_models", fake_fetch)
        monkeypatch.setattr(cli, "_verify_api_key", lambda base_url, key: None)
        return state

    def test_sin_key_falla_con_exit_1(self, offline: dict[str, Any]) -> None:
        assert _run_doctor() == 1

    def test_con_key_en_config_pasa(self, offline: dict[str, Any]) -> None:
        cfg = Path.home() / ".config" / "tlamati"
        cfg.mkdir(parents=True)
        (cfg / "config.yaml").write_text(
            f"provider:\n  api_key: sk-test-0000\n  model: {cli.DEFAULT_MODEL}\n"
        )
        assert _run_doctor() == 0
        assert offline["calls"] == 1  # el proveedor se verificó de verdad

    def test_modelo_fuera_de_catalogo_falla(self, offline: dict[str, Any]) -> None:
        cfg = Path.home() / ".config" / "tlamati"
        cfg.mkdir(parents=True)
        (cfg / "config.yaml").write_text(
            "provider:\n  api_key: sk-test-0000\n  model: vendor/modelo-inexistente\n"
        )
        assert _run_doctor() == 1

    def test_yaml_del_cwd_gana_y_avisa(
        self, offline: dict[str, Any], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Cliente #1 (03-dic): tlamati.yaml viejo en el cwd eclipsó el config
        del home con key válida → 401. doctor debe delatar la sombra."""
        home_cfg = Path.home() / ".config" / "tlamati"
        home_cfg.mkdir(parents=True)
        (home_cfg / "config.yaml").write_text(
            f"provider:\n  api_key: sk-home\n  model: {cli.DEFAULT_MODEL}\n"
        )
        Path("tlamati.yaml").write_text(
            f"provider:\n  api_key: sk-cwd\n  model: {cli.DEFAULT_MODEL}\n"
        )
        assert _run_doctor() == 0  # funciona, pero con aviso
        out = capsys.readouterr().out
        assert "GANA" in out and "se ignora" in out
        assert "fuente: provider.api_key" in out

    def test_key_rechazada_por_proveedor_falla(
        self, offline: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """401 del cliente #1: /models es público (falso ✓), /key es la prueba real."""
        monkeypatch.setattr(cli, "_verify_api_key", lambda b, k: "RECHAZADA (401)")
        cfg = Path.home() / ".config" / "tlamati"
        cfg.mkdir(parents=True)
        (cfg / "config.yaml").write_text(
            f"provider:\n  api_key: sk-muerta\n  model: {cli.DEFAULT_MODEL}\n"
        )
        assert _run_doctor() == 1

    def test_proveedor_caido_falla(
        self, offline: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(base_url: str, api_key: str) -> list[dict[str, Any]]:
            raise ConnectionError("sin red")

        monkeypatch.setattr(cli, "_fetch_openrouter_models", boom)
        cfg = Path.home() / ".config" / "tlamati"
        cfg.mkdir(parents=True)
        (cfg / "config.yaml").write_text("provider:\n  api_key: sk-test-0000\n")
        assert _run_doctor() == 1
