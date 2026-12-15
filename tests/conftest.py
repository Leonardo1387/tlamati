"""Fixtures compartidas de la suite.

AUDITORÍA 14-dic: 23 construcciones Compactor(...) sin dump_dir/handoff_dir escribían
TLAMATI_COMPACT_DUMP_*.md y .tlamati/HANDOFF_*.md en el CWD del repo cada
vez que corría pytest (34 dumps basura medidos en la raíz). Esta fixture
autouse redirige el cwd a tmp_path por test: los artefactos de compactación
caen en el tmp de pytest, el repo queda limpio, y los tests que SÍ pasan
dump_dir explícito no cambian. Los tests que necesitan archivos del repo
usan rutas absolutas o monkeypatch.chdir explícito (verificado: suite verde).
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _sandbox_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
