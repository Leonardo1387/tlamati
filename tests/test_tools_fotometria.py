"""P3 — tests de las tools builtin de fotometría (analyze_lighting + read_text).

Fixtures: sintéticos de verdad conocida generados inline con el mismo código
sembrador de p1_sinteticos.py (repo puente). Las tolerancias son las de P1
(19/19 PASS al cierre de P2). read_text: skip si tesseract no está instalado
(el test NO debe fallar en máquinas sin él).

Correr SIEMPRE con .venv/bin/python -m pytest (regla durable del repo).
"""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from tlamati.tools import fotometria
from tlamati.tools.registry import Permission

W, H = 800, 600


# ---------------------------------------------------------------- helpers


def _guardar(tmp_path: Path, nombre: str, luma_o_rgb: np.ndarray) -> Path:
    a = np.clip(luma_o_rgb, 0, 255)
    if a.ndim == 2:
        img = Image.fromarray(a.astype(np.uint8), "L").convert("RGB")
    else:
        img = Image.fromarray(a.astype(np.uint8), "RGB")
    p = tmp_path / nombre
    img.save(p)
    return p


def _tools(workdir: Path) -> dict:
    return {t.name: t for t in fotometria.make_fotometria_tools(workdir)}


# ---------------------------------------------------------------- sembradores


def cct_a_rgb(kelvin: float) -> np.ndarray:
    """Blackbody -> sRGB (aprox. Tanner Helland) escalado en espacio lineal."""
    t = kelvin / 100.0
    if t <= 66:
        r = 255.0
        g = 99.4708025861 * math.log(t) - 161.1195681661
        b = 138.5177312231 * math.log(t - 10) - 305.0447927307 if t > 19 else 0.0
    else:
        r = 329.698727446 * ((t - 60) ** -0.1332047592)
        g = 288.1221695283 * ((t - 60) ** -0.0755148492)
        b = 255.0
    rgb = np.array(
        [
            max(0.0, min(255.0, r)),
            max(0.0, min(255.0, g)),
            max(0.0, min(255.0, b)),
        ]
    )
    lin = fotometria.srgb_to_linear(rgb / 255.0)
    lin = lin * (0.5 / lin.max())
    return np.clip(fotometria.linear_to_srgb(lin), 0, 1) * 255.0


def _json_de(salida: str) -> dict:
    """La salida del tool es resumen + '---' + JSON completo."""
    assert "\n---\n" in salida
    return json.loads(salida.split("\n---\n", 1)[1])


# ---------------------------------------------------------------- registro


def test_tools_registradas_con_contrato_correcto(tmp_path: Path) -> None:
    tools = _tools(tmp_path)
    assert "analyze_lighting" in tools
    assert "read_text" in tools
    assert "diff_lighting" in tools
    al = tools["analyze_lighting"]
    rt = tools["read_text"]
    dl = tools["diff_lighting"]
    assert al.permission is Permission.AUTO
    assert al.sandboxable is True  # solo lectura
    assert rt.permission is Permission.AUTO
    assert rt.sandboxable is False  # binario de sistema + temporal en workdir
    assert dl.permission is Permission.AUTO
    assert dl.sandboxable is True  # P5: solo lectura (numpy/Pillow internos)
    assert al.input_schema["required"] == ["path"]
    assert rt.input_schema["required"] == ["path"]
    assert dl.input_schema["required"] == ["referencia", "captura"]


def test_builtin_incluye_fotometria_al_final(tmp_path: Path) -> None:
    from tlamati.tools.builtin import make_tools

    names = [t.name for t in make_tools(tmp_path, sandbox=False)]
    assert "analyze_lighting" in names
    assert "read_text" in names
    assert "diff_lighting" in names
    # "caching is sacred": las nuevas van AL FINAL, las viejas mantienen orden.
    assert names.index("read_file") < names.index("analyze_lighting")
    assert names[-3:] == ["analyze_lighting", "read_text", "diff_lighting"]


# ---------------------------------------------------------------- analyze_lighting


async def test_analyze_cct_calido_2900k(tmp_path: Path) -> None:
    rgb = cct_a_rgb(2900)
    arr = np.zeros((H, W, 3))
    arr[:, :] = rgb
    p = _guardar(tmp_path, "cct_2900.png", arr)
    out = await _tools(tmp_path)["analyze_lighting"].run({"path": str(p)})
    assert isinstance(out, str) and not out.startswith("ERROR:")
    r = _json_de(out)
    for campo in ("cct_highlights", "cct_midtones"):
        v = r["campos"][campo]["valor"]
        assert v is not None
        assert abs(v - 2900) <= 2900 * 0.10  # tolerancia P1: ±10%


async def test_analyze_ev_3_0(tmp_path: Path) -> None:
    """p10=20, p90=160 exactos -> EV = log2(8) = 3.0 (tolerancia ±0.15)."""
    n = H * W
    rng = np.random.default_rng(42)
    luma = np.empty(n)
    luma[: int(0.10 * n)] = 20.0
    luma[int(0.90 * n) :] = 160.0
    mid = np.linspace(20, 160, n - 2 * int(0.10 * n))
    luma[int(0.10 * n) : int(0.90 * n)] = mid
    rng.shuffle(luma)
    p = _guardar(tmp_path, "ev_3.png", luma.reshape(H, W))
    out = await _tools(tmp_path)["analyze_lighting"].run({"path": str(p)})
    r = _json_de(out)
    assert abs(r["campos"]["ev_key_to_fill"]["valor"] - 3.0) <= 0.15


async def test_analyze_vignette_0_4(tmp_path: Path) -> None:
    vi = 0.4
    base = 200.0
    yy, xx = np.mgrid[0:H, 0:W]
    rn2 = ((xx - W / 2) ** 2 / (W / 2) ** 2 + (yy - H / 2) ** 2 / (H / 2) ** 2) / 2
    arr = base * (1 - vi * rn2)
    p = _guardar(tmp_path, "vig_04.png", arr)
    out = await _tools(tmp_path)["analyze_lighting"].run({"path": str(p)})
    r = _json_de(out)
    val = r["campos"]["vignette"]["valor"]["vignette_intensity_sugerida"]
    assert abs(val - vi) <= 0.15  # tolerancia P1


async def test_analyze_penumbra_dura(tmp_path: Path) -> None:
    wt = 6
    x = np.arange(W, dtype=float)
    col = np.where(
        x < 200,
        20.0,
        np.where(x > 200 + wt, 200.0, 20.0 + (x - 200) / wt * 180.0),
    )
    arr = np.repeat(col[np.newaxis, :], H, axis=0)
    p = _guardar(tmp_path, "penumbra_dura.png", arr)
    out = await _tools(tmp_path)["analyze_lighting"].run({"path": str(p)})
    r = _json_de(out)
    val = r["campos"]["penumbra"]["valor"]
    assert abs(val["transition_px"] - 0.5 * wt) <= 3
    assert val["banda"] == "duro (despejado)"


async def test_analyze_resumen_humano_va_primero(tmp_path: Path) -> None:
    rgb = cct_a_rgb(6500)
    arr = np.zeros((H, W, 3))
    arr[:, :] = rgb
    p = _guardar(tmp_path, "resumen.png", arr)
    out = await _tools(tmp_path)["analyze_lighting"].run({"path": str(p)})
    assert isinstance(out, str)
    primera_linea = out.splitlines()[0]
    assert primera_linea.startswith("FOTOMETRÍA —")
    # si el registry truncara a 50K, el resumen (primeras ~10 líneas) sobrevive
    assert out.index("FOTOMETRÍA") < out.index("{")


async def test_analyze_ruta_inexistente_error_honesto(tmp_path: Path) -> None:
    out = await _tools(tmp_path)["analyze_lighting"].run({"path": str(tmp_path / "nada.png")})
    assert isinstance(out, str)
    assert out.startswith("ERROR:")


async def test_analyze_archivo_no_imagen_error_honesto(tmp_path: Path) -> None:
    p = tmp_path / "nota.png"  # extensión mintiendo; magic bytes deciden
    p.write_text("esto no es un png")
    out = await _tools(tmp_path)["analyze_lighting"].run({"path": str(p)})
    assert isinstance(out, str)
    assert out.startswith("ERROR:")
    assert "magic bytes" in out


async def test_analyze_acepta_ruta_relativa_contra_workdir(tmp_path: Path) -> None:
    rgb = cct_a_rgb(4000)
    arr = np.zeros((H, W, 3))
    arr[:, :] = rgb
    _guardar(tmp_path, "rel.png", arr)
    out = await _tools(tmp_path)["analyze_lighting"].run({"path": "rel.png"})
    assert isinstance(out, str) and not out.startswith("ERROR:")


# ---------------------------------------------------------------- read_text


async def test_read_text_ruta_inexistente_error_honesto(tmp_path: Path) -> None:
    out = await _tools(tmp_path)["read_text"].run({"path": str(tmp_path / "nada.png")})
    assert isinstance(out, str)
    assert out.startswith("ERROR:")


async def test_read_text_archivo_no_imagen_error_honesto(tmp_path: Path) -> None:
    p = tmp_path / "texto.png"
    p.write_text("no soy imagen")
    out = await _tools(tmp_path)["read_text"].run({"path": str(p)})
    assert isinstance(out, str)
    assert out.startswith("ERROR:")


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract no instalado")
async def test_read_text_lee_texto_y_bboxes(tmp_path: Path) -> None:
    img = Image.new("RGB", (600, 160), "white")
    d = ImageDraw.Draw(img)
    d.text((30, 60), "PLANO ARQUITECTURA 42", fill="black")
    p = tmp_path / "texto.png"
    img.save(p)
    out = await _tools(tmp_path)["read_text"].run({"path": str(p)})
    assert isinstance(out, str)
    assert not out.startswith("ERROR:")
    assert "PLANO" in out.upper()
    # bboxes: sección JSON con left/top/width/height/conf por palabra
    assert "BBOXES:" in out
    bboxes = json.loads(out.split("BBOXES:\n", 1)[1])
    assert isinstance(bboxes, list) and len(bboxes) >= 1
    for bb in bboxes:
        assert {"text", "left", "top", "width", "height", "conf"} <= bb.keys()


@pytest.mark.skipif(shutil.which("tesseract") is not None, reason="tesseract SÍ instalado")
async def test_read_text_sin_tesseract_error_con_instruccion(tmp_path: Path) -> None:
    img = Image.new("RGB", (100, 100), "white")
    p = tmp_path / "blanco.png"
    img.save(p)
    out = await _tools(tmp_path)["read_text"].run({"path": str(p)})
    assert isinstance(out, str)
    assert out.startswith("ERROR: tesseract no instalado")
    assert "sudo apt install tesseract-ocr" in out


# ---------------------------------------------------------------- diff_lighting
# Pares REALES de p2_capturas (repo puente, rutas absolutas — regla 7 de P3:
# nunca /tmp). Si el repo puente no existe en esta máquina, skip honesto.

_P2CAP = Path.home() / "code/puente-apps-creativas/evidencia/fotometria/p2_capturas"
_p2_disponible = (_P2CAP / "vig0_2.png").is_file()
p2_required = pytest.mark.skipif(
    not _p2_disponible, reason="capturas P2 del repo puente no disponibles"
)


def _diff_json(salida: str) -> dict:
    assert "\n---\n" in salida
    return json.loads(salida.split("\n---\n", 1)[1])


def _fila_de(d: dict, campo: str) -> dict:
    return next(f for f in d["campos"] if f["campo"] == campo)


def test_diff_docs_identico_pass_total() -> None:
    """Anti-vacuidad cara A: lo medible e idéntico → PASS global."""
    doc = {
        "source": "x.png",
        "campos": {
            "ev_key_to_fill": {"valor": 2.0},
            "cct_highlights": {"valor": 6000},
            "cct_midtones": {"valor": 4000},
            "tint_shadows": {"valor": {"r_b": 1.0}},
            "tint_highlights": {"valor": {"r_b": 1.0}},
            "vignette": {"valor": {"ratio_esquinas_centro": 0.8}},
            "black_point": {"valor": 10.0},
            "white_point": {"valor": 240.0},
            "bloom": {"valor": {"spill": None}},
            "penumbra": {"valor": {"banda": "medio"}},
            "roughness": {"valor": {"banda": "mate"}},
            "haze": {"valor": {"dark_channel_p90": 0.3}},
            "sun_direction": {"valor": {"side": "izquierda"}},
        },
    }
    d = fotometria.diff_lighting_docs(doc, doc)
    assert d["veredicto_global"] == "PASS"
    assert d["fallos"] == []
    # los no medibles (bloom sin spill, cct_highlights T167) son SKIPPED con motivo
    skipped = {s["campo"] for s in d["skipped"]}
    assert {"bloom", "cct_highlights"} <= skipped
    assert all(s["motivo"] for s in d["skipped"])


def test_diff_docs_vacio_sin_datos_no_pass() -> None:
    """Anti-vacuidad cara B: sin NADA medible el veredicto es SIN_DATOS, no PASS."""
    vacio = {"source": "n.png", "campos": {}}
    d = fotometria.diff_lighting_docs(vacio, vacio)
    assert d["veredicto_global"] == "SIN_DATOS"


def test_diff_docs_direccion_cct_obligatoria() -> None:
    def doc(k: float) -> dict:
        return {"source": "s", "campos": {"cct_midtones": {"valor": k}}}

    d = fotometria.diff_lighting_docs(doc(4000), doc(3000))  # -25%: FAIL
    f = _fila_de(d, "cct_midtones")
    assert f["estado"] == "FAIL" and "más cálida" in f["nota"]
    d2 = fotometria.diff_lighting_docs(doc(4000), doc(4400))  # +10%: PASS
    assert _fila_de(d2, "cct_midtones")["estado"] == "PASS"


@p2_required
async def test_diff_p2_vignette_delta_recuperado(tmp_path: Path) -> None:
    """P2 sembró vignetteIntensity 0→0.3 y el delta de ratio recuperado fue
    ~0.195: el diff debe verlo como FAIL contra tolerancia ±0.12... NO: 0.195
    ES el delta ref-vs-captura y EXCEDE ±0.12 → FAIL es lo correcto (el cambio
    sembrado se detecta). Cara B: vig0 vs vig0 (mismo caso, tomas 1 y 2) → PASS."""
    tools = _tools(tmp_path)
    out = await tools["diff_lighting"].run(
        {
            "referencia": str(_P2CAP / "vig0_2.png"),
            "captura": str(_P2CAP / "vig3_2.png"),
        }
    )
    d = _diff_json(out)
    f = _fila_de(d, "vignette")
    assert f["estado"] == "FAIL"
    assert abs(f["delta"]) >= 0.12  # el sembrado 0.3 se recupera ~0.195 (P2)
    # mismo caso, dos tomas → estable dentro de tolerancia
    out2 = await tools["diff_lighting"].run(
        {
            "referencia": str(_P2CAP / "vig0_1.png"),
            "captura": str(_P2CAP / "vig0_2.png"),
        }
    )
    assert _fila_de(_diff_json(out2), "vignette")["estado"] == "PASS"


@p2_required
async def test_diff_p2_cct_direccion(tmp_path: Path) -> None:
    """cct3000 vs cct6500: el sol sembrado frío→cálido DEBE mover cct_midtones
    en la misma dirección (P2: sigue dirección, absoluto ~37% bajo)."""
    tools = _tools(tmp_path)
    out = await tools["diff_lighting"].run(
        {
            "referencia": str(_P2CAP / "cct3000_2.png"),
            "captura": str(_P2CAP / "cct6500_2.png"),
        }
    )
    d = _diff_json(out)
    f = _fila_de(d, "cct_midtones")
    # P2 midió 1884K (temp 3000) → 2656K (temp 6500): delta positivo (CCT más
    # alto = escena más fría, coherente con subir el Temperature del sol).
    assert f["delta"] > 0
    assert abs(f["delta"] / f["referencia"]) > 0.20  # cambio grande: FAIL


@p2_required
async def test_diff_p2_bloom_skipped_honesto(tmp_path: Path) -> None:
    """bloom0 vs bloom35: con AE clamp ninguna captura quema píxeles (T168) →
    el diff DEBE decir SKIPPED con motivo, nunca PASS/FAIL inventado."""
    tools = _tools(tmp_path)
    out = await tools["diff_lighting"].run(
        {
            "referencia": str(_P2CAP / "bloom0_2.png"),
            "captura": str(_P2CAP / "bloom35_2.png"),
        }
    )
    d = _diff_json(out)
    f = _fila_de(d, "bloom")
    assert f["estado"] == "SKIPPED"
    assert "T168" in f["nota"]


@p2_required
async def test_diff_p2_ev_estable_misma_escena(tmp_path: Path) -> None:
    """ev_ext tomas 1 vs 2: P2 midió estabilidad ±0.4 entre corridas → PASS
    con tolerancia ±0.5."""
    tools = _tools(tmp_path)
    out = await tools["diff_lighting"].run(
        {
            "referencia": str(_P2CAP / "ev_ext_1.png"),
            "captura": str(_P2CAP / "ev_ext_2.png"),
        }
    )
    d = _diff_json(out)
    f = _fila_de(d, "ev_key_to_fill")
    assert f["estado"] == "PASS"
    assert abs(f["delta"]) <= 0.5


@p2_required
async def test_diff_p2_haze_direccional(tmp_path: Path) -> None:
    """fog0 vs fog8 (density 0→0.08): dark_channel_p90 0.302→0.804 (P2) →
    delta +0.502, FAIL direccional con nota 'MÁS haze'."""
    tools = _tools(tmp_path)
    out = await tools["diff_lighting"].run(
        {
            "referencia": str(_P2CAP / "fog0_2.png"),
            "captura": str(_P2CAP / "fog8_2.png"),
        }
    )
    f = _fila_de(_diff_json(out), "haze")
    assert f["estado"] == "FAIL"
    assert f["delta"] > 0.15
    assert "MÁS haze" in f["nota"]


async def test_diff_acepta_json_de_analyze(tmp_path: Path) -> None:
    """La tool acepta paths .json (salida de analyze_lighting) además de PNG."""
    rgb = cct_a_rgb(3000)
    arr = np.zeros((H, W, 3))
    arr[:, :] = rgb
    p = _guardar(tmp_path, "ref.png", arr)
    out_a = await _tools(tmp_path)["analyze_lighting"].run({"path": str(p)})
    (tmp_path / "ref.json").write_text(out_a.split("\n---\n", 1)[1])
    out = await _tools(tmp_path)["diff_lighting"].run(
        {
            "referencia": str(tmp_path / "ref.json"),
            "captura": str(p),
        }
    )
    d = _diff_json(out)
    # idénticos: todo lo medible PASS, veredicto global PASS
    assert d["veredicto_global"] == "PASS"


async def test_diff_json_sin_campos_error_honesto(tmp_path: Path) -> None:
    (tmp_path / "malo.json").write_text('{"hola": 1}')
    out = await _tools(tmp_path)["diff_lighting"].run(
        {
            "referencia": str(tmp_path / "malo.json"),
            "captura": str(tmp_path / "malo.json"),
        }
    )
    assert out.startswith("ERROR:")
    assert "campos" in out


async def test_diff_ruta_inexistente_error_honesto(tmp_path: Path) -> None:
    out = await _tools(tmp_path)["diff_lighting"].run(
        {
            "referencia": str(tmp_path / "nada.json"),
            "captura": str(tmp_path / "nada.png"),
        }
    )
    assert out.startswith("ERROR:")


def test_resumen_diff_legible() -> None:
    doc = {
        "source": "x.png",
        "campos": {
            "ev_key_to_fill": {"valor": 2.0},
            "haze": {"valor": {"dark_channel_p90": 0.3}},
        },
    }
    d = fotometria.diff_lighting_docs(doc, doc)
    txt = fotometria.resumen_diff(d)
    assert txt.startswith("DIFF LIGHTING — veredicto: PASS")
    assert "ev_key_to_fill" in txt
    assert "SKIPPED" in txt  # los skipped SIEMPRE se listan
