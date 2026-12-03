#!/usr/bin/env python3
"""Instalador guiado de Tlamati — un solo archivo, solo stdlib, sin dependencias.

Uso (desde WSL / Linux / macOS):

    curl -fsSL https://raw.githubusercontent.com/Leonardo1387/tlamati/main/install.py -o install.py
    python3 install.py

Dos modos:
  1. GUIADA  — la terminal te lleva paso a paso: instala, pega tu API key,
               valida, prueba y te deja listo para escribir `tlamati`.
  2. MANUAL  — imprime todos los comandos para que los pegues tú.

Flags:
  --manual     entra directo al modo manual
  --yes        no pedir confirmación entre pasos (modo guiada)
  --dry-run    simular sin ejecutar nada (para desarrollo/pruebas)
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_URL = "https://github.com/Leonardo1387/tlamati.git"
SPEC = f"tlamati[tui] @ git+{REPO_URL}"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "qwen/qwen3-coder"
CONFIG_DIR = Path.home() / ".config" / "tlamati"
CONFIG_FILE = CONFIG_DIR / "config.yaml"
LOCAL_BIN = Path.home() / ".local" / "bin"

DRY_RUN = False
AUTO_YES = False

# ---------------------------------------------------------------- utilidades

def es_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def banner() -> None:
    print()
    print("  ╔════════════════════════════════════════════╗")
    print("  ║   TLAMATI — instalador                     ║")
    print("  ╚════════════════════════════════════════════╝")
    print()


def paso(n: int, total: int, titulo: str) -> None:
    print()
    print(f"── Paso {n}/{total}: {titulo} " + "─" * max(0, 40 - len(titulo)))


def correr(cmd: list[str] | str, *, check: bool = True, shell: bool = False,
           timeout: int | None = None) -> Any:
    """Ejecuta un comando mostrándolo antes. En --dry-run solo lo imprime."""
    bonito = cmd if isinstance(cmd, str) else " ".join(cmd)
    print(f"  $ {bonito}")
    if DRY_RUN:
        print("  (dry-run: no se ejecuta)")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    env = dict(os.environ)
    env["PATH"] = f"{LOCAL_BIN}{os.pathsep}{env.get('PATH', '')}"
    return subprocess.run(
        cmd, shell=shell, check=check, env=env, timeout=timeout,
    )


def continuar(mensaje: str = "Presiona ENTER para continuar (Ctrl+C para salir)...") -> None:
    if AUTO_YES or DRY_RUN:
        print(f"  ({mensaje} — auto)")
        return
    try:
        input(f"  {mensaje}")
    except EOFError:
        sys.exit(1)


def preguntar(prompt: str, default: str = "") -> str:
    if DRY_RUN:
        print(f"  {prompt} -> (dry-run: '{default}')")
        return default
    sufijo = f" [{default}]" if default else ""
    resp = input(f"  {prompt}{sufijo}: ").strip()
    return resp or default


# ------------------------------------------------------------------- checks

def check_entorno() -> None:
    sist = platform.system()
    if sist == "Windows":
        print("  ⚠ Estás corriendo esto en Windows nativo (PowerShell/cmd).")
        print("    Tlamati vive en WSL: abre tu terminal de Ubuntu/WSL y vuelve")
        print("    a correr este script ahí.")
        sys.exit(1)
    donde = "WSL" if es_wsl() else sist
    print(f"  ✓ Entorno detectado: {donde}")
    v = sys.version_info
    print(f"  ✓ Python {v.major}.{v.minor}.{v.micro} (para correr este script basta 3.8+)")
    if not shutil.which("curl") and not shutil.which("wget"):
        print("  ⚠ No hay curl ni wget. Instala uno: sudo apt install curl")
        sys.exit(1)
    print("  ✓ curl/wget disponible")


def uv_bin() -> str | None:
    return shutil.which("uv") or (
        str(LOCAL_BIN / "uv") if (LOCAL_BIN / "uv").exists() else None
    )


def tlamati_bin() -> str | None:
    local = LOCAL_BIN / "tlamati"
    return shutil.which("tlamati") or (str(local) if local.exists() else None)


# --------------------------------------------------------------- instalación

def instalar_uv(total: int, n: int) -> str:
    paso(n, total, "Instalar uv (gestor de paquetes de Python)")
    existente = uv_bin()
    if existente:
        print(f"  ✓ uv ya está instalado en {existente}")
        return existente
    print("  uv instala Tlamati y, si hace falta, descarga Python 3.12 él solo.")
    print("  Comando oficial de astral.sh (los creadores de uv):")
    continuar()
    correr("curl -LsSf https://astral.sh/uv/install.sh | sh", shell=True)
    uv = uv_bin()
    if not uv and not DRY_RUN:
        print("  ⚠ uv no quedó en el PATH. Intenta: source ~/.bashrc  y vuelve a correr el script.")
        sys.exit(1)
    print(f"  ✓ uv listo ({uv or LOCAL_BIN / 'uv'})")
    return uv or str(LOCAL_BIN / "uv")


def instalar_tlamati(uv: str, total: int, n: int) -> str:
    paso(n, total, "Instalar Tlamati")
    existente = tlamati_bin()
    if existente and preguntar(
        "  Ya existe tlamati. ¿Reinstalar/actualizar? (s/N)", "n"
    ).lower().startswith("s"):
        existente = None
    if existente:
        print(f"  ✓ tlamati ya está en {existente}")
        return existente
    print(f"  Se instalará desde: {REPO_URL}")
    print("  (la primera vez tarda 1-3 min: descarga Python 3.12 + dependencias)")
    continuar()
    correr([uv, "tool", "install", SPEC, "--python", "3.12"], timeout=600)
    tl = tlamati_bin()
    if not tl and not DRY_RUN:
        print(f"  ⚠ tlamati no quedó en el PATH. Revisa que {LOCAL_BIN} exista en tu PATH:")
        print("    echo 'export PATH=\"$HOME/.local/bin:$PATH\"' >> ~/.bashrc "
              "&& source ~/.bashrc")
        sys.exit(1)
    print(f"  ✓ Tlamati instalado ({tl or LOCAL_BIN / 'tlamati'})")
    return tl or str(LOCAL_BIN / "tlamati")


# ------------------------------------------------------------------ API key

def validar_key_openrouter(key: str, base_url: str) -> tuple[bool, str]:
    """GET /key en OpenRouter: valida la key sin gastar un solo token."""
    url = base_url.rstrip("/") + "/key"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode())
            info = data.get("data", {})
            # Cliente #1 (03-dic): una management/provisioning key pasa GET /key
            # pero OpenRouter la rechaza en /chat/completions con 401
            # "User not found". Delatarla aquí evita instalar con falso verde.
            if info.get("is_management_key") or info.get("is_provisioning_key"):
                return False, (
                    "es una key ADMINISTRATIVA (management/provisioning): NO sirve "
                    "para chat. Crea una key NORMAL en https://openrouter.ai/settings/keys"
                )
            etiqueta = info.get("label") or info.get("user_id") or "OK"
            limite = info.get("limit")
            extra = f" (límite ${limite})" if limite else ""
            return True, f"key válida: {etiqueta}{extra}"
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False, "la key fue rechazada (401). Revisa que esté completa y sin espacios."
        return False, f"HTTP {e.code} al validar."
    except Exception as e:  # red caída, timeout, DNS...
        return False, f"no se pudo contactar al proveedor: {e}"


def pedir_api_key(total: int, n: int) -> tuple[str, str, str]:
    paso(n, total, "Tu API key")
    print("  Tlamati habla con cualquier proveedor compatible con OpenAI")
    print("  (OpenRouter, DeepInfra, Together, Groq...). Lo más fácil: OpenRouter,")
    print(f"  keys gratis en https://openrouter.ai — modelo por defecto: {DEFAULT_MODEL}")
    print()
    base_url = preguntar("Base URL del proveedor (ENTER = OpenRouter)", OPENROUTER_BASE)
    es_or = "openrouter.ai" in base_url

    while True:
        print()
        print("  Pega tu API key (no se muestra mientras escribes, es normal):")
        key = "***" if DRY_RUN else (
            getpass.getpass("  API key: ").strip().strip('"').strip("'")
        )
        if not key:
            print("  ⚠ Vacía. Inténtalo de nuevo (Ctrl+C para salir).")
            continue
        if es_or and not DRY_RUN:
            print("  Validando contra OpenRouter (sin gastar tokens)...")
            ok, msg = validar_key_openrouter(key, base_url)
            if ok:
                print(f"  ✓ {msg}")
                break
            print(f"  ⚠ {msg}")
            if not preguntar("  ¿Usarla de todos modos? (s/N)", "n").lower().startswith("s"):
                continue
            break
        else:
            print("  (proveedor distinto de OpenRouter: se validará en la prueba final)")
            break

    print()
    print(f"  Modelos recomendados: {DEFAULT_MODEL} (gratis/barato), "
          "anthropic/claude-sonnet-4.5, openai/gpt-4o-mini")
    modelo = preguntar("Modelo (ENTER = " + DEFAULT_MODEL + ")", DEFAULT_MODEL)
    return key, base_url, modelo


def escribir_config(key: str, base_url: str, modelo: str, total: int, n: int) -> None:
    paso(n, total, "Guardar configuración")
    if CONFIG_FILE.exists():
        print(f"  Ya existe {CONFIG_FILE}")
        if not preguntar("  ¿Sobrescribirla? (s/N)", "n").lower().startswith("s"):
            print("  Se conserva la configuración existente.")
            return
    contenido = (
        "# Creado por install.py — configuración de usuario de Tlamati\n"
        "provider:\n"
        f"  model: {modelo}\n"
        f"  base_url: {base_url}\n"
        f'  api_key: "{key}"\n'
    )
    print(f"  Escribiendo {CONFIG_FILE}")
    if DRY_RUN:
        print("  (dry-run: no se escribe)")
        return
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(contenido)
    os.chmod(CONFIG_FILE, 0o600)  # solo el dueño puede leer la key
    print("  ✓ Configuración guardada (permisos 600: solo tú puedes leerla)")


# --------------------------------------------------------------- prueba humo

def prueba_humo(tl: str, total: int, n: int) -> bool:
    paso(n, total, "Prueba de fuego")
    # Trampa del cwd (cliente #1, 03-dic): tlamati prefiere ./tlamati.yaml
    # sobre ~/.config/tlamati/config.yaml. Si el instalador se corre desde un
    # clone con un yaml viejo (key placeholder), la prueba usa ESA key y da
    # 401 aunque el config de usuario esté perfecto. → probar en HOME y avisar.
    cwd_yaml = Path("tlamati.yaml")
    if cwd_yaml.is_file() and cwd_yaml.resolve() != CONFIG_FILE.resolve():
        print(f"  ⚠ Hay un tlamati.yaml en la carpeta actual ({Path.cwd()}).")
        print("    Tlamati lo prefiere sobre ~/.config/tlamati/config.yaml.")
        print("    La prueba se hará desde tu HOME para usar el config nuevo;")
        print("    si al trabajar en esta carpeta algo falla, revisa ese yaml.")
    print("  Le pediremos a Tlamati que responda 'OK' usando tu key (headless,")
    print("  sin interfaz — tarda ~15-60 s según el modelo).")
    continuar()
    cmd = [tl, "-p", "Responde únicamente con la palabra OK"]
    print(f"  $ {' '.join(cmd)}")
    if DRY_RUN:
        print("  (dry-run: no se ejecuta)")
        return True
    env = dict(os.environ)
    env["PATH"] = f"{LOCAL_BIN}{os.pathsep}{env.get('PATH', '')}"
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, text=True,
                           timeout=180, cwd=str(Path.home()))
    except subprocess.TimeoutExpired:
        print("  ⚠ La prueba tardó más de 3 minutos. Revisa tu conexión / modelo.")
        return False
    if r.returncode == 0:
        print("  ✓ Tlamati respondió:")
        for linea in r.stdout.strip().splitlines()[-5:]:
            print(f"    {linea}")
        return True
    print(f"  ⚠ Falló (código {r.returncode}). Salida:")
    print((r.stdout or "")[-800:])
    print((r.stderr or "")[-800:])
    print("  Diagnóstico completo sin costo:  tlamati doctor")
    return False


# ------------------------------------------------------------------- manuales

def modo_manual() -> None:
    print()
    print("  Instalación manual — copia y pega estos comandos en orden:")
    print()
    print("  1) Instalar uv (gestor de paquetes):")
    print("     curl -LsSf https://astral.sh/uv/install.sh | sh")
    print("     source ~/.bashrc")
    print()
    print("  2) Instalar Tlamati (uv descarga Python 3.12 solo si hace falta):")
    print(f'     uv tool install "{SPEC}" --python 3.12')
    print()
    print(f"  3) Guardar tu configuración (crea {CONFIG_FILE}):")
    print("     mkdir -p ~/.config/tlamati")
    print("     nano ~/.config/tlamati/config.yaml")
    print()
    print("     y pega esto (cambiando tu key):")
    print("     ────────────────────────────────────")
    print("     provider:")
    print(f"       model: {DEFAULT_MODEL}")
    print(f"       base_url: {OPENROUTER_BASE}")
    print('       api_key: "***"')
    print("     ────────────────────────────────────")
    print()
    print("  4) Probar (headless, responde una línea):")
    print("     tlamati -p \"Responde únicamente con la palabra OK\"")
    print()
    print("  5) Entrar a la interfaz interactiva:")
    print("     tlamati")
    print()
    print("  Notas:")
    print("  - Si `tlamati` no aparece, agrega al PATH:")
    print("    echo 'export PATH=\"$HOME/.local/bin:$PATH\"' >> ~/.bashrc && source ~/.bashrc")
    print("  - También sirve export OPENROUTER_API_KEY=*** en vez del yaml.")
    print()


def main() -> None:
    global DRY_RUN, AUTO_YES
    ap = argparse.ArgumentParser(description="Instalador de Tlamati")
    ap.add_argument("--manual", action="store_true", help="modo manual (solo imprime comandos)")
    ap.add_argument("--yes", action="store_true", help="sin confirmaciones entre pasos")
    ap.add_argument("--dry-run", action="store_true", help="simular sin ejecutar")
    args = ap.parse_args()
    DRY_RUN = args.dry_run
    AUTO_YES = args.yes

    banner()
    check_entorno()

    if args.manual:
        modo_manual()
        return

    print()
    print("  ¿Cómo quieres instalarlo?")
    print()
    print("    1) GUIADA  — te llevo paso a paso (recomendado)")
    print("    2) MANUAL  — te imprimo los comandos y los pegas tú")
    print()
    eleccion = preguntar("Elige 1 o 2", "1")
    if eleccion == "2":
        modo_manual()
        return

    TOTAL = 5
    uv = instalar_uv(TOTAL, 1)
    tl = instalar_tlamati(uv, TOTAL, 2)
    key, base_url, modelo = pedir_api_key(TOTAL, 3)
    escribir_config(key, base_url, modelo, TOTAL, 4)
    ok = prueba_humo(tl, TOTAL, 5)

    print()
    print("  ╔════════════════════════════════════════════╗")
    if ok:
        print("  ║   ✓ TODO LISTO                             ║")
    else:
        print("  ║   Instalado, pero la prueba falló          ║")
    print("  ╚════════════════════════════════════════════╝")
    print()
    print("  Ahora, en tu terminal:")
    print()
    print("      tlamati")
    print()
    print("  y entras a la interfaz interactiva. Si el comando no existe,")
    print("  cierra y abre la terminal una vez (o: source ~/.bashrc).")
    if not ok:
        print()
        print("  La prueba final falló: revisa la key/modelo en ~/.config/tlamati/config.yaml")
        print("  y vuelve a correr:  python3 install.py")
    print()


if __name__ == "__main__":
    main()
