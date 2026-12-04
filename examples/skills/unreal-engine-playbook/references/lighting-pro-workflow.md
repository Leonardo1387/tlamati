# Iluminación profesional archviz: Lumen en tiempo real + bakeado GPU Lightmass

Destilado 2-dic-2026 de DOS fuentes completas pedidas por el fundador, ambas en
`~/code/puente-apps-creativas/curriculum/raw/`:
- `architectural_lighting_guide_transcript.txt` (68 KB, curso en video ~1h, Lumen archviz)
- `light_baking_lightmaps_es_epic.md` (58 KB, tutorial escrito Epic Community ES, bakeado)
Todo **[DOC]** (ninguna afirmación verificada aún en el editor de Fuentes Brotantes).
Complementa `lighting-exposure.md` (cvars/MCP/eye adaptation) y `photorealism-archviz.md`.

## PARTE A — LUMEN EN TIEMPO REAL (curso architectural lighting)

### A1. Ajustes de proyecto (Rendering)
- GI = **Lumen**, Reflections = **Lumen** (screen space refleja solo lo que está en pantalla;
  Lumen refleja fuera de pantalla también). Para BAKEAR: GI = None.
- **Hardware Ray Tracing** (HWRT) cuando esté disponible = mejores reflejos; exige
  Default RHI = **DirectX 12** (Platforms > Windows) y reiniciar. Dos modos:
  *Hit Lighting for Reflections* (mejor calidad, usa el mesh real) vs *Surface Cache*
  (mejor rendimiento, usa mesh distance fields).
- Software RT: *Detail Tracing* (más calidad) vs *Global Tracing* (más rendimiento).
  Solo aplica si HWRT está desactivado.
- Mesh Distance Fields: Show > Visualize > Mesh Distance Fields. Voxel density default 0.2
  (menor número = más resolución = más pesado). Se puede cambiar global o por mesh;
  meshes enormes se pueden separar en partes para mejor calidad.
- Sombras: **Virtual Shadow Maps** = default moderno, recomendado con Nanite.
  Ray traced shadows chocan con Nanite ("big mess" al importar assets de otros proyectos).

### A2. Setup base de luz = 5 actores (interior Y exterior)
DirectionalLight (sol) + SkyAtmosphere + SkyLight + ExponentialHeightFog + PostProcessVolume.
- DirectionalLight: default 10 lux; sol real = **75,000+ lux**. Ctrl+L mueve el sol con el mouse.
  *Source Angle* suaviza sombras (0.53 default; 5 = suave/nublado; 15 = sol grande).
  *Source Soft Angle* controla cómo aparece la luz en REFLEJOS (agua, metal, espejos).
  *Indirect Lighting Intensity* = multiplicador de GI (1 default, 0 = sin GI, 5 = brillante).
  *Volumetric Scattering Intensity* solo hace algo si ExponentialHeightFog tiene
  **Volumetric Fog activado** (god rays: Light Shaft Occlusion + Light Shaft Bloom).
- SkyLight: **Real Time Capture = ON es lo que se necesita para fotorrealismo** (SLS Captured
  Scene). Alternativa: SLS Specific Cubemap + HDRI (hdrihaven) → se puede iluminar TODA la
  escena solo con la skylight. Sky Distance Threshold: dejar default.
- ExponentialHeightFog: arregla el hemisferio inferior oscuro del cielo.
- PPV: *Lens Flare Intensity = 0* (molesto); **Infinite Extent (Unbounded) = ON** para que
  sea global. Exposure: metering mode **Manual** + Exposure Compensation para control
  (auto-exposure simula el ojo: tarda en ajustar al entrar/salir de interiores).

### A3. Múltiples PPV (la técnica clave interior/exterior)
- PPV global (unbounded, priority baja) + PPV acotado por zona (priority ALTA gana).
- Interior: Manual exposure ~13-14; exterior ~10-12 (valores del curso, ajustar por escena).
- **Blend Radius / Blend Weight** para transiciones suaves entre volúmenes.
- Colocación: seleccionar meshes del área → aislar → top view → F (focus) → ajustar caja.
- Sin priority correcto el PPV interior NO aplica aunque cubra la zona (trampa del curso).

### A4. Plugins de posición solar y entorno
- **Sun Position Calculator** (plugin "Sun and Sky"): actor con lat/long/timezone/fecha/hora
  → sol en posición real. Ctrl+L NO funciona con él; se mueve solo por datos. Trae
  DirectionalLight+SkyLight+SkyAtmosphere+VolumetricCloud+brújula como sub-actores.
- **HDRI Backdrop** (plugin): domo 360 para product-viz. Si el tamaño es chico NO afecta a
  la geometría (bug aparente): escalar Size con ceros. Projection Center Z ≈ 90 cm (trípode).
- Cesium Sun/Sky: solo proyectos georreferenciados (no aplica a Fuentes Brotantes).

### A5. Luces de interior (Point/Spot/Rect)
- **Attenuation Radius: SIEMPRE reducirlo al área necesaria** (rendimiento; no dejar default,
  sobre todo Rect y Spot). Fijar antes de duplicar (Alt+drag).
- Units: candela (default) / lumen / unitless. Source Radius suaviza sombras (esfera).
  Source Length = luz lineal (tiras ocultas bajo repisas).
- Spot: Inner/Outer Cone Angle; inner=outer → corte duro; inner<outer → falloff gradual.
- Rect: Source Width/Height, Barn Door Angle/Length (softbox), Source Texture (toma el color
  promedio de la textura → luz de color sin cambiar material).
- **IES profiles**: Spot/Rect tienen IES Texture (gear → Show Engine Content trae perfiles;
  o importar propios). "Use IES Texture Brightness" da valores físicos REALES pero exige
  exposición correcta para que se vean reales.
- Organización: carpetas en World Outliner por área (Global / Interior / nivel / sala),
  renombrar cada luz. Place Actors panel (Window) para no buscar. Isolate selection +
  top view + F = flujo de colocación rápido.
- Mobility con Lumen: Stationary con >4 luces solapadas avisa, pero con Lumen da igual
  (todo se trata como movable/dynamic). **Static solo si se planea bakear.**

### A6. Calidad Lumen desde el PPV (Global Illumination)
- **Lumen Scene Detail**: mínimo real 0.25, default 1; subir a 4 limpia ruido y zonas negras.
- **Final Gather Quality**: 0.25-2 normal; override hasta 4-5 (no extremar).
- **View > Lumen > Overview** (debug): ROSA = missing surface cache (mesh demasiado grande
  → separarlo en partes); AMARILLO = not supported. Herramienta de diagnóstico de calidad.
- Diffuse Color Boost (1-4, default 1), Skylight Leaking (sube GI de la skylight en interiores).
- **Path Tracing** (view mode; requiere HWRT): ground truth offline. Max Samples 2000 default,
  override 200 + denoiser = rápido. Flujo pro: renderizar path tracing y ajustar Lumen para
  acercarse a esa imagen.

## PARTE B — BAKEADO DE ILUMINACIÓN (tutorial Epic ES, GPU Lightmass)

### B1. Lightmaps: requisitos y densidad
- Solo StaticMeshes + luces Static/Stationary (movable NO se hornea). **Nanite debe estar
  DESACTIVADO** en meshes bakeados.
- UV de lightmap: sin solapamientos, dentro del primer UDIM, resolución suficiente.
  Solo se samplea de canales UV 1-4. Auto-generate: Source Index (0) → Target Index (1),
  Min Lightmap Resolution (máx 2048). Override por instancia en Details: máx **4096**,
  valores no-potencia-de-2 permitidos (2500, 3000...).
- **Alt+0 = vista Lightmap Density**: AZUL insuficiente, VERDE óptima, ROJO excesiva
  (cerca de cámara conviene rojo = más calidad donde se ve), NEGRO = sin lightmap o Nanite,
  VERDE PÁLIDO = movable, ROSA = seleccionado. Densidades desiguales entre meshes divididos
  se notan en primer plano → igualar texel density.
- Tras hornear, warning "Superposición del mapa de luz X%" lista mallas con overlap →
  subir min resolution, lightmap manual o dividir mesh.

### B2. Flujo Lumen-preview → bake (LA metodología del tutorial)
1. Subnivel **LSL_*_Realtime** con TODAS las luces + PPV unbounded; geometría/cámaras en
   otros subniveles. Exposición Manual = 1, "Apply Physical Camera Exposure" OFF.
2. Iterar composición con Lumen (aprobación de stakeholders sin hornear).
3. Duplicar el LSL → quitar sufijo _Realtime → activar **LightScenario** (icono bombilla en
   pestaña Levels): permite varios escenarios (día/noche) horneados en UN solo BuiltData.
4. En el LSL de bake: PPV **GI = None, Reflections = None**; luces → **Static** (algunas
   Stationary si se quiere ajustar brillo/color sin re-hornear; SkyLight static no ilumina
   hasta hornear). Debe aparecer notificación "hay que reconstruir la iluminación".
5. **Lightmass Importance Volume** cubriendo el área de trabajo (en el mismo LSL) — sin él,
   bakes larguísimos o crashes.
6. Build > **GPU Lightmass** (nativo desde UE 5.2; Luoshang descartado).
   **RealTime Viewport OFF = 10× más rápido**. Empezar con valores bajos y subir.
   Parámetros: Full Bake vs Bake Visible; Denoiser ON; GI Samples; Stationary Shadow Samples;
   Irradiance Cache Quality.
7. World Settings > Lightmass: **Num Indirect Bounces** 5 típico (10 interiores oscuros);
   Sky Bounces cuidado con sobreexponer; Reflection Quality dejar 1.
   Truco interiores oscuros: albedo temporalmente blanco en material maestro → más rebote.
8. Escenarios múltiples: hornear uno, guardar, deshabilitar visibilidad del LSL horneado,
   habilitar el siguiente, hornear. Solo se hornea el LSL visible.

### B3. Emisivos, canales y GI post-bake
- Material emisivo como fuente horneada: Details > Lightmass > **Use Emissive for Static
  Lighting**. Brillo = fuerza emisiva del material (Emissive Boost bugueado en 5.0 con GPU
  Lightmass). Truco: hornear con emisión baja y subirla después (documentar valores; si se
  re-hornea hay que restaurarlos).
- **Lighting Channels 0-2** en luces Y meshes: inclusión/exclusión selectiva (luz roja solo
  afecta canal 1, etc.).
- PPV > "GI Intensity/Color": post-bake controla el brillo de la GI estática SIN re-hornear;
  solo afecta Static/Stationary/emisivos. Animable por Blueprint/Sequencer (efecto "encender
  luces" con dimmer).

### B4. Reflejos pre-procesados
- ReflectionSphere/Cube: mismo LSL que el LightScenario; se hornean al FINAL; solo luces
  Static/Stationary; máx 4096 resolución; muchas RC = riesgo de crash por VRAM. Se pueden
  añadir tras hornear (solo recalcular esferas, no re-hornear).
- **Planar Reflection**: calidad alta, solo superficies planas, renderiza la escena 2×
  (medido en el tutorial: 69 → 39 fps). Máximo 1 por escena. Única que refleja objetos móviles.
- SSR: solo lo visible en pantalla; cámara fija o poco movimiento; costo alto.

### B5. Bug conocido post-bake
- Alt+0 tras hornear muestra TODO azul (movables aparte) → borrar el asset BuiltData del LSL
  para volver a ver densidad. Repetir tras cada horneado. Conclusión práctica: configurar la
  densidad ANTES de hornear, no depender de revisarla después.
- BuiltData muy grandes pueden crashear el motor al terminar el bake.

## PARTE C — APLICABILIDAD A FUENTES BROTANTES (análisis, no medido)
Estado actual del proyecto: Lumen, 12 RectLights + PostProcess_Casa03, exe packaged, SIN GPU
en WSL (todo corre en Windows).
1. **Inmediato (Lumen, sin cambiar pipeline)**: A2/A3 (exposición manual por PPV, blend),
   A5 (attenuation radius por RectLight), A6 (Lumen Scene Detail ↑, Final Gather ↑,
   Lumen Overview para cazar surface cache rosa/amarilla en muros grandes de la casa,
   Path Tracing como ground truth en el editor de Windows).
2. **Posible upgrade M3 (bake)**: la casa es 100% estática, candidata ideal a B2. Ganaría
   rendimiento en el .exe y GI de mayor calidad; costo: workflow de subniveles LSL, Nanite
   off, luces static, GPU Lightmass en Windows. DECISIÓN PENDIENTE del fundador.
3. **No aplica**: Cesium, HDRI Backdrop (interior sin entorno real), Planar Reflection
   (no hay superficies planas reflectantes grandes), Lighting Channels (escena simple).
