# Capas de material realista + iluminacion archviz (asesor externo, destilado 2-dic-2026)

Fuente: notas de un asesor externo aportadas por el fundador el 2-dic-2026, tras ver el exe de
Fuentes Brotantes con muebles (P3b/s31). Destiladas ENTERAS (regla del fundador 28-nov: no filtrar).
Marcas: [DOC] = consejo tal cual del asesor; [MEDIDO] = verificado por mi contra el proyecto real.

## 0. Reglas de comunicacion con el agente (las 5 que el asesor pide)
1. Numeros, no adjetivos: "iluminacion suave" -> Spread=180deg, Intensity=2000.
2. Un objeto por instruccion: no "crea los muebles"; si "plano 1.8x0.4x0.05 m a 0.45 m, Mesh_Table_Top".
3. Nombres de archivo exactos (el agente no adivina oak_4k.png vs oak_albedo_2k.png).
4. Fases con gate: tras cada export, verificar que el artefacto existe y tiene tamano antes de seguir.
5. Rutas absolutas para HDRI/texturas.
[MEDIDO] Las 5 ya se cumplen en este proyecto: geo.json/muebles.json con numeros, ejecutores por
fases (--fase A|B|C|D) con juez independiente despues de cada una, rutas absolutas en evidencia/.
Lo que NO se cumplia: no existia el gate ESTETICO de material por capas (eso es el P4 de s31) ni
la capa 2/3 del material (ver seccion 1).

## 1. Por que un material se ve plano: las 3 capas [DOC]
Un material es plano cuando la superficie tiene UN tono, UN roughness y una normal uniforme.
En la realidad ninguna superficie es homogenea: la madera tiene vetas mas mates, la tela trama,
el cuero poros. Capas minimas creibles en UE5:

- CAPA 1 (se ve a 2-3 m): BaseColor + Roughness MAP + Normal MAP a 2K/4K.
  Regla dura: el Roughness NUNCA escalar fijo; debe ser un mapa que varie (madera 0.35-0.55:
  veta oscura = mas mate, clara = mas brillante). Con 0.45 plano se ve plastico pintado.
- CAPA 2 (se ve a <1 m, "detail texture"): micro-superficie (grano de madera, trama de tela, poro
  de cuero) superpuesta con tiling alto 5x-15x. Dos componentes: detail NORMAL y detail ROUGHNESS.
  El detail normal se mezcla con el normal base con el nodo BlendNormal de UE5 (NO un add simple:
  rompe la direccion de la normal). El detail roughness se multiplica/mezcla con el roughness base.
  Esto es lo que hace que a 30 cm del sofa la tela muestre hilos individuales.
- CAPA 3 (propiedades opticas adicionales):
  - Clearcoat: capa de "pintura". Madera barnizada 0.2-0.4 con clearcoat roughness 0.1-0.2;
    cuero 0.1-0.2; tela 0. Sin clearcoat la madera se ve "seca".
  - Sheen: luz dispersa en fibras de tela (el halo de los bordes de un cojin). Telas 0.3-0.5 con
    sheen color ligeramente mas claro que el albedo. Sin sheen la tela se ve plastico mate.
  - Ambient Occlusion: multiplicada sobre BaseColor en zonas de contacto (cojin-sofa, pata-piso).
    Se conecta al canal AO del Principled.

REGLA DE DISTANCIA: en VR/recorrido la camara esta a 0.3-2 m => practicamente todo esta en rango
de detail texture. Todo mueble al que el usuario pueda acercarse a <2 m necesita las 3 capas.
Fondo lejano (paredes lejanas, techo) puede funcionar con solo capa 1.

FUENTES de texturas: Megascans incluido con UE5 (carpeta en Content Browser, 4K/8K con todos los
mapas PBR) = lo mas rapido para muebles hero. Alternativas: Poly Haven (gratis 4K), packs Fab/Quixel.

REPARTO Blender vs UE5: en Blender modelado, UVs y (si hay nodos procedurales) bake a texturas
planas. El Principled BSDF exporta SOLO BaseColor, Roughness, Metallic, Normal, Specular, IOR,
Transmission. Clearcoat, Sheen y Detail Textures NO existen en Blender => se construyen en UE5.
En UE5: un Master Material con TODOS los parametros (incl. DetailNormal, DetailScale, Clearcoat,
Sheen) y Material Instances por mueble donde solo cambian texturas y numeros. Un master alimenta
20 muebles con variaciones.

## 2. Iluminacion profesional [DOC]
Regla: no es "poner muchas luces", es simular una escena fotografica: 1 fuente principal fuerte
(sol o lampara principal), fuentes secundarias debiles (rebotes/relleno), y una relacion de
contraste que el ojo reconoce como natural.

Luz natural:
- Sol = Directional Light. Intensity dia claro 100k-150k, nublado 20k-40k. Angle 5-10deg (mayor =
  sombras suaves/nublado; menor = duras/mediodia). Color no blanco puro: mediodia 5500K ~
  (1.0,0.97,0.92); atardecer 3000K ~ (1.0,0.7,0.4). La rotacion define la hora; en interiores
  importa el angulo de incidencia por la ventana (rasante=baja=tarde, cenital=alta=mediodia).
- Cielo = Skylight con HDRI. Aporta: luz ambiental que llena sombras (sin HDRI sombras negras),
  reflejos en superficies brillantes (vidrio, piso pulido, metal), color de la luz indirecta
  (cielo azul -> sombras azuladas; anaranjado -> calidas). Intensity dia 30k-60k, noche 1k-5k.
- Ventanas = Rect Light del TAMANO EXACTO de la abertura. Critico: sin Rect Light la luz entra por
  toda la pared. Size = size de la ventana. Intensity dia 5k-10k (fuente principal del interior).
  Color ligeramente calido si entra sol directo, neutro si es difusa. Spread 60-90deg (menor = mas
  direccional/haz; mayor = mas difusa). Barn Doors recortan el cono para que la luz caiga solo en
  la pared opuesta y no se esparza por el techo: es lo que hace las "manchas de sol" en el piso.

Luz artificial interior (aqui falla la mayoria):
- Errores tipicos: Point Lights para todo (omnidireccional, sin sombras definidas, se ve de
  videojuego); intensity arbitraria que no corresponde a la potencia real del fixture.
- Lo correcto: Spot Lights con IES para downlights/arandelas/apliques. El IES es la firma
  fotometrica real del fixture (hotspot central, falloff, anillos). Sin IES un downlight proyecta
  cono uniforme; con IES proyecta el patron real con centro brillante y bordes suaves. Es la
  diferencia MAS VISIBLE entre "se ve real" y "se ve renderizado".
- Intensity en candelas o lumenes (no unitless): downlight tipico 500-1500 lm; lampara de pie
  800-2000 lm.
- Color: 2700K calido residencial ~ (1.0,0.9,0.78); 3000K neutro-calido ~ (1.0,0.95,0.88);
  400K frio oficina ~ (1.0,0.97,0.92).
- Attenuation Radius coherente con la habitacion: sala de 5 m -> radius 3-5 m. Demasiado grande y
  la luz llega donde no deberia.
- Cast Volumetric Shadow = ON en todas las luces: hace que la luz interactue con el fog y cree haces.
- Point Lights SOLO para: lamparas de mesa con pantalla (difusa omnidireccional), velas, bombillas
  expuestas. Nunca como fuente principal.
- Rect Lights para: tiras LED, luminarias lineales, luz que sale de una abertura (ventana, puerta
  abierta a otra habitacion iluminada).

Lumen:
- Reflection Method: Screen Space para VR (rapido), Ray Traced para renders finales (preciso en
  superficies reflectantes).
- Scene Quality: en el PostProcessVolume subir "Lumen Quality" a 4 (Epic). A valores bajos las
  superficies brillantes "hierven" (flickering) al mover la camara.
- Hardware Ray Tracing: con GPU RTX activarlo en Project Settings. Lumen usa los RT cores para
  hit-test contra geometria real en vez de Signed Distance Fields => elimina fugas por paredes
  delgadas y mejora drasticamente las sombras.
- Surface Cache: Lumen construye cache de superficie; si mueves objetos se actualiza. En VR es
  transparente; en renders asegurar cache limpio antes de capturar.

Volumetrica (atmosfera): ExponentialHeightFog NO es "niebla". A baja densidad (0.01-0.05 interior)
simula el scattering de la luz en particulas del aire (polvo, humedad). Hace: visibles los haces de
las Spot/Rect (los shafts); anade profundidad (paredes lejanas mas tenues); da "cuerpo" a la luz
(sin fog la luz parece matematica; con fog parece fisica). Parametros: FogDensity 0.01-0.03
interior / 0.003-0.01 exterior; FogInscatteringColor ligeramente calido (0.95,0.93,0.90) interior,
mas frio exterior; FogHeightFalloff 0.1-0.5 (mayor = el fog se concentra abajo, como en una
habitacion real).

Post-Process (la mesa de color):
- Local Exposure: simula la adaptacion del ojo. Sin esto, una habitacion con ventana brillante se
  ve toda subexpuesta (el motor expone para la ventana y el interior queda negro). Con Local
  Exposure ON el motor ajusta por regiones de la pantalla, como la retina. Es el parametro MAS
  IMPORTANTE para interiores con ventanas.
- Bloom: intensidad 0.2-0.4, threshold 1.0. A mas de 0.5 se ve artificial.
- Color Grading: WhiteBalanceTemp 5500K dia neutral / 3200K noche calida; Saturation 1.0-1.1
  (1.0 plano; 1.05-1.1 vida sin saturar); Contrast 1.05-1.15; Shadows Tint ligeramente frio
  (0.95,0.97,1.0) => sombras azuladas como en fotografia; Highlights Tint ligeramente calido
  (1.0,0.98,0.95) => luces doradas.
- TAA: obligatorio en VR (sin TAA el aliasing en movimiento es molesto).
- Ambient Occlusion intensidad 0.3-0.5: sombras en uniones (esquina pared-piso, pata de mesa contra
  pared). Lumen ya hace GI, pero el AO del post-process anade "grounding" extra en micro-sombras.

Relacion de temperaturas (error comun: toda la escena a la misma temperatura). En la realidad:
luz exterior/ventana 5500-6500K (fria, azulada); luz artificial interior 2700-3000K (calida,
dorada). El contraste entre ambas es lo que hace que la escena se sienta "habitada". Si todo esta
a 4000K la imagen se ve "correcta" pero plana. Si la ventana da 5500K y las lamparas 2700K, el ojo
registra automaticamente "estoy dentro, hay sol afuera".

Paredes con grosor real: si las paredes son planos de 0 grosor la luz atraviesa y se fuga a la
habitacion de al lado. Con Lumen se nota como resplandor no natural en las esquinas. Solucion:
modelar paredes con grosor minimo 15-20 cm en Blender. No es exageracion: es lo que la fisica de la
luz espera.

## 3. Estado de Fuentes Brotantes contra estas capas (MEDIDO 2-dic-2026, evidencia/s32/p1-p5)
- CAPA 1: CUMPLIDA con matices. El master M_Surface_Opaque (11 nodos) ya tiene T_diff, T_rough,
  T_nor_gl, T_ao como TextureSampleParameter2D + P_Tiling + P_Metallic + P_Tint. El Roughness ES un
  mapa real que varia (white_maple rough std=0.067 rango 0.59-0.94; cotton_jersey std=0.081 rango
  0.51-1.00) => NO es escalar fijo, el consejo clave de la capa 1 ya se cumple.
- CAPA 1, PERO: los normal maps de las maderas de mueble son CASI PLANOS. Fuerza del relieve
  (std de desviacion del neutro 0.5 en los canales XY): white_maple_veneer 0.0041, dark_wood 0.0053,
  american_walnut_veneer 0.0073, wood_floor 0.0074, aluminio_negro y loza_blanca 0.0000 (planos).
  10 de 22 normal maps son planos o debiles. CONTRASTE: concrete_block_wall 0.0691, grass_ground
  0.0665, wood_floor_deck 0.0546 (fuertes). => La madera de los muebles tiene color y brillo que
  varian pero SIN relieve: por eso "se ve bonita la madera a detalle" (capa 1 ok) pero falta cuerpo.
  Esta es la causa raiz medida de lo que el fundador reporta.
- CAPA 2 (detail texture): NO EXISTE. El master no tiene ningun parametro con "Detail"
  (tiene_capa2=false), ni DetailNormal ni DetailScale, ni nodo BlendNormal.
- CAPA 3: NO EXISTE. Sin Clearcoat (tiene_capa3=false) => madera "seca"; sin Sheen => tela
  "plastico mate". Y aunque T_ao ESTA importado y cableado al nodo TextureSampleParameter2D_3, el
  pin MP_AmbientOcclusion del material esta DESCONECTADO => el AO no participa (medido: get_property_input
  MP_AmbientOcclusion -> desconectado). Fix barato y de alto impacto.
- Luces: 12 RectLight Stationary 1200 cd, 5600 K, sourceWidth 90, barnDoorAngle 88, attenuationRadius 400,
  bCastVolumetricShadow=FALSE. 1 DirectionalLight intensity=8 5800K bAtmosphereSunLight=true (sol
  atmosferico, correcto). 1 SkyLight SLS_CapturedScene intensity=1 bRealTimeCapture=true (cielo
  capturado en tiempo real, correcto: no necesita HDRI estatico). SkyAtmosphere + VolumetricCloud presentes.
  => Cero SpotLights con IES (el consejo de luz artificial interior NO aplicado: no hay downlights,
  toda la luz interior es RectLight plana de techo).
  OJO: las 12 RectLight a 5600 K contradicen la regla de temperaturas (interior deberia ser
  2700-3000 K calido para contrastar con el sol de 5500-6500 K de la ventana). En s24 se hizo un
  barrido que dio 5600 K como unico que cumplia las 4 vistas del juez -> ese juez medido con la
  exposicion adaptativa; re-evaluar con la relacion de temperaturas del asesor.
- Niebla: ExponentialHeightFog density=0.0436 (dentro del rango 0.01-0.05 que el asesor da para
  interior, en el extremo alto), heightFalloff=0.2 (en rango 0.1-0.5), FogInscatteringLuminance=
  (0,0,0) => inscattering NEUTRO/oscuro, no el (0.95,0.93,0.90) calido que pide. bVolumetricFog NO
  es leible por MCP ni por grep binario del external actor => no confirmado si esta ON (los
  "haces" requieren volumetric ON + bCastVolumetricShadow ON en las luces, que esta en FALSE).
- PostProcess: solo 4 overrides en TRUE (BloomIntensity, BloomThreshold, AutoExposureMethod,
  AutoExposureBias) pero sus valores leen null por MCP (trampa T86: get_vector_parameter_value/
  valores de settings devuelven null en exito). Valores actuales leibles: bloomIntensity=0.8
  (el asesor pide 0.2-0.4 => EL DOBLE, riesgo de verse artificial), bloomThreshold=1 (ok),
  autoExposureMethod=AEM_Histogram con min=max=1.5 (exposicion FIJA, no adaptativa: esto explica
  por que el deck se lavo y hubo que corregir con tint en s31), localExposureMethod=Bilateral
  PERO bOverride=False (Local Exposure presente como metodo pero SIN override => el consejo mas
  importante del asesor para interiores con ventanas NO esta activado de forma controlada),
  ambientOcclusionIntensity=0.5 (en el rango 0.3-0.5, ok) pero el AO del POST-PROCESS es distinto
  del AO del material que esta desconectado, colorSaturation=(1,1,1,1) y colorContrast=(1,1,1,1)
  (sin grading: el asesor pide sat 1.05-1.1 y contrast 1.05-1.15), vignetteIntensity=0.4,
  lumenSceneLightingQuality=1 y lumenReflectionQuality=1 (el asesor pide 4/Epic; a 1 hierven los
  reflejos al mover la camara), lumenFinalGatherQuality=1, lumenMaxReflectionBounces=1.
- r.RayTracing=True YA esta en DefaultEngine.ini (linea 33) + RayTracingProxies habilitado => el
  hardware ray tracing del Lumen que pide el asesor esta disponible (falta confirmar que el exe lo
  use; en editor si).
- Paredes con grosor: modelo_c03.py usa ESP_EXT=0.15 m y ESP_INT=0.10 m. El exterior cumple el
  minimo de 15-20 cm; el interior esta en 10 cm (por debajo del minimo del asesor => posible fuga
  de luz Lumen en muros interiores delgados). En geo.json los muros vienen como tuplas
  ["H", x0, y0, largo, espesor] con espesor 0 => el espesor real lo pone el generador, no geo.json.
