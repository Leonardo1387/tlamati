#!/usr/bin/env python3
"""check_compaction_ancla — verifica en 1 comando que la compactación está
ARMADA con el ancla literal y que el config no se apagó solo.

Uso:
    python -I scripts/check_compaction_ancla.py [--cwd DIR]

Qué mide (y por qué existe):
1. `compaction.enabled` efectivo en el cwd — el bug del 14-dic fue que un
   `tlamati.yaml` de proyecto ECLIPSABA el config del home y la llave volvía
   al default False ("el fix funciona 1-2 sesiones y se desactiva solo").
2. El ancla resuelta (`anchor_file` o convención `<cwd>/.tlamati/ANCLA.md` /
   `<cwd>/handoffs/ESTADO-VIVO*.md`): debe existir y NO estar vacía.
3. `anchor_only`: el marcador de compactación debe ser el handoff LITERAL,
   nunca el resumidor barato (que inventaba números).

Salida: tabla humana + exit 0 (todo OK) | 1 (algo falta). Cero LLM, $0.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# El intérprete del sistema no trae httpx/textual: si falta, re-exec en el
# python del venv del repo (o del tool instalado). Un solo comando basta.
try:
    import httpx  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover
    import os

    for cand in (
        Path(__file__).resolve().parents[1] / ".venv" / "bin" / "python",
        Path.home() / ".local" / "share" / "uv" / "tools" / "tlamati" / "bin" / "python",
    ):
        if cand.is_file():
            os.execv(str(cand), [str(cand), "-I", str(Path(__file__).resolve()), *sys.argv[1:]])
    print("falta httpx y no hay venv de tlamati", file=sys.stderr)
    raise SystemExit(2) from None


def main() -> int:
    args = sys.argv[1:]
    if "--cwd" in args:
        i = args.index("--cwd")
        target = Path(args[i + 1]).expanduser()
        if not target.is_dir():
            print(f"no existe el dir: {target}", file=sys.stderr)
            return 2
        import os

        os.chdir(target)

    from tlamati.cli import (
        CONFIG_PATHS,
        load_config,
        resolve_anchor_file,
        resolve_anchor_only,
        resolve_compaction_enabled,
        resolve_context_window,
        resolve_handoff_dir,
        resolve_handoff_ratio,
        resolve_handoff_reset,
    )
    from tlamati.context.compaction import _anchor_source, _read_anchor

    cfg = load_config()
    enabled = resolve_compaction_enabled(cfg)
    anchor_file = resolve_anchor_file(cfg)
    anchor_only = resolve_anchor_only(cfg)
    texto = _read_anchor(anchor_file)
    hreset = resolve_handoff_reset(cfg)
    hratio = resolve_handoff_ratio(cfg)
    hdir = resolve_handoff_dir(cfg)
    window = resolve_context_window(cfg)

    print("check_compaction_ancla")
    print(f"  cwd                 : {Path.cwd()}")
    print(f"  configs             : {[str(p) for p in CONFIG_PATHS if p.is_file()]}")
    print(f"  compaction.enabled  : {enabled}")
    print(f"  handoff_reset       : {hreset} (MODO PEDIDO por el fundador 14-dic)")
    if hreset:
        print(
            f"  handoff_at_ratio    : {hratio} → aviso a {int(window * hratio)} de {window} tokens"
        )
        print(f"  handoff_dir         : {hdir}")
        print(
            "  flujo: aviso → el MISMO modelo escribe el handoff → reset a CERO → leer y continuar"
        )
    else:
        print(f"  compaction.anchor_only: {anchor_only}")
        print(f"  anchor_file (config): {anchor_file or '(vacío)'}")
        print(f"  ancla que se leerá  : {_anchor_source(anchor_file)}")
        print(f"  ancla chars         : {len(texto) if texto else 0}")

    fallos = 0
    if not enabled:
        print("  ✗ compactación DESACTIVADA: el contexto morirá en budget_exceeded")
        fallos += 1
    if hreset:
        # en modo handoff-reset el ancla NO se usa: el handoff lo escribe el
        # modelo EN VIVO al cruzar el umbral. Solo importa el dir escribible.
        try:
            Path(hdir).mkdir(parents=True, exist_ok=True)
        except OSError:
            print(f"  ✗ handoff_dir no escribible: {hdir}")
            fallos += 1
    else:
        if not texto:
            print("  ✗ ancla ausente o vacía: la compactación caería al descarte honesto")
            fallos += 1
        if not anchor_only:
            print(
                "  ! anchor_only=false: si el ancla falta, el resumidor "
                "barato puede inventar números"
            )
    print("VEREDICTO:", "OK" if fallos == 0 else f"FALTAN {fallos}")
    return 0 if fallos == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
