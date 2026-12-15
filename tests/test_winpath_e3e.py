"""E3e PASO C — tests de normalización de rutas Windows → /mnt/<letra>.

MOUNT_ROOT se monkeypachea a un árbol tmp para no depender del /mnt real
(portable a CI Linux sin WSL). Tests de sandbox con bwrap: skip si no está.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tlamati.tools import winpath
from tlamati.tools.files import make_file_tools
from tlamati.tools.winpath import WinPathError, normalize_win_in_command, normalize_win_path


@pytest.fixture()
def fake_mnt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Árbol /mnt falso con drives c y d montados."""
    root = tmp_path / "mnt"
    (root / "c" / "Users" / "Admin" / "Desktop").mkdir(parents=True)
    (root / "d" / "dir").mkdir(parents=True)
    (root / "c" / "Users" / "Admin" / "Desktop" / "notas.txt").write_text(
        "hola windows", encoding="utf-8"
    )
    monkeypatch.setattr(winpath, "MOUNT_ROOT", root)
    return root


# ---------------------------------------------------------------- unit
class TestNormalizeWinPath:
    def test_backslashes(self, fake_mnt: Path) -> None:
        assert normalize_win_path("C:\\Users\\Admin\\Desktop\\notas.txt") == str(
            fake_mnt / "c/Users/Admin/Desktop/notas.txt"
        )

    def test_forward_slashes(self, fake_mnt: Path) -> None:
        assert normalize_win_path("D:/dir/archivo.md") == str(fake_mnt / "d/dir/archivo.md")

    def test_lowercase_drive(self, fake_mnt: Path) -> None:
        assert normalize_win_path("c:\\Users") == str(fake_mnt / "c/Users")

    def test_duplicate_slashes_collapsed(self, fake_mnt: Path) -> None:
        assert normalize_win_path("C:\\\\Users\\\\Admin") == str(fake_mnt / "c/Users/Admin")

    def test_bare_drive_root(self, fake_mnt: Path) -> None:
        assert normalize_win_path("C:") == str(fake_mnt / "c")
        assert normalize_win_path("C:\\") == str(fake_mnt / "c")
        assert normalize_win_path("C:/") == str(fake_mnt / "c")

    def test_idempotent_mnt(self, fake_mnt: Path) -> None:
        intact = "/mnt/c/Users/Admin/Desktop"
        assert normalize_win_path(intact) == intact

    def test_relative_intact(self, fake_mnt: Path) -> None:
        for s in ("src/main.py", "./x.txt", "notas.md", "..", "."):
            assert normalize_win_path(s) == s

    def test_home_intact(self, fake_mnt: Path) -> None:
        assert normalize_win_path("~/code/x.py") == "~/code/x.py"

    def test_absolute_unix_intact(self, fake_mnt: Path) -> None:
        assert normalize_win_path("/home/u/archivo") == "/home/u/archivo"

    def test_drive_not_mounted_honest_error(self, fake_mnt: Path) -> None:
        with pytest.raises(WinPathError) as exc:
            normalize_win_path("Z:\\cosas\\x.txt")
        msg = str(exc.value)
        assert "Windows" in msg
        assert "Z:" in msg
        # mensaje honesto: nunca un path inventado
        assert "mnt" in msg

    def test_not_a_drive_letter_colon(self, fake_mnt: Path) -> None:
        # "nota: algo" no es ruta Windows (falta separador tras los dos puntos)
        assert normalize_win_path("nota: algo") == "nota: algo"

    def test_time_like_token_untouched(self, fake_mnt: Path) -> None:
        # un token como "12:30" no empieza con letra → intacto
        assert normalize_win_path("12:30") == "12:30"


class TestNormalizeWinInCommand:
    def test_translates_embedded_paths(self, fake_mnt: Path) -> None:
        cmd = "cat C:\\Users\\Admin\\Desktop\\notas.txt | head -5"
        out = normalize_win_in_command(cmd)
        assert f"cat {fake_mnt}/c/Users/Admin/Desktop/notas.txt | head -5" == out

    def test_quoted_path(self, fake_mnt: Path) -> None:
        cmd = "ls 'C:\\Users\\Admin'"
        out = normalize_win_in_command(cmd)
        assert out == f"ls '{fake_mnt}/c/Users/Admin'"

    def test_unmounted_drive_left_intact(self, fake_mnt: Path) -> None:
        cmd = "cat Z:\\x.txt"
        assert normalize_win_in_command(cmd) == cmd

    def test_no_windows_paths_noop(self, fake_mnt: Path) -> None:
        cmd = "git status && ls /mnt/c/Users"
        assert normalize_win_in_command(cmd) == cmd

    def test_url_untouched(self, fake_mnt: Path) -> None:
        # "https://x" no debe confundirse (la frontera izquierda bloquea)
        cmd = "curl https://example.com/c:/cosa"
        assert normalize_win_in_command(cmd) == cmd

    # ---- fix auditoría 15-dic: intérpretes Windows y heredocs NO se tocan ----
    def test_powershell_command_intact(self, fake_mnt: Path) -> None:
        # autopsia tarea disco: el C:\ va a un proceso WINDOWS; traducirlo
        # a /mnt/c hacía que Get-ChildItem listara el cwd UNC, no el drive.
        cmd = 'powershell.exe -NoProfile -Command "Get-ChildItem C:\\ -Directory"'
        assert normalize_win_in_command(cmd) == cmd

    def test_pwsh_and_cmd_intact(self, fake_mnt: Path) -> None:
        for exe in ("pwsh", "cmd.exe", "POWERSHELL.EXE"):
            cmd = f"{exe} /c dir C:\\Users"
            assert normalize_win_in_command(cmd) == cmd

    def test_heredoc_body_intact(self, fake_mnt: Path) -> None:
        # autopsia: Set-Location C:\ dentro del heredoc llegaba al .ps1 como
        # Set-Location /mnt/c → PowerShell "path is not valid".
        cmd = "cat > x.ps1 <<'EOF'\nSet-Location C:\\\nGet-ChildItem C:\\Users\nEOF"
        assert normalize_win_in_command(cmd) == cmd

    def test_heredoc_unquoted_and_dash_intact(self, fake_mnt: Path) -> None:
        cmd = "cat <<-SCRIPT\nls C:\\Users\n\tSCRIPT"
        assert normalize_win_in_command(cmd) == cmd

    def test_path_outside_heredoc_still_translated(self, fake_mnt: Path) -> None:
        # control positivo: el fix NO desactiva la feature fuera del heredoc.
        cmd = "cat C:\\Users\\Admin <<'EOF'\nC:\\Users\nEOF"
        out = normalize_win_in_command(cmd)
        assert out.startswith(f"cat {fake_mnt}/c/Users/Admin <<'EOF'")
        assert "C:\\Users\nEOF" in out  # cuerpo intacto

    def test_word_containing_cmd_not_interpreter(self, fake_mnt: Path) -> None:
        # "cmdline" no es el intérprete cmd → la traducción sigue viva.
        cmd = "cat cmdline C:\\Users\\Admin"
        out = normalize_win_in_command(cmd)
        assert f"{fake_mnt}/c/Users/Admin" in out


# ---------------------------------------------------------------- integración
def _tool(tools: list[Any], name: str) -> Any:
    return next(t for t in tools if t.name == name)


class TestReadFileIntegration:
    async def test_read_windows_path(self, fake_mnt: Path, tmp_path: Path) -> None:
        tools = make_file_tools(tmp_path)
        result = await _tool(tools, "read_file").run(
            {"path": "C:\\Users\\Admin\\Desktop\\notas.txt"}
        )
        assert "hola windows" in result
        assert not result.startswith("ERROR")

    async def test_read_unmounted_drive_honest(self, fake_mnt: Path, tmp_path: Path) -> None:
        tools = make_file_tools(tmp_path)
        result = await _tool(tools, "read_file").run({"path": "Z:\\cosas\\x.txt"})
        assert result.startswith("ERROR")
        assert "Windows" in result

    async def test_write_and_edit_windows_path(self, fake_mnt: Path, tmp_path: Path) -> None:
        tools = make_file_tools(tmp_path)
        target = "D:\\dir\\nuevo.txt"
        r = await _tool(tools, "write_file").run({"path": target, "content": "v1"})
        assert r.startswith("wrote")
        assert (fake_mnt / "d/dir/nuevo.txt").read_text(encoding="utf-8") == "v1"
        r2 = await _tool(tools, "edit").run(
            {"path": target, "old_string": "v1", "new_string": "v2"}
        )
        assert "edited" in r2
        assert (fake_mnt / "d/dir/nuevo.txt").read_text(encoding="utf-8") == "v2"


class TestSearchIntegration:
    async def test_search_windows_dir(self, fake_mnt: Path, tmp_path: Path) -> None:
        pytest.importorskip("shutil")
        import shutil

        if shutil.which("rg") is None:
            pytest.skip("ripgrep no instalado")
        from tlamati.tools.search import make_search_tools

        tools = make_search_tools(tmp_path)
        result = await _tool(tools, "search_files").run(
            {"pattern": "hola windows", "path": "C:\\Users\\Admin\\Desktop"}
        )
        assert "notas.txt" in result

    async def test_search_unmounted_honest(self, fake_mnt: Path, tmp_path: Path) -> None:
        from tlamati.tools.search import make_search_tools

        tools = make_search_tools(tmp_path)
        result = await _tool(tools, "search_files").run({"pattern": "x", "path": "Z:\\no\\existe"})
        assert result.startswith("ERROR")
        assert "Windows" in result


# ---------------------------------------------------------------- sandbox real
@pytest.mark.skipif(not Path("/mnt/c").is_dir(), reason="sin /mnt/c (no es WSL) — sandbox test N/A")
class TestSandboxSeesMntC:
    def test_bwrap_exposes_mnt_c(self) -> None:
        """OJO SANDBOX del handoff E3e §1b: ¿/mnt/c es visible DENTRO de la
        jaula? El perfil bindea / completo read-only, así que /mnt/c debe
        entrar. Prueba REAL con bwrap, no asumida."""
        import shutil
        import subprocess

        if shutil.which("bwrap") is None:
            pytest.skip("bwrap no instalado")
        from tlamati.sandbox.bwrap import SandboxProfile, wrap_command

        # archivo semilla real en /tmp (ro-bind / incluye /tmp)
        wrapped = wrap_command(
            "ls /mnt/c >/dev/null && echo MNT_C_VISIBLE",
            SandboxProfile(workdir=Path("/tmp")),
        )
        assert wrapped is not None
        proc = subprocess.run(wrapped, shell=True, capture_output=True, text=True, timeout=30)
        assert "MNT_C_VISIBLE" in proc.stdout
        assert proc.returncode == 0


class TestWindowsDirHint:
    """Bug 3 autopsia dogfooding #2: ~/Desktop no existe en WSL y ningún tool
    sugería /mnt/c/Users/<usuario>/Desktop — el modelo vagó 8 turnos."""

    def test_hint_on_missing_desktop(self, fake_mnt: Path) -> None:
        from tlamati.tools.winpath import windows_dir_hint

        missing = Path.home() / "Desktop" / "notas.txt"
        if missing.exists():
            pytest.skip("~/Desktop existe de verdad en esta máquina")
        hint = windows_dir_hint(missing)
        assert "PISTA" in hint
        assert str(fake_mnt / "c/Users/Admin/Desktop/notas.txt") in hint

    def test_no_hint_for_plain_missing_path(self, fake_mnt: Path) -> None:
        from tlamati.tools.winpath import windows_dir_hint

        assert windows_dir_hint(Path("/tmp/seguro-no-existe/archivo.txt")) == ""

    def test_no_hint_when_existing(self, fake_mnt: Path) -> None:
        from tlamati.tools.winpath import windows_dir_hint

        real = fake_mnt / "c/Users/Admin/Desktop/notas.txt"
        assert windows_dir_hint(real) == ""

    def test_no_hint_without_windows_users(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tlamati.tools.winpath import windows_dir_hint

        empty = tmp_path / "mnt-vacio"
        empty.mkdir()
        monkeypatch.setattr(winpath, "MOUNT_ROOT", empty)
        assert windows_dir_hint(Path("/no/monta/Desktop/x.txt")) == ""

    async def test_read_file_error_includes_hint(self, fake_mnt: Path, tmp_path: Path) -> None:
        tools = {t.name: t for t in make_file_tools(tmp_path)}
        missing = Path.home() / "Desktop" / "notas.txt"
        if missing.exists():
            pytest.skip("~/Desktop existe de verdad en esta máquina")
        out = await tools["read_file"].run({"path": str(missing)})
        assert out.startswith("ERROR: no such file")  # fallo honesto intacto
        assert "PISTA" in out
        assert "c/Users/Admin/Desktop/notas.txt" in out
