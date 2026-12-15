"""E3e PASO C — normalización de rutas Windows a puntos de montaje WSL.

Problema real (autopsia dogfooding sesión 20, seq 21-22): el fundador pegó
``C:\\Users\\usuario\\Desktop\\...`` tal cual y read_file falló con "no such
file: /home/usuario/C:\\Users\\..." — Path() trató la ruta Windows como
relativa. El fundador espera que tlamati "tenga ojos sobre mis archivos en
la computadora" (Hermes WSL resuelve esto de facto vía /mnt/<letra>).

Contrato:

- Input que empieza con letra + ":" + separador (``C:\\``, ``D:/``, ``c:\\``)
  → traducir a ``/mnt/<letra-minúscula>/`` con backslashes→slashes y slashes
  duplicados colapsados.
- IDEMPOTENTE: ``/mnt/c/...`` sale intacto; rutas relativas intactas;
  ``~`` intacto (no toca expanduser, que ya hace _resolve).
- Fallo HONESTO: si el punto de montaje ``/mnt/<letra>`` no existe (no es
  WSL, o la letra no está montada) → WinPathError con mensaje que dice la
  verdad; NUNCA se inventa un path.

Fuera de scope (decisión handoff E3d §5b): detección de "Desktop" genérico;
rutas UNC (``\\\\server\\share``). La normalización letra: resuelve el caso real.
"""

from __future__ import annotations

import re
from pathlib import Path

# Punto de montaje raíz de los drives Windows en WSL. Variable de módulo
# (no constante privada) para que los tests puedan monkeypatchearla a un
# árbol temporal sin tocar /mnt real.
MOUNT_ROOT = Path("/mnt")

# letra + ":" + (separador + resto | fin).  "C:" a secas → raíz del drive.
_DRIVE_RE = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")


class WinPathError(ValueError):
    """El input PARECE ruta Windows pero no se puede traducir honestamente."""


def normalize_win_path(path_str: str) -> str:
    """Traduce una ruta Windows a su equivalente WSL; idempotente.

    Devuelve el string normalizado (listo para Path()). Lanza WinPathError
    si parece ruta Windows pero el drive no está montado — el caller lo
    convierte en un ERROR de tool honesto para el modelo.
    """
    m = _DRIVE_RE.match(path_str)
    if m is None:
        return path_str  # no parece ruta Windows → intacto (relativa, ~, /mnt/...)
    drive = m.group(1).lower()
    rest = m.group(2) or ""
    rest = rest.replace("\\", "/")
    while "//" in rest:
        rest = rest.replace("//", "/")
    rest = rest.strip("/")
    mount = MOUNT_ROOT / drive
    if not mount.is_dir():
        raise WinPathError(
            f"la ruta parece de Windows ({path_str}) pero el drive {drive.upper()}: "
            f"no está montado en {mount} — este sistema no es WSL o el drive no existe"
        )
    if rest:
        return f"{mount}/{rest}"
    return str(mount)


# Token de ruta Windows dentro de un comando shell: letra ":" separador,
# precedida de frontera (no parte de otra palabra/path) y seguida de chars
# de ruta (se corta en whitespace, comillas y operadores shell).
_CMD_TOKEN_RE = re.compile(
    r"""(?<![A-Za-z0-9_/.~-])           # frontera izquierda (no pegar con / ni .)
        (?P<full>[A-Za-z]:[\\/][^\s'"|;&<>()]*)""",
    re.VERBOSE,
)


# Intérpretes de Windows: si el comando los invoca, las rutas C:\ van dirigidas
# a un proceso de WINDOWS y traducirlas a /mnt/c las ROMPE (autopsia 15-dic,
# tarea disco: `powershell.exe -Command "Get-ChildItem C:\ ..."` recibía
# /mnt/c y listaba el cwd UNC en vez del drive). El comando completo se deja
# intacto: el proceso Windows resuelve sus propias rutas.
_WIN_INTERPRETER_RE = re.compile(
    r"(?:^|[\s'\"|;&(])(?:powershell|pwsh|cmd)(?:\.exe)?(?:\s|$)", re.IGNORECASE
)

# Heredoc POSIX: <<'EOF' / <<EOF / <<-EOF ... EOF. El cuerpo es DATO (típicamente
# un script que se escribirá y ejecutará en otro lado), no rutas del shell WSL:
# reescribirlo mutila el script (autopsia 15-dic: `Set-Location C:\` dentro de un
# heredoc llegaba al .ps1 como `Set-Location /mnt/c`).
_HEREDOC_RE = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")


def _heredoc_spans(cmd: str) -> list[tuple[int, int]]:
    """Rangos [inicio,fin) de los cuerpos de heredoc (hasta el delimitador)."""
    spans: list[tuple[int, int]] = []
    for m in _HEREDOC_RE.finditer(cmd):
        delim = m.group(1)
        body_start = cmd.find("\n", m.end())
        if body_start < 0:
            continue
        body_start += 1
        end_re = re.compile(rf"^[ \t]*{re.escape(delim)}[ \t]*$", re.MULTILINE)
        end_m = end_re.search(cmd, body_start)
        spans.append((body_start, end_m.start() if end_m else len(cmd)))
    return spans


def normalize_win_in_command(cmd: str) -> str:
    """Traduce rutas Windows sueltas dentro de un comando shell (tool terminal).

    Best-effort y fail-soft: cada token que no se puede traducir (drive no
    montado) se deja INTACTO — el comando fallará por sí mismo con su propio
    error honesto. No lanza excepciones.

    NO toca (fix auditoría 15-dic): (1) comandos que invocan powershell/pwsh/cmd
    — las rutas van a un proceso Windows; (2) cuerpos de heredoc — son dato
    literal, no rutas del shell WSL.
    """
    if _WIN_INTERPRETER_RE.search(cmd):
        return cmd
    spans = _heredoc_spans(cmd)

    def _sub(m: re.Match[str]) -> str:
        if any(a <= m.start() < b for a, b in spans):
            return m.group("full")
        token = m.group("full")
        try:
            return normalize_win_path(token)
        except WinPathError:
            return token

    return _CMD_TOKEN_RE.sub(_sub, cmd)


# Bug 3 autopsia dogfooding #2: el modelo gastó 8 turnos vagando porque
# ~/Desktop NO existe en WSL y NINGÚN tool le sugirió /mnt/c/Users/<usuario>/.
_WINDOWS_DIR_NAMES = frozenset(
    {"Desktop", "Documents", "Downloads", "Escritorio", "Documentos", "Descargas"}
)


def windows_dir_hint(path: Path) -> str:
    """Si ``path`` no existe y contiene una carpeta típica de usuario Windows
    (Desktop/Documents/Downloads, o su nombre en español), devuelve una pista
    honesta con candidatos REALES encontrados bajo /mnt/*/Users/*/.

    NO auto-resuelve (el fallo sigue siendo honesto): solo sugiere. Devuelve
    "" si no aplica (la ruta existe, no hay carpeta típica, no hay usuarios
    Windows visibles, o no es WSL)."""
    if path.exists():
        return ""
    idx = next((i for i, part in enumerate(path.parts) if part in _WINDOWS_DIR_NAMES), None)
    if idx is None:
        return ""
    tail = path.parts[idx:]
    try:
        users = sorted(p for p in MOUNT_ROOT.glob("*/Users/*") if p.is_dir())
    except OSError:
        return ""
    if not users:
        return ""
    cands = ", ".join(str(u.joinpath(*tail)) for u in users[:3])
    return (
        " PISTA: en WSL ~/Desktop no existe — tus archivos de Windows están"
        f" bajo /mnt/<letra>/Users/. Candidatos encontrados: {cands}"
    )
