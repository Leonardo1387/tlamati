# Reglas de código y arquitectura en Unreal (C++ vs Blueprints, Tick, toolsets Python)

Fuente: guía oficial aportada por el fundador 08-dic-2026 (`Guía básica de uso MCP para
unreal.txt`, sección 2). **Todo este archivo es [DOC]** — destilado de documentación,
aún sin comprobar en este editor. Promover a [MEDIDO] solo con evidencia (compilación,
stat, log). Reglas del puente MCP (timeout, secuencial, depuración): en la skill
`creative-apps-mcp-bridges` §29, no duplicar aquí.

## 1. C++ vs. Blueprints
- **La lógica va en C++**: lógica crítica de rendimiento, matemáticas frecuentes, acceso
  repetido a arreglos de actores, bucles `ForEach` sobre múltiples instancias, todo lo que
  corre por fotograma. Razón doble: los modelos rinden mejor en C++ (más volumen de
  entrenamiento) y consumen menos tokens que generando grafos extensos de Blueprints.
- **Blueprints = contenedores**: prototipado rápido, exposición de propiedades para
  diseñadores, ajuste visual, instanciación en el nivel. Cuando la lógica reside en C++,
  el *Event Graph* y el *Construction Graph* del BP quedan vacíos.
- **Anti-patrón prohibido**: encadenar nodos `Delay` para simular temporizadores. Usar
  `Timeline`, timers o delegados en C++.

## 2. Event Tick — control estricto
- **Desactivado por defecto**: `PrimaryActorTick.bCanEverTick = false;` en el constructor
  C++ y *Start with Tick Enabled* desmarcado en BP. Habilitar solo si es estrictamente
  indispensable.
- **Polling → eventos**: sustituir sondeo por fotograma con overlaps, daño, mensajes,
  delegados o `FTimerManager`. Si algo requiere sondeo sin precisión de frame (p. ej.
  percepción de IA): intervalo de tick (p. ej. 0.2 s) o un único manager centralizado
  (Subsystem).
- **Prohibido dentro de Tick**: `Get All Actors Of Class` y cualquier búsqueda global —
  cachear referencias al inicializar o usar Subsystem. Si el build pipeline del proyecto
  bloquea Event Tick en compilación, respetar la regla.

## 3. Materiales y shaders (reglas de código; el flujo de trabajo MCP está en
##    textures-materials.md y materials-layering-advisor.md)
- **Nodos estándar sobre HLSL puro**: preserva compatibilidad multiplataforma y
  optimizaciones internas (*material folding*). HLSL completo solo cuando los nodos
  estándar no soportan la operación.
- **Master Materials + Instancias** para evitar cambios de estado costosos en GPU; mínima
  cantidad de permutaciones (static switches, flags de uso, niveles de calidad) para
  prevenir PSO stutter.
- **Higiene de sombreadores**: sin nodos `If` dinámicos ni ramificaciones complejas (usar
  `Lerp` o interruptores estáticos); empaquetar mapas en escala de grises (Roughness,
  Metallic, AO) en los canales RGB de una sola textura para reducir `TextureSample`;
  verificar conteo de instrucciones en *Stats* / *Material Analyzer*.

## 4. Python: ámbito exclusivo de editor
- Python **no corre en runtime del juego**. Usarlo para automatizar flujos del editor,
  operaciones en lote sobre assets, y tareas que las tools MCP por defecto no cubren
  (p. ej. flujos concretos de animación).
- **Extender el servidor (Toolset Registry)**: métodos estáticos en una subclase de
  `unreal.ToolsetDefinition` decorados con `@toolset_registry.tool_call`, devolviendo JSON
  estructurado y envueltos en transacciones de undo. Refrescar con
  `ModelContextProtocol.RefreshTools`.
- **Cuándo escalar la tool a C++**: `UToolsetDefinition` +
  `UFUNCTION(meta=(AICallable))` solo si la API no está expuesta a Python, se necesitan
  `USTRUCT` complejos, la tool se invoca con alta frecuencia, o debe correr en builds
  cooked (`AIRuntimeCallable`).
