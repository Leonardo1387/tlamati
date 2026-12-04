# Escaleras subibles en Unreal: Blondel + hueco en losa + soffit inclinado [MEDIDO s22]

Contexto medido: puente-apps-creativas CASA 03 (Fuentes Brotantes), juez
`evidencia/s22/p3_juez_escalera2.py` (trace_world peldano a peldano en el editor).
Veredicto final: SUBIBLE, 0 fallos. Causas de "no sube" medidas, en orden de aparicion:

1. **Losa solida sobre la caja de escalera** (headroom 1.29 m en el descanso). El hueco NO
   es un rect del tamano de la escalera: con escalera en U el hueco es en U
   (R1 sobre tramo 1 + R2 sobre descanso + R3 sobre tramo 2). Con hueco rect simple la
   cabezada del descanso seguia < 2.05 m.
2. **El piso acabado (capa +2 cm sobre toda la huella del nivel) tapaba el hueco por
   arriba**: juez v2 midio cabezada = 3.00 - z en vez de 2.72. El piso acabado tambien se
   parte alrededor de la caja. [MEDIDO: 15 fallos del juez en su 1a corrida, 0 tras partir]
3. **Muros de bodega bajo-escalera a altura completa** atravesando la pisada, y un muro sur
   cerrando el acceso. Regla: closets bajo-escalera solo FUERA de la pisada y siguiendo el
   soffit; el cierre frontal lo da la contrahuella del peldano 1, no un muro.

## Ley de Blondel (aportada por el fundador, calibrada aqui) [DOC fundador + MEDIDO]
- 2R + T = 62..64 cm; R residencial 16..18.5 cm; T 27..30 cm; pendiente 30-37 grados.
- N = round(H / 17.5) con H = piso a piso INCLUIDA losa. Aqui H=3.00 => N=17, R=17.65 cm.
- T=25 cm impuesto por la caja del brochure => 2R+T=60.3 (2 cm bajo Blondel): aceptado y
  documentado; la cabezada manda sobre elBlondel estricto cuando el plano no da mas caja.
- Cabezada minima 2.05-2.10 m desde el borde de CADA peldano al techo/hueco.
- Ancho libre >= 0.90 m; fondo de descanso >= ancho de la escalera.
- Longitud de hueco: L_hueco = ((H_cabezada + E_losa) / R) * T. Con H_cab=210, E_losa=30,
  R=17.65, T=25 => 13.6 -> 14 peldanos bajo hueco; los 3 primeros van bajo losa solida
  (cabezadas medidas 2.52/2.35/2.17 m, todas >= 2.05).

## Soffit inclinado = cabezada constante [MEDIDO]
Peldano como caja de peralte/canto 0.28 m (ztop-0.28 .. ztop) en vez de caja hasta el piso:
el soffit queda paralelo a la linea de peldanos => cabezada 2.72 m constante bajo hueco
(= altura libre 2.70 + acabado). Bonus: el tramo no es un muro macizo de 3 m.

## Verificacion (juez) [MEDIDO]
- Rayo vertical DESCENDENTE corto (ztop+1.2 .. ztop-0.6) sobre el centro de cada pisada:
  da la cara superior real del peldano (|z_med - z_exp| < 3 cm).
- Rayo ASCENDENTE desde z_med+0.05 hasta +5 m: da el techo real de ESE punto (losa solida
  o nada a traves del hueco). Cabezada = techo - z_med, exigida >= 2.05 en los 17.
- Llegada: rayo descendente sobre el primer metro del nivel de arriba (3.02 / 6.00 m).
- MaxStepHeight del pawn: CDO `...Default__BP_FirstPersonCharacter_C` -> propiedad
  `CharacterMovement` (refPath) -> get_properties sobre ese componente -> 45 cm aqui
  (> contrahuella 17.65 => sube). GetObjectProperties directo sobre el Blueprint da error.
- Colision: CTF_UseComplexAsSimple en el BodySetup de cada mesh de peldano/barandal
  (batch de 40 por execute_tool_script, patron evidencia/s22/p2_colision_batch.py).
