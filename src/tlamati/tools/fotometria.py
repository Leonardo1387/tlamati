"""P3 — tools builtin de fotometría: analyze_lighting + read_text.

Núcleo portado de ~/code/puente-apps-creativas/evidencia/fotometria/
p1_analizador.py (P1 CERRADO 19/19 sintéticos, P2 tolerancias medidas en
P2_RESULTADOS.md). Se COPIA el código, no se importa del repo puente:
tlamati no debe depender de ~/code/puente-apps-creativas.

Reglas de honestidad heredadas (no negociables):
- Ningún valor inventado: confianza C o null+motivo cuando no es medible.
- Errores se DEVUELVEN como "ERROR: ..." (contrato del registry), nunca crash.
- read_text sin tesseract instalado → ERROR con el comando de instalación,
  NUNCA texto inventado.

sandbox: read_text declara sandboxable=False — ejecuta el binario de sistema
/usr/bin/tesseract vía subprocess y escribe un PNG temporal; si B3 (bwrap) lo
enjaulara, el binario y sus datos de idioma quedarían fuera de la jaula.
analyze_lighting es solo lectura → sandboxable=True.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import ArrayLike, NDArray
from PIL import Image, ImageFilter, ImageOps

SCHEMA_VERSION = "0.1.0"
MAX_SIDE = 1280  # resolución de trabajo; se declara en el JSON

# ================================================================ núcleo P1


def load_luma_rgb(path: Path) -> tuple[NDArray[np.uint8], NDArray[np.float64], tuple[int, int]]:
    """Carga imagen -> (rgb uint8 HxWx3, luma Rec709 float 0-255, dims orig)."""
    im = Image.open(path).convert("RGB")
    orig = im.size
    if max(orig) > MAX_SIDE:
        scale = MAX_SIDE / max(orig)
        im = im.resize(
            (max(1, int(orig[0] * scale)), max(1, int(orig[1] * scale))),
            Image.Resampling.LANCZOS,
        )
    arr = np.asarray(im, dtype=np.uint8)
    r = arr[:, :, 0].astype(np.float64)
    g = arr[:, :, 1].astype(np.float64)
    b = arr[:, :, 2].astype(np.float64)
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return arr, np.asarray(luma, dtype=np.float64), orig


def srgb_to_linear(c: ArrayLike) -> NDArray[np.float64]:
    ca = np.asarray(c, dtype=np.float64)
    out = np.where(ca <= 0.04045, ca / 12.92, ((ca + 0.055) / 1.055) ** 2.4)
    return np.asarray(out, dtype=np.float64)


def linear_to_srgb(c: ArrayLike) -> NDArray[np.float64]:
    ca = np.asarray(c, dtype=np.float64)
    out = np.where(ca <= 0.0031308, ca * 12.92, 1.055 * np.clip(ca, 0, None) ** (1 / 2.4) - 0.055)
    return np.asarray(out, dtype=np.float64)


_M_RGB2XYZ = np.array(
    [
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ]
)


def mccamy_cct(mean_rgb_0_255: ArrayLike) -> float | None:
    """CCT vía McCamy sobre locus planckiano, desde RGB sRGB medio.

    Lineariza, va a XYZ (matriz sRGB D65), toma cromaticidad x,y y aplica
    McCamy. None si cae fuera de rango válido (~1500-15000K) o degenera.
    """
    lin = srgb_to_linear(np.asarray(mean_rgb_0_255, dtype=np.float64) / 255.0)
    xyz = np.asarray(_M_RGB2XYZ @ lin, dtype=np.float64)
    s = float(xyz.sum())
    if s <= 1e-9:
        return None
    x, y = xyz[0] / s, xyz[1] / s
    denom = 0.1858 - y
    if abs(denom) < 1e-6:
        return None
    n = (x - 0.3320) / denom
    cct = 449 * n**3 + 3525 * n**2 + 6823.3 * n + 5520.33
    if cct < 1500 or cct > 15000:
        return None
    return float(cct)


def campo(valor: Any, unidad: str, confianza: str, metodo: str) -> dict[str, Any]:
    return {"valor": valor, "unidad": unidad, "confianza": confianza, "metodo": metodo}


def pct(a: NDArray[Any], q: float) -> float:
    return float(np.percentile(a, q))


# ---------------------------------------------------------------- TIER A


def ev_key_to_fill(luma: NDArray[np.float64]) -> dict[str, Any]:
    p90, p10 = pct(luma, 90), pct(luma, 10)
    p90 = max(p90, 1.0)
    p10 = max(p10, 1.0)
    ev = math.log2(p90 / p10)
    return campo(
        round(ev, 2),
        "EV (log2)",
        "A",
        f"log2(p90_luma/p10_luma) con luma Rec709; p90={p90:.1f}, p10={p10:.1f} (0-255)",
    )


def _cct_ventana(
    arr: NDArray[np.uint8],
    luma: NDArray[np.float64],
    lo: float,
    hi: float,
    excluir_quemados: bool = True,
) -> tuple[float | None, str]:
    """Media RGB lineal de píxeles en percentil de luma [lo,hi] -> CCT McCamy."""
    plo, phi = pct(luma, lo), pct(luma, hi)
    mask = (luma >= plo) & (luma <= phi)
    metodo = f"ventana luma p{lo}-p{hi} (niveles {plo:.0f}-{phi:.0f}/255)"
    if excluir_quemados:
        maxc = arr.max(axis=2)
        mask2 = mask & (maxc <= 250) & (luma >= 10)
        if int(mask2.sum()) >= 100:
            mask = mask2
            metodo += ", excluidos quemados max_channel>250 y luma<10"
        else:
            metodo += "; exclusión de quemados omitida (dejaba <100 px)"
    if int(mask.sum()) < 25:
        return None, metodo + " — MUESTRA INSUFICIENTE"
    mean_rgb = np.asarray(arr[mask].mean(axis=0), dtype=np.float64)
    cct = mccamy_cct(mean_rgb)
    return cct, metodo + f"; RGB medio ventana={[round(float(v), 1) for v in mean_rgb]}"


def cct_dual(
    arr: NDArray[np.uint8], luma: NDArray[np.float64]
) -> tuple[dict[str, Any], dict[str, Any]]:
    hi, m_hi = _cct_ventana(arr, luma, 85, 98, excluir_quemados=True)
    mid, m_mid = _cct_ventana(arr, luma, 25, 70, excluir_quemados=False)
    if hi is None:
        hi_c = campo(None, "K", "A", " highlights: " + m_hi)
        hi_c["motivo_null"] = (
            m_hi.split("—")[-1].strip()
            if "—" in m_hi
            else "muestra insuficiente o fuera de rango McCamy"
        )
    else:
        hi_c = campo(
            round(hi),
            "K",
            "A",
            "McCammy sobre locus planckiano, RGB linealizado, " + m_hi,
        )
    if mid is None:
        mid_c = campo(None, "K", "A", "midtones: " + m_mid)
        mid_c["motivo_null"] = "muestra insuficiente o fuera de rango McCamy"
    else:
        mid_c = campo(
            round(mid),
            "K",
            "A",
            "McCammy sobre locus planckiano, RGB linealizado, " + m_mid,
        )
    return hi_c, mid_c


def tintes(arr: NDArray[np.uint8], luma: NDArray[np.float64]) -> dict[str, dict[str, Any]]:
    """Tinte de sombras (p10-p30) y altas (p70-p90): RGB medio normalizado.

    Salida útil para ColorGain/ColorSaturation del PPV: cociente R/B y desvío
    de gris.
    """
    out: dict[str, dict[str, Any]] = {}
    for nombre, (lo, hi) in {"shadows": (10, 30), "highlights": (70, 90)}.items():
        plo, phi = pct(luma, lo), pct(luma, hi)
        mask = (luma >= plo) & (luma <= phi)
        if int(mask.sum()) < 25:
            out[nombre] = campo(None, "-", "A", f"p{lo}-p{hi}: muestra insuficiente")
            continue
        mean = np.asarray(arr[mask].mean(axis=0), dtype=np.float64)
        lum_media = 0.2126 * mean[0] + 0.7152 * mean[1] + 0.0722 * mean[2]
        norm = [round(float(v / lum_media), 3) for v in mean] if lum_media > 0 else None
        rb = round(float(mean[0] / mean[2]), 3) if mean[2] > 0 else 9.9
        out[nombre] = campo(
            {
                "rgb_medio": [round(float(v), 1) for v in mean],
                "rgb_normalizado_a_luma": norm,
                "r_b": rb,
            },
            "RGB 0-255 + cocientes",
            "A",
            f"media RGB de píxeles en luma p{lo}-p{hi}; normalizado = RGB/luma_media "
            "(1.0=neutro); R/B como s23",
        )
    return out


def vignette(luma: NDArray[np.float64]) -> dict[str, Any]:
    h, w = luma.shape
    cy, cx = int(h * 0.375), int(w * 0.375)
    ch, cw = int(h * 0.25), int(w * 0.25)
    centro = float(luma[cy : cy + ch, cx : cx + cw].mean())
    e, f = int(h * 0.15), int(w * 0.15)
    esquinas = np.concatenate(
        [
            luma[:e, :f].ravel(),
            luma[:e, w - f :].ravel(),
            luma[h - e :, :f].ravel(),
            luma[h - e :, w - f :].ravel(),
        ]
    )
    cm = float(esquinas.mean())
    if centro <= 0:
        return campo(None, "-", "A", "luma centro = 0, no evaluable")
    ratio = cm / centro
    val = max(0.0, min(0.6, 1.0 - ratio))
    if ratio >= 1.0:
        # MEDIDO P2: con cielo brillante las esquinas de la ESCENA ya son más
        # claras que el centro; el vignette óptico no se puede separar del
        # contenido con una sola imagen. El DIFF entre dos capturas de la misma
        # escena SÍ lo recupera. Confianza B y ratio crudo expuesto.
        return campo(
            {"vignette_intensity_sugerida": val, "ratio_esquinas_centro": round(ratio, 4)},
            "adimensional",
            "B",
            f"1 - luma_media_4_esquinas({cm:.1f}) / luma_centro_25%({centro:.1f}), "
            "clamp 0-0.6. ADVERTENCIA: esquinas más claras que el centro (ratio>=1) "
            "=> contenido de escena domina sobre el vignette óptico; usar solo en "
            "DIFF referencia-vs-captura de la misma escena, nunca como valor absoluto",
        )
    return campo(
        {"vignette_intensity_sugerida": val, "ratio_esquinas_centro": round(ratio, 4)},
        "adimensional",
        "A",
        f"1 - luma_media_4_esquinas({cm:.1f}) / luma_centro_25%({centro:.1f}), clamp 0-0.6",
    )


def puntos_negro_blanco(
    luma: NDArray[np.float64],
) -> tuple[dict[str, Any], dict[str, Any]]:
    bp = pct(luma, 0.5)
    wp = pct(luma, 99.5)
    if bp < 8:
        toe = "FilmToe bajo (~0.3-0.5): negro puro, contraste duro"
    elif bp < 18:
        toe = "FilmToe medio (~0.15-0.3)"
    else:
        toe = "FilmToe alto / negro levantado (look editorial, ~0.05-0.15)"
    slope = "FilmSlope normal" if wp > 240 else f"FilmSlope suave (blanco max {wp:.0f}, techo bajo)"
    negro = campo(
        round(bp, 1),
        "luma 0-255 (p0.5)",
        "A",
        "percentil 0.5 del histograma de luma Rec709; " + toe,
    )
    blanco = campo(
        round(wp, 1),
        "luma 0-255 (p99.5)",
        "A",
        "percentil 99.5 del histograma de luma Rec709; " + slope,
    )
    negro["sugerencia_film_toe"] = toe
    blanco["sugerencia_film_slope"] = slope
    return negro, blanco


def bloom(arr: NDArray[np.uint8], luma: NDArray[np.float64]) -> dict[str, Any]:
    """Desborde radial alrededor de blobs saturados (luma>=250).

    spill = (luma_media_anillo_halo - mediana_base) / 255. Sin scipy/cv2: la
    dilatación se hace con PIL MaxFilter sobre la máscara binaria.
    """
    mask = luma >= 250
    n_hi = int(mask.sum())
    if n_hi < 25:
        return campo(
            {
                "highlights_quemados_px": n_hi,
                "spill": None,
                "bloom_intensity_sugerida": None,
                "bloom_threshold_sugerido": None,
            },
            "adimensional",
            "A",
            f"sin blobs de highlights quemados (luma>=250, área>=25px; hallados {n_hi} px "
            "dispersos = ruido): no hay fuente de bloom que medir en esta imagen. "
            "MEDIDO P2: capturas UE con AE clamp tienen white point ~233 y NUNCA queman; "
            "el bloom solo es validable con highlights quemados reales o por DIFF entre "
            "dos capturas de la misma escena (bloom 0 vs bloom X)",
        )
    m_img = Image.fromarray((mask * 255).astype(np.uint8), "L")
    halo = np.asarray(m_img.filter(ImageFilter.MaxFilter(15)), dtype=bool) & ~mask
    base_mask = ~np.asarray(m_img.filter(ImageFilter.MaxFilter(31)), dtype=bool)
    if int(halo.sum()) < 25 or int(base_mask.sum()) < 25:
        return campo(
            {
                "highlights_quemados_px": n_hi,
                "spill": None,
                "bloom_intensity_sugerida": None,
                "bloom_threshold_sugerido": None,
            },
            "adimensional",
            "A",
            "máscara de highlights cubre casi toda la imagen; halo no medible",
        )
    halo_mean = float(luma[halo].mean())
    base = float(np.median(luma[base_mask]))
    spill = max(0.0, (halo_mean - base) / 255.0)
    intensidad = round(min(1.0, spill * 2.5), 3)
    thr = round(pct(luma, 95) / 255.0, 3)
    return campo(
        {
            "highlights_quemados_px": n_hi,
            "spill": round(spill, 4),
            "luma_media_halo": round(halo_mean, 1),
            "luma_base_mediana": round(base, 1),
            "bloom_intensity_sugerida": intensidad,
            "bloom_threshold_sugerido": thr,
        },
        "adimensional (spill 0-1)",
        "A",
        "halo = anillo dilatado 15px alrededor de blobs luma>=250 (PIL MaxFilter); "
        "spill=(media_halo-mediana_base)/255; intensidad=min(1, spill*2.5) — mapeo lineal "
        "declarado; threshold=p95_luma/255",
    )


# ---------------------------------------------------------------- TIER B


def penumbra(luma: NDArray[np.float64]) -> dict[str, Any]:
    """Ancho de transición luz/sombra: perfil medio de luma, ancho entre 25-75%.

    Heurístico: la escala px->grados depende de resolución y distancia al borde,
    por eso la salida es BANDA (SourceAngle), no número fino. Confianza B.
    """
    perf_x = np.asarray(luma.mean(axis=0), dtype=np.float64)
    perf_y = np.asarray(luma.mean(axis=1), dtype=np.float64)
    perf, eje = (
        (perf_x, "x")
        if (perf_x.max() - perf_x.min()) >= (perf_y.max() - perf_y.min())
        else (perf_y, "y")
    )
    lo, hi = float(perf.min()), float(perf.max())
    rng = hi - lo
    if rng < 30:
        return campo(
            {
                "transition_px": None,
                "banda": "sin_borde_luz_sombra_claro",
                "source_angle_sugerido": None,
            },
            "px (a resolución de trabajo)",
            "B",
            f"rango de luma en perfil medio insuficiente ({rng:.0f}/255); "
            "no hay transición medible",
        )
    t25, t75 = lo + 0.25 * rng, lo + 0.75 * rng
    asc = perf[-1] >= perf[0]
    idx = np.arange(len(perf))
    if asc:
        i25 = idx[perf >= t25][0] if bool((perf >= t25).any()) else 0
        i75 = idx[perf >= t75][0] if bool((perf >= t75).any()) else len(perf) - 1
    else:
        i25 = idx[perf <= t25][0] if bool((perf <= t25).any()) else 0
        i75 = idx[perf <= t75][0] if bool((perf <= t75).any()) else len(perf) - 1
    width = abs(int(i75) - int(i25))
    if width <= 4:
        banda, sa = "duro (despejado)", "SourceAngle ~0.3-2 deg"
    elif width <= 12:
        banda, sa = "medio", "SourceAngle ~2-8 deg"
    else:
        banda, sa = "difuso (nublado)", "SourceAngle ~8-20 deg + más peso a SkyLight"
    return campo(
        {"transition_px": width, "eje_medido": eje, "banda": banda, "source_angle_sugerido": sa},
        "px 25%-75% del perfil medio de luma",
        "B",
        "ancho de transición 25-75% sobre el perfil medio de luma del eje dominante; "
        "mapeo px->grados HEURÍSTICO (depende de resolución/distancia) -> salida en bandas. "
        f"Resolución de trabajo max_side={MAX_SIDE}",
    )


def roughness(luma: NDArray[np.float64]) -> dict[str, Any]:
    p99, p90 = pct(luma, 99), max(pct(luma, 90), 1.0)
    spec = p99 / p90
    lap = 4 * luma[1:-1, 1:-1] - luma[:-2, 1:-1] - luma[2:, 1:-1] - luma[1:-1, :-2] - luma[1:-1, 2:]
    hf = float(lap.std() / 255.0)
    if spec >= 1.2 and hf >= 0.08:
        banda = "pulido (roughness ~0.15) + Lumen Reflections alto"
    elif spec < 1.08:
        banda = "mate (roughness ~0.55)"
    else:
        banda = "medio (roughness ~0.35)"
    return campo(
        {"spec_ratio_p99_p90": round(spec, 3), "hf_energy": round(hf, 4), "banda": banda},
        "cociente + energía HF normalizada",
        "B",
        "spec_ratio=p99/p90 de luma (roll-off especular); hf_energy=std(Laplaciano)/255; "
        "umbrales de banda declarados (1.2/0.08/1.08), calibración real en P2",
    )


def haze(arr: NDArray[np.uint8]) -> dict[str, Any]:
    """Dark channel prior: min por canal, filtro mínimo 15x15, percentil 90."""
    dark = arr.min(axis=2).astype(np.uint8)
    dc = np.asarray(Image.fromarray(dark, "L").filter(ImageFilter.MinFilter(15)), dtype=np.float64)
    idx = pct(dc, 90) / 255.0
    if idx < 0.12:
        banda = "despejado"
        fog = "HeightFog.Density ~0.0-0.02, VolumetricScatteringIntensity bajo"
    elif idx < 0.30:
        banda, fog = "bruma ligera", "HeightFog.Density ~0.02-0.05"
    else:
        banda, fog = "haze denso", "HeightFog.Density ~0.05+ + VolumetricScatteringIntensity medio"
    return campo(
        {"dark_channel_p90": round(idx, 4), "banda": banda, "fog_sugerido": fog},
        "índice 0-1 (dark channel prior)",
        "B",
        "min(R,G,B) por píxel -> MinFilter 15x15 -> p90/255. CONFIANZA BAJA real: sin "
        "profundidad no hay caída contra distancia; el fog aplicado debe validarse A/B "
        "en editor",
    )


# ---------------------------------------------------------------- TIER C


def sun_direction(luma: NDArray[np.float64]) -> dict[str, Any]:
    """Dirección de luz EN PANTALLA (no azimut geográfico). Salida honesta C."""
    h, w = luma.shape
    yy, xx = np.mgrid[0:h, 0:w]
    total = float(luma.sum())
    if total <= 0:
        return campo(None, "-", "C", "imagen negra, no evaluable")
    dx = float((xx * luma).sum() / total / w - 0.5) * 2  # -1 izquierda .. +1 derecha
    dy = float((yy * luma).sum() / total / h - 0.5) * 2  # -1 arriba .. +1 abajo
    if dx > 0.03:
        side = "derecha"
    elif dx < -0.03:
        side = "izquierda"
    else:
        side = "frontal_o_cenital_indeterminado"
    if dy < -0.05:
        elev: str | None = "alta (más luma arriba: cielo/sol cenital en pantalla)"
    elif dy > 0.05:
        elev = "baja (más luma abajo)"
    else:
        elev = None
    c = campo(
        {
            "side": side,
            "dx_normalizado": round(dx, 4),
            "dy_normalizado": round(dy, 4),
            "elevation_class": elev,
            "azimut_geografico": None,
        },
        "dirección en pantalla (adimensional)",
        "C",
        "centroide ponderado por luma vs centro geométrico. NO DETERMINISTA para azimut "
        "geográfico desde una sola foto: requiere orientación de cámara. Usar Sun Position "
        "Calculator, o CaptureViewport sobre captura de Unreal para reconstruir el vector "
        "relativo a la escena. elevation_class es indicio, no medida",
    )
    c["motivo_null_azimut"] = (
        "azimut absoluto no recuperable de una sola imagen sin orientación de cámara"
    )
    return c


# ---------------------------------------------------------------- ensamblado


def analizar(path: Path) -> dict[str, Any]:
    arr, luma, orig = load_luma_rgb(path)
    hi, mid = cct_dual(arr, luma)
    tintes_ = tintes(arr, luma)
    negro, blanco = puntos_negro_blanco(luma)
    return {
        "schema_version": SCHEMA_VERSION,
        "source": str(path),
        "source_dims": list(orig),
        "processed_dims": [int(arr.shape[1]), int(arr.shape[0])],
        "advertencia_global": (
            "sRGB 8-bit ya tonemapeado, NO radiometría. La aplicación en Unreal SIEMPRE "
            "pasa por el loop A/B de GUIA-MAESTRA-2 (capturas sin cook, aprobación del "
            "fundador)."
        ),
        "campos": {
            "ev_key_to_fill": ev_key_to_fill(luma),
            "cct_highlights": hi,
            "cct_midtones": mid,
            "tint_shadows": tintes_["shadows"],
            "tint_highlights": tintes_["highlights"],
            "vignette": vignette(luma),
            "black_point": negro,
            "white_point": blanco,
            "bloom": bloom(arr, luma),
            "penumbra": penumbra(luma),
            "roughness": roughness(luma),
            "haze": haze(arr),
            "sun_direction": sun_direction(luma),
        },
    }


def _txt(valor: Any) -> str:
    return "null" if valor is None else str(valor)


def resumen_humano(r: dict[str, Any]) -> str:
    """~10 líneas legibles. Va PRIMERO en la salida: si el registry trunca el
    JSON completo (MAX_OUTPUT_CHARS=50K), el resumen sobrevive."""
    c = r["campos"]

    def v(nombre: str) -> Any:
        return c[nombre]["valor"]

    def conf(nombre: str) -> str:
        return str(c[nombre]["confianza"])

    def cct_txt(nombre: str) -> str:
        val = v(nombre)
        return "null" if val is None else f"{val}K ({conf(nombre)})"

    vig = v("vignette")
    vig_txt = "null" if vig is None else _txt(vig.get("vignette_intensity_sugerida"))
    bl = v("bloom")
    bl_txt = (
        "null (sin quemados)"
        if bl is None or bl.get("spill") is None
        else _txt(bl.get("bloom_intensity_sugerida"))
    )
    pen = v("penumbra")
    pen_txt = (
        "sin borde medible"
        if pen is None or pen.get("banda") == "sin_borde_luz_sombra_claro"
        else _txt(pen.get("banda"))
    )
    ro = v("roughness")
    ro_txt = "null" if ro is None else _txt(ro.get("banda"))
    hz = v("haze")
    hz_txt = "null" if hz is None else _txt(hz.get("banda"))
    sd = v("sun_direction")
    sd_txt = "null" if sd is None else f"{sd.get('side')}, elev={sd.get('elevation_class')}"
    ts, th = v("tint_shadows"), v("tint_highlights")
    ts_txt = "null" if ts is None else _txt(ts.get("r_b"))
    th_txt = "null" if th is None else _txt(th.get("r_b"))
    dims = f"{r['source_dims'][0]}x{r['source_dims'][1]}"
    pdims = f"{r['processed_dims'][0]}x{r['processed_dims'][1]}"
    nombre = Path(str(r["source"])).name
    return "\n".join(
        [
            f"FOTOMETRÍA — {nombre} ({dims} -> trabajo {pdims})",
            f"EV key->fill: {_txt(v('ev_key_to_fill'))} ({conf('ev_key_to_fill')})",
            f"CCT highlights: {cct_txt('cct_highlights')}"
            f" | CCT midtones: {cct_txt('cct_midtones')}",
            f"Black point: {_txt(v('black_point'))} | White point: {_txt(v('white_point'))}",
            f"Tinte R/B sombras: {ts_txt} | altas: {th_txt}",
            f"Vignette sugerido: {vig_txt} | Bloom intensidad: {bl_txt}",
            f"Penumbra: {pen_txt} ({conf('penumbra')})",
            f"Roughness: {ro_txt} | Haze: {hz_txt} ({conf('haze')})",
            f"Sol (pantalla): {sd_txt} ({conf('sun_direction')})",
            "Advertencia: sRGB 8-bit tonemapeado, NO radiometría; validar A/B en editor.",
        ]
    )


# ================================================================ diff (P5)

# Tolerancias medidas en P2 (evidencia/fotometria/P2_RESULTADOS.md del repo
# puente). Las marcadas [propuesta] NO tienen ground truth contra el motor:
# se declaran honestamente (R4) y el juez final es el ojo del fundador.
_TOL_EV = 0.5  # [P2] ev estable entre corridas ±0.4
_TOL_CCT_MID_REL = 0.20  # [P2] ±20% relativo + dirección obligatoria
_TOL_VIGNETTE_RATIO = 0.12  # [P2] sobre delta de ratio_esquinas_centro, MISMA vista
_TOL_HAZE = 0.15  # [P2] dark_channel_p90 direccional
_TOL_RB = 0.10  # [propuesta] tintes R/B, sin GT de P2
_TOL_PUNTOS_LUMA = 5.0  # [propuesta] black/white point, sin GT de P2
_TOL_BLOOM_INT = 0.20  # [propuesta] solo con spill medible en AMBOS (T168)


def _fila(
    campo: str,
    estado: str,
    ref: Any = None,
    cap: Any = None,
    delta: Any = None,
    tolerancia: str | None = None,
    nota: str = "",
) -> dict[str, Any]:
    fila: dict[str, Any] = {"campo": campo, "estado": estado, "referencia": ref, "captura": cap}
    if delta is not None:
        fila["delta"] = delta
    if tolerancia is not None:
        fila["tolerancia"] = tolerancia
    if nota:
        fila["nota"] = nota
    return fila


def _valor(campos: dict[str, Any], nombre: str) -> Any:
    c = campos.get(nombre)
    if not isinstance(c, dict):
        return None
    return c.get("valor")


def _cmp_num(
    campo: str,
    cr: dict[str, Any],
    cc: dict[str, Any],
    tol: float,
    etiqueta_tol: str,
    extractor: Any = None,
) -> dict[str, Any]:
    """Compara un escalar numérico (o un subvalor vía extractor) con ±tol."""
    a, b = _valor(cr, campo), _valor(cc, campo)
    if extractor is not None:
        a = extractor(a) if isinstance(a, dict) else None
        b = extractor(b) if isinstance(b, dict) else None
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return _fila(
            campo,
            "SKIPPED",
            a,
            b,
            nota="valor null/no medible en referencia o captura "
            "(anti-vacuidad: no se da PASS por no-medirse)",
        )
    d = round(float(b) - float(a), 4)
    estado = "PASS" if abs(d) <= tol else "FAIL"
    return _fila(campo, estado, a, b, d, etiqueta_tol)


def _cmp_banda(
    campo: str, cr: dict[str, Any], cc: dict[str, Any], nota_base: str
) -> dict[str, Any]:
    """Compara la banda cualitativa (string). Sin GT numérico de P2."""
    a, b = _valor(cr, campo), _valor(cc, campo)
    ba = a.get("banda") if isinstance(a, dict) else None
    bb = b.get("banda") if isinstance(b, dict) else None
    if ba is None or bb is None:
        return _fila(
            campo, "SKIPPED", ba, bb, nota="banda no medible en algún lado (anti-vacuidad)"
        )
    estado = "PASS" if ba == bb else "FAIL"
    return _fila(campo, estado, ba, bb, None, "banda igual (cualitativa)", nota_base)


def diff_campos(ref: dict[str, Any], cap: dict[str, Any]) -> list[dict[str, Any]]:
    """PASS/FAIL/SKIPPED por campo. ref/cap = docs completos de analizar()."""
    cr, cc = ref.get("campos", {}), cap.get("campos", {})
    filas: list[dict[str, Any]] = []

    filas.append(_cmp_num("ev_key_to_fill", cr, cc, _TOL_EV, f"±{_TOL_EV} EV [P2]"))

    # cct_highlights: SIEMPRE SKIPPED en exteriores con cielo (T167, P2).
    filas.append(
        _fila(
            "cct_highlights",
            "SKIPPED",
            _valor(cr, "cct_highlights"),
            _valor(cc, "cct_highlights"),
            nota="T167 [P2]: en exteriores con cielo los highlights p85-p98 son "
            "SkyLight/Atmosphere, no el sol — no comparable",
        )
    )

    # cct_midtones: ±20% relativo + dirección obligatoria (P2).
    a, b = _valor(cr, "cct_midtones"), _valor(cc, "cct_midtones")
    if a is None or b is None or float(a) == 0:
        filas.append(
            _fila("cct_midtones", "SKIPPED", a, b, nota="CCT null en algún lado (anti-vacuidad)")
        )
    else:
        d = float(b) - float(a)
        rel = d / float(a)
        estado = "PASS" if abs(rel) <= _TOL_CCT_MID_REL else "FAIL"
        if d > 0:
            direccion = (
                "captura con CCT más ALTO (más fría): bajar Temperature del sol para converger"
            )
        elif d < 0:
            direccion = (
                "captura con CCT más BAJO (más cálida): subir Temperature del sol para converger"
            )
        else:
            direccion = "idéntico"
        filas.append(
            _fila(
                "cct_midtones",
                estado,
                a,
                b,
                round(d),
                f"±{_TOL_CCT_MID_REL:.0%} relativo + dirección [P2]",
                f"{rel:+.1%}; {direccion}",
            )
        )

    for campo, clave in (("tint_shadows", "r_b"), ("tint_highlights", "r_b")):
        filas.append(
            _cmp_num(
                campo,
                cr,
                cc,
                _TOL_RB,
                f"±{_TOL_RB} sobre R/B [propuesta, sin GT de P2]",
                extractor=lambda v, k=clave: v.get(k),
            )
        )

    filas.append(
        _cmp_num(
            "vignette",
            cr,
            cc,
            _TOL_VIGNETTE_RATIO,
            f"±{_TOL_VIGNETTE_RATIO} sobre ratio_esquinas_centro, MISMA vista [P2]",
            extractor=lambda v: v.get("ratio_esquinas_centro"),
        )
    )

    filas.append(
        _cmp_num(
            "black_point",
            cr,
            cc,
            _TOL_PUNTOS_LUMA,
            f"±{_TOL_PUNTOS_LUMA:.0f} luma [propuesta, no calibrada contra motor]",
        )
    )
    filas.append(
        _cmp_num(
            "white_point",
            cr,
            cc,
            _TOL_PUNTOS_LUMA,
            f"±{_TOL_PUNTOS_LUMA:.0f} luma [propuesta, no calibrada contra motor]",
        )
    )

    # bloom: solo validable si AMBOS tienen spill no-null (T168: AE clamp nunca
    # quema píxeles; sin quemados no hay fuente de bloom que medir).
    bl_r, bl_c = _valor(cr, "bloom"), _valor(cc, "bloom")
    sp_r = bl_r.get("spill") if isinstance(bl_r, dict) else None
    sp_c = bl_c.get("spill") if isinstance(bl_c, dict) else None
    if sp_r is None or sp_c is None:
        filas.append(
            _fila(
                "bloom",
                "SKIPPED",
                sp_r,
                sp_c,
                nota="T168 [P2]: sin highlights quemados medibles (spill null) en "
                "referencia o captura — con AE clamp el editor NUNCA quema; "
                "bloom solo validable con referencia que queme o A/B en editor",
            )
        )
    else:
        i_r = bl_r.get("bloom_intensity_sugerida")
        i_c = bl_c.get("bloom_intensity_sugerida")
        d = round(float(i_c) - float(i_r), 4)
        estado = "PASS" if abs(d) <= _TOL_BLOOM_INT else "FAIL"
        filas.append(
            _fila(
                "bloom",
                estado,
                i_r,
                i_c,
                d,
                f"±{_TOL_BLOOM_INT} sobre intensidad sugerida "
                "[propuesta, P2 no pudo validar bloom contra motor]",
            )
        )

    filas.append(
        _cmp_banda(
            "penumbra",
            cr,
            cc,
            "banda SourceAngle comparada cualitativamente; T169: SourceAngle no "
            "seteable por MCP — juez final = ojo del fundador (R4)",
        )
    )
    filas.append(
        _cmp_banda(
            "roughness", cr, cc, "[propuesta] banda→multiplicador MI_* sin calibrar; validar A/B"
        )
    )

    # haze: dark_channel_p90 direccional ±0.15 (P2).
    hz_r, hz_c = _valor(cr, "haze"), _valor(cc, "haze")
    dc_r = hz_r.get("dark_channel_p90") if isinstance(hz_r, dict) else None
    dc_c = hz_c.get("dark_channel_p90") if isinstance(hz_c, dict) else None
    if dc_r is None or dc_c is None:
        filas.append(
            _fila(
                "haze",
                "SKIPPED",
                dc_r,
                dc_c,
                nota="dark_channel null en algún lado (anti-vacuidad)",
            )
        )
    else:
        d = round(float(dc_c) - float(dc_r), 4)
        estado = "PASS" if abs(d) <= _TOL_HAZE else "FAIL"
        direccion = (
            "captura con MÁS haze (bajar FogDensity)"
            if d > 0
            else "captura con MENOS haze (subir FogDensity)"
            if d < 0
            else "idéntico"
        )
        filas.append(
            _fila(
                "haze",
                estado,
                dc_r,
                dc_c,
                d,
                f"±{_TOL_HAZE} dark_channel_p90, direccional [P2]",
                direccion,
            )
        )

    # sun_direction: cualitativo, confianza C (sin GT de P2).
    sd_r, sd_c = _valor(cr, "sun_direction"), _valor(cc, "sun_direction")
    side_r = sd_r.get("side") if isinstance(sd_r, dict) else None
    side_c = sd_c.get("side") if isinstance(sd_c, dict) else None
    if side_r is None or side_c is None:
        filas.append(
            _fila(
                "sun_direction",
                "SKIPPED",
                side_r,
                side_c,
                nota="side no medible en algún lado (anti-vacuidad)",
            )
        )
    else:
        filas.append(
            _fila(
                "sun_direction",
                "PASS" if side_r == side_c else "FAIL",
                side_r,
                side_c,
                None,
                "side igual (cualitativa)",
                "[propuesta] confianza C: solo indicio en pantalla, azimut no "
                "recuperable; juez = Sun Position Calculator / fundador",
            )
        )
    return filas


def diff_lighting_docs(ref: dict[str, Any], cap: dict[str, Any]) -> dict[str, Any]:
    filas = diff_campos(ref, cap)
    medidos = [f for f in filas if f["estado"] in ("PASS", "FAIL")]
    skipped = [f for f in filas if f["estado"] == "SKIPPED"]
    fallos = [f["campo"] for f in medidos if f["estado"] == "FAIL"]
    # anti-vacuidad: nada de PASS si nada se midió
    veredicto = "SIN_DATOS" if not medidos else ("FAIL" if fallos else "PASS")
    return {
        "schema_version": SCHEMA_VERSION,
        "referencia": ref.get("source"),
        "captura": cap.get("source"),
        "veredicto_global": veredicto,
        "fallos": fallos,
        "skipped": [{"campo": f["campo"], "motivo": f.get("nota", "")} for f in skipped],
        "campos": filas,
        "regla": (
            "anti-vacuidad: ningún campo da PASS por no-medirse; lo no medible es "
            "SKIPPED con motivo y el veredicto global los ignora pero los lista. "
            "Tolerancias [P2] = medidas contra Unreal en P2_RESULTADOS.md; "
            "[propuesta] = sin GT contra motor, juez final = ojo del fundador (R4)."
        ),
    }


def resumen_diff(d: dict[str, Any]) -> str:
    ref = Path(str(d.get("referencia"))).name
    cap = Path(str(d.get("captura"))).name
    lineas = [
        f"DIFF LIGHTING — veredicto: {d['veredicto_global']} "
        f"(fallos: {len(d['fallos'])}, skipped: {len(d['skipped'])})",
        f"referencia: {ref} | captura: {cap}",
    ]
    for f in d["campos"]:
        delta = f.get("delta")
        delta_txt = "" if delta is None else f" Δ={delta}"
        tolerancia = f.get("tolerancia") or ""
        lineas.append(
            f"[{f['estado']:>7}] {f['campo']}: ref={_txt(f['referencia'])} "
            f"cap={_txt(f['captura'])}{delta_txt} {tolerancia}".rstrip()
        )
    for s in d["skipped"]:
        lineas.append(f"  SKIPPED {s['campo']}: {s['motivo']}")
    return "\n".join(lineas)


# ================================================================ OCR (P3)

_MAX_BBOXES = 300  # tope honesto de bboxes en la salida (marcador si se corta)
_TESSERACT_TIMEOUT_S = 15.0


def _preproceso_plano(im: Image.Image) -> tuple[Image.Image, int]:
    """Preproceso plano-aware acordado en la investigación: gris + autocontraste
    + binarización + upscale 3-4x (texto pequeño/bajo contraste de planos
    arquitectónicos). Devuelve (imagen procesada, factor de escala)."""
    gray = ImageOps.autocontrast(im.convert("L"))
    # LUT explícita (no lambda): evita ambigüedad de overloads en type checkers.
    bw = gray.point([255 if p > 140 else 0 for p in range(256)])
    w, h = bw.size
    if max(w, h) <= 600:
        scale = 4
    elif max(w, h) <= 1200:
        scale = 3
    else:
        scale = 2
    return bw.resize((w * scale, h * scale), Image.Resampling.LANCZOS), scale


def _parsear_tsv(tsv: str) -> tuple[str, list[dict[str, Any]]]:
    """TSV de tesseract (level page block par line word left top width height
    conf text). Reconstruye texto con saltos de línea por (block,line) y extrae
    bboxes de palabras (level 5). Coordenadas de la imagen PREPROCESADA; el
    caller informa el 'scale' para mapear a la original."""
    lineas: list[str] = []
    palabras: list[dict[str, Any]] = []
    linea_actual: list[str] = []
    clave_previa: tuple[str, str] | None = None
    filas = tsv.splitlines()
    for fila in filas[1:]:  # omitir cabecera
        cols = fila.split("\t")
        if len(cols) < 12 or cols[0] != "5":
            continue
        texto = cols[11].strip()
        if not texto:
            continue
        try:
            conf = float(cols[10])
        except ValueError:
            conf = -1.0
        clave = (cols[2], cols[4])  # block_num, line_num
        if clave_previa is not None and clave != clave_previa and linea_actual:
            lineas.append(" ".join(linea_actual))
            linea_actual = []
        clave_previa = clave
        linea_actual.append(texto)
        palabras.append(
            {
                "text": texto,
                "left": int(cols[6]),
                "top": int(cols[7]),
                "width": int(cols[8]),
                "height": int(cols[9]),
                "conf": round(conf, 1),
            }
        )
    if linea_actual:
        lineas.append(" ".join(linea_actual))
    return "\n".join(lineas), palabras


async def _ocr_tesseract(path: Path, workdir: Path) -> str:
    """Corre tesseract con preproceso plano-aware. Devuelve la salida del tool
    (texto + bboxes) o "ERROR: ..." honesto. Nunca lanza."""
    if shutil.which("tesseract") is None:
        return "ERROR: tesseract no instalado; `sudo apt install tesseract-ocr tesseract-ocr-spa`"
    try:
        with Image.open(path) as im:
            proc_im, scale = _preproceso_plano(im)
    except Exception as e:  # imagen corrupta/truncada: error honesto, no crash
        return f"ERROR: no se pudo preprocesar la imagen: {type(e).__name__}: {e}"
    tmp_path: str | None = None
    try:
        # Temporal bajo workdir (no /tmp: puede estar read-only en la jaula, T121).
        fd, tmp_path = tempfile.mkstemp(suffix=".png", dir=str(workdir))
        os.close(fd)
        proc_im.save(tmp_path)
        # "stdout tsv": salida TSV (no texto plano) — las bboxes alimentan la
        # máscara de texto del analizador (handoff §3).
        args_base = ["tesseract", tmp_path, "stdout", "tsv", "--psm", "11"]
        proc = await asyncio.create_subprocess_exec(
            *args_base,
            "-l",
            "spa+eng",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=_TESSERACT_TIMEOUT_S
            )
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return f"ERROR: tesseract excedió {_TESSERACT_TIMEOUT_S:.0f}s y fue terminado"
        if proc.returncode != 0:
            # spa+eng puede no estar instalado; reintentar sin -l (idioma default).
            proc2 = await asyncio.create_subprocess_exec(
                *args_base,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr2 = await asyncio.wait_for(
                    proc2.communicate(), timeout=_TESSERACT_TIMEOUT_S
                )
            except TimeoutError:
                proc2.kill()
                await proc2.wait()
                return f"ERROR: tesseract excedió {_TESSERACT_TIMEOUT_S:.0f}s y fue terminado"
            if proc2.returncode != 0:
                err = (stderr + stderr2).decode("utf-8", errors="replace").strip()
                return f"ERROR: tesseract falló: {err[:500]}"
        tsv = stdout.decode("utf-8", errors="replace")
    except OSError as e:
        return f"ERROR: fallo de subprocess/temporal: {e}"
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
    texto, palabras = _parsear_tsv(tsv)
    if not palabras:
        return (
            "OCR: sin palabras detectadas (tesseract corrió OK pero no encontró texto "
            f"con confidencia). Preproceso: binarizada + upscale {scale}x, PSM 11. "
            "NO se inventa texto."
        )
    truncadas = palabras[:_MAX_BBOXES]
    marcador = (
        f"\n... [{len(palabras) - _MAX_BBOXES} bboxes más truncadas]"
        if len(palabras) > _MAX_BBOXES
        else ""
    )
    header = (
        f"OCR (tesseract, psm 11) — {len(palabras)} palabras. "
        f"Bboxes en px de imagen preprocesada (upscale {scale}x respecto a la original; "
        "dividir entre scale para mapear)."
    )
    return (
        f"{header}\n{texto}\n---\nBBOXES:\n" + json.dumps(truncadas, ensure_ascii=False) + marcador
    )


# ================================================================ tools


def _resolve(workdir: Path, path_str: str) -> Path:
    """Mismo contrato que files._resolve: rutas Windows (C:\\...) vía winpath,
    relativas contra workdir, ~ expandido."""
    from tlamati.tools.winpath import normalize_win_path

    p = Path(normalize_win_path(path_str)).expanduser()
    if not p.is_absolute():
        p = workdir / p
    return p.resolve()


def make_fotometria_tools(workdir: Path) -> list[Any]:
    from tlamati.core.images import detect_media_type
    from tlamati.tools.registry import Permission, Tool
    from tlamati.tools.winpath import WinPathError, windows_dir_hint

    async def analyze_lighting(args: dict[str, Any]) -> str:
        try:
            path = _resolve(workdir, str(args.get("path", "")))
        except WinPathError as e:
            return f"ERROR: {e}"
        if not path.is_file():
            return f"ERROR: no such file: {path}{windows_dir_hint(path)}"
        try:
            head = path.read_bytes()[:12]
        except OSError as e:
            return f"ERROR: {e}"
        if detect_media_type(head) is None:
            return (
                f"ERROR: {path} no es una imagen soportada (png/jpeg/gif/webp "
                "por magic bytes, no por extensión)"
            )
        # El núcleo P1 es sync y pesado (numpy/Pillow) → no bloquear el loop.
        try:
            resultado = await asyncio.to_thread(analizar, path)
        except Exception as e:
            return f"ERROR: el analizador falló: {type(e).__name__}: {e}"
        resumen = resumen_humano(resultado)
        completo = json.dumps(resultado, indent=1, ensure_ascii=False)
        # Resumen PRIMERO: el registry trunca a 50K chars con marcador honesto;
        # si el JSON excede, que sobreviva lo legible.
        return resumen + "\n---\n" + completo

    async def read_text(args: dict[str, Any]) -> str:
        try:
            path = _resolve(workdir, str(args.get("path", "")))
        except WinPathError as e:
            return f"ERROR: {e}"
        if not path.is_file():
            return f"ERROR: no such file: {path}{windows_dir_hint(path)}"
        try:
            head = path.read_bytes()[:12]
        except OSError as e:
            return f"ERROR: {e}"
        if detect_media_type(head) is None:
            return (
                f"ERROR: {path} no es una imagen soportada (png/jpeg/gif/webp "
                "por magic bytes, no por extensión)"
            )
        return await _ocr_tesseract(path, workdir)

    async def diff_lighting(args: dict[str, Any]) -> str:
        """Compara referencia vs captura (JSONs de analyze_lighting o imágenes).

        P5: esta comparación es la definición determinista de "ya se ve así".
        Acepta ambas cosas por lado: si el path es .json se carga (debe tener
        clave "campos"); si es imagen se analiza con el núcleo P1.
        """
        docs: list[dict[str, Any]] = []
        for clave in ("referencia", "captura"):
            try:
                path = _resolve(workdir, str(args.get(clave, "")))
            except WinPathError as e:
                return f"ERROR: {e}"
            if not path.is_file():
                return f"ERROR: no such file ({clave}): {path}{windows_dir_hint(path)}"
            if path.suffix.lower() == ".json":
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as e:
                    return f"ERROR: {clave}: JSON ilegible: {type(e).__name__}: {e}"
                if not isinstance(doc, dict) or "campos" not in doc:
                    return (
                        f"ERROR: {clave}: el JSON no tiene la clave 'campos' "
                        "(¿es salida de analyze_lighting?)"
                    )
                docs.append(doc)
            else:
                try:
                    head = path.read_bytes()[:12]
                except OSError as e:
                    return f"ERROR: {e}"
                if detect_media_type(head) is None:
                    return (
                        f"ERROR: {clave}: {path} no es imagen soportada ni .json "
                        "(magic bytes, no extensión)"
                    )
                try:
                    docs.append(await asyncio.to_thread(analizar, path))
                except Exception as e:
                    return f"ERROR: {clave}: el analizador falló: {type(e).__name__}: {e}"
        resultado = diff_lighting_docs(docs[0], docs[1])
        resumen = resumen_diff(resultado)
        completo = json.dumps(resultado, indent=1, ensure_ascii=False)
        return resumen + "\n---\n" + completo

    return [
        Tool(
            name="analyze_lighting",
            description=(
                "Analiza la fotometría de una imagen de referencia (render, captura "
                "Unreal, brochure) y devuelve 13 campos {valor, unidad, confianza "
                "A|B|C, método}: EV key-to-fill, CCT highlights/midtones (McCammy), "
                "tintes R/B, vignette, black/white point, bloom, penumbra (banda "
                "SourceAngle), roughness, haze (dark channel), dirección de sol en "
                "pantalla. Salida: resumen humano + JSON completo. Honestidad: campos "
                "no medibles salen null con motivo, NUNCA inventados. sRGB tonemapeado "
                "no es radiometría: validar A/B en editor. Solo lectura; acepta rutas "
                "Windows (C:\\...)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "imagen a analizar"},
                },
                "required": ["path"],
            },
            run=analyze_lighting,
            permission=Permission.AUTO,
            sandboxable=True,
        ),
        Tool(
            name="read_text",
            description=(
                "OCR local vía tesseract con preproceso plano-aware (binarización + "
                "upscale 3-4x + PSM 11): pensado para texto pequeño/rotado/bajo "
                "contraste de planos arquitectónicos y brochures. Devuelve el texto "
                "detectado + bounding boxes por palabra (TSV parseado; las bboxes "
                "alimentan la máscara de texto del análisis fotométrico). Si "
                "tesseract no está instalado devuelve ERROR con el comando de "
                "instalación — NUNCA inventa texto. Acepta rutas Windows (C:\\...)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "imagen con texto"},
                },
                "required": ["path"],
            },
            run=read_text,
            permission=Permission.AUTO,
            # sandboxable=False: ejecuta /usr/bin/tesseract (binario de sistema
            # fuera de una jaula bwrap) y escribe un PNG temporal en workdir.
            sandboxable=False,
        ),
        Tool(
            name="diff_lighting",
            description=(
                "Compara la fotometría de una REFERENCIA contra una CAPTURA y "
                "devuelve PASS/FAIL/SKIPPED por campo con delta y tolerancia "
                "(medidas en P2 contra Unreal). Es la definición determinista de "
                "'ya se ve así': converger el loop aplicar→capturar→diff. Acepta "
                "JSONs de analyze_lighting o imágenes (las analiza internas); "
                "ambas de la MISMA vista/geometría. Anti-vacuidad: lo no medible "
                "es SKIPPED con motivo, nunca PASS. Salida: resumen humano + "
                "JSON. Solo lectura; acepta rutas Windows (C:\\...)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "referencia": {
                        "type": "string",
                        "description": "JSON de analyze_lighting o imagen de referencia",
                    },
                    "captura": {
                        "type": "string",
                        "description": "JSON de analyze_lighting o imagen capturada",
                    },
                },
                "required": ["referencia", "captura"],
            },
            run=diff_lighting,
            permission=Permission.AUTO,
            sandboxable=True,
        ),
    ]
