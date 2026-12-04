# Archviz render prompt — estructura genérica destilada
Origen: prompt "TURN THE DRAWING INTO NUMBERS..." aportado por el fundador 29-nov-2026
(proyecto de casa japonesa con arce; sus NUMEROS y su luz azul son de ESE plano, no genéricos).
Estado: [DOC] destilado de prompt externo; lo que aquí se marque [ADOPTADO] ya entra al flujo
casa-fb134. Convención del playbook: nada se usa sin placeholder explícito.

## Regla de oro: TODO valor concreto del prompt original es un [SLOT]
El prompt mezcla método (genérico) con datos de SU proyecto (casa 14x14 m, cedro quemado,
tatami, arce rojo, blue hour). Al reusarlo: sustituir cada corchete por el dato del proyecto
ACTUAL. Si un corchete se queda con el valor original, el render sale de la casa equivocada.

## Los 6 bloques del método (genéricos)
1. NUMBERS FIRST: leer el plano a números ANTES de modelar (escala, recintos con esquinas en m,
   muros con espesor, puertas/ventanas con ancho y alto, muebles con posición, y "qué no cuadra").
   [ADOPTADO] = nuestro F1 geo.json v2; el bloque "what doesn't add up" = nuestra sección de
   jueces/contradicciones (ppm 91.9 vs 84.4 se cazó así).
2. LOCK THE LOOK: 3 prompts de imagen (uno por vista a renderizar) con LA MISMA lista de
   materiales en los 3. [ADOPTADO] = vistas fijas del proyecto + lista de materiales de brochure
   (p6) como única fuente de verdad de materiales.
3. BUILD LIKE A CARPENTER: un script Python de Blender; cada parte = su propio objeto; cada
   objeto TAGGEADO con su etapa (cimentación, estructura, pisos, muros, interiores, techo,
   jardín) => el film puede volarlas por etapa y contarlas. [ADOPTADO PARCIAL]: objetos por parte
   y tag de etapa SÍ (ya lo hacemos: registro_escena.json); el film por etapas es opcional.
4. COMPARE WITH REFERENCES: render 960x540 @ 32 muestras, referencia al lado, LISTA de diferencias
   (proporciones, materiales, luz, faltantes, intersecciones); corregir la lista y re-renderizar;
   PARAR CUANDO LA LISTA ESTÉ VACÍA. [ADOPTADO] = nuestro juez A/B contra paneles/renders del
   brochure, pero con el criterio de parada explícito (lista vacía) que nos faltaba.
5. PICK THE LIGHT: flag --look con al menos 2 presets renderizados DESDE LA MISMA CÁMARA.
   [ADOPTADO COMO REGLA]: la luz NUNCA es un valor fijo del flujo; es parámetro. El preset por
   default lo decide el proyecto según SUS referencias (casa japonesa = dusk/blue hour;
   Fuentes Brotantes = día cálido según p10-p17). NUNCA heredar el blue hour como default.
6. FILM IT BUILDING ITSELF + MAKE IT FIT YOUR GPU: cámara que arranca en el plano impreso,
   piezas que vuelan por etapa en clay, ola de materiales; y auditoría de memoria (meshes por
   polycount, texturas por tamaño) recortando solo para el film. [NO ADOPTADO HOY]: es capa de
   video/marketing; queda disponible como fase opcional F6 cuando el fundador la pida.
   La auditoría de memoria SÍ se adopta como chequeo previo a cook (polycount/texturas top-10).

## Anti-regla heredada del prompt
"Never face a blank wall up close": toda cámara de render o captura 1a persona se coloca mirando
a contenido (vano, mueble, jardín), nunca a un muro ciego a quemarropa. [ADOPTADO] para las
capturas de cierre del fundador.
