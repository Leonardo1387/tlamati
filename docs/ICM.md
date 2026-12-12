# ICM — metodología oficial de organización de workspaces en tlamati

> Estado: **OFICIAL** desde 2026-12-11 (aprobado por el fundador: "implementar
> esta metodología de organización para tlamati"). El método completo vive en el
> skill vendored `examples/skills/icm-architect/SKILL.md` — este documento NO lo
> duplica; mapea ICM ↔ tlamati y fija los contratos de adopción.

## Qué es ICM

**Interpretable Context Methodology** (Van Clief & McDermott, arXiv:2603.16021,
repo `RinDig/icm-architect`, MIT, ~11k estrellas): la estructura de carpetas ES
la arquitectura del agente. Carpetas numeradas = secuencia, jerarquía = scoping
de contexto, markdown = estado. Un agente leyendo los archivos correctos
reemplaza un framework multi-agente.

Declaración oficial: **los workspaces de tlamati siguen ICM.** Cualquier
workspace, ejemplo o estructura de trabajo nueva del proyecto se diseña (o se
reestructura) con los modos Build / Restructure del skill, y pasa el walk test
antes de darse por terminada.

## Mapeo de capas ICM ↔ tlamati (verificado en código)

| Capa ICM | Rol | Implementación en tlamati |
|---|---|---|
| L0 `AGENTS.md` | routing raíz: identidad + tabla de rutas | C4 `context/instructions.py` YA lee `AGENTS.md` (fallback `CLAUDE.md`) |
| L1 `CONTEXT.md` raíz | routing de proyecto | C6 capa 1 MAPA: `.tlamati/routing.md` (`context/routing.py`) |
| L2 `CONTEXT.md` por carpeta | LA superficie de control (contrato) | C6 capa 2 HABITACIONES: `context_file` del workspace activo |
| L3 `references/` / `_shared/` | factory: referencia estable | librería de skills (`memory/skills.py`) + `examples/skills/` |
| L4 `output/` | product: artefacto por corrida | outputs de sesiones, evals, handoffs |

## Formas ICM aplicadas al propio repo

| Parte de tlamati | Forma ICM |
|---|---|
| Pipeline de desarrollo (fases A→E) | **Pipeline** (secuencia numerada con checks) |
| `evals/` (campañas de evaluación) | **Record library** (shelf de records con estado) |
| Skills (`examples/skills/`, librería) | **Factory shelf** (referencia estable, sin estado) |

## Contrato duro con el caché (invariante tlamati que ICM NO conocía)

ICM no conoce el KV-cache; tlamati SÍ: el prefijo del system prompt es
cacheable y sagrado. Por eso la adopción respeta:

- **Sin archivos ICM en el workspace, el prefijo queda BYTE-IDÉNTICO**
  (baseline ratchet: sin `AGENTS.md` raíz / sin `CONTEXT.md`, la construcción
  del system prompt produce exactamente los mismos bytes que antes de la
  adopción). Cualquier cambio estructural que toque capas C4/C6 debe demostrar
  esto con el smoke de system-tokens antes/después.
- **Fail-soft:** un `CONTEXT.md` roto o ausente degrada honestamente (prosa
  libre / mapa mínimo), NUNCA rompe una corrida.
- **Presupuesto:** cargar solo lo que el paso necesita (<8k tokens por
  contrato+inputs, invariante 7 de ICM) coincide con el presupuesto de
  contexto de C6.

## Walk test — protocolo de verificación oficial

Toda estructura ICM en tlamati (el repo mismo o un workspace de ejemplo) se
verifica caminándola en frío, como un agente sin memoria
(sección "The walk test" de `examples/skills/icm-architect/SKILL.md`):

1. ¿La raíz responde *dónde estoy* y *a dónde voy para la tarea actual* en el
   entry file + máximo 2 lecturas más?
2. ¿Cada carpeta de trabajo tiene `CONTEXT.md` con inputs exactos (paths en
   backticks), proceso, outputs y check?
3. ¿El estado se puede afirmar SOLO con lo que hay en disco (incl. veredictos
   `check.md`)?
4. ¿Algún archivo de routing está cargando contenido? → mover al shelf, dejar
   puntero.
5. ¿Algún hecho vive en dos lugares? → elegir un home, linkear desde el otro.
6. ¿`python -I _tools/links.py` pasa (todo link y path de input resuelve)?
7. ¿Un contrato + sus inputs queda bajo ~8,000 tokens?
8. ¿Toda violación deliberada de un invariante está explicada donde ocurre?

Si un paso falla, se arregla la estructura (mover/partir archivos), no se
explica más.

## Motor ICM nativo (paso 3) — el contrato entra al prefijo

Desde el paso 3, C6 (`context/routing.py`) no solo inyecta el mapa de
workspaces: **entiende el contrato ICM.** La mecánica:

1. **Detección por nombre.** Si el `context_file` del workspace activo se
   llama exactamente `CONTEXT.md`, o hay un `CONTEXT.md` junto a él (invariante
   4 de ICM: toda carpeta de trabajo tiene contrato), el harness lo parsea.
   Cualquier otro nombre (`contexto.md` sin contrato hermano...) conserva el
   comportamiento de prosa libre del paso 2 **byte a byte** (ratchet: la
   versión `1feaea64bbb1` del fixture de prosa sigue inmóvil).
2. **Inyección estructurada.** El contrato se inyecta en la capa 2 como
   secciones canónicas `## Inputs` / `## Process` / `## Outputs` / `## Check`
   (formato de `assets/templates/stage-CONTEXT.md` del skill vendored), con
   la etiqueta `Contrato ICM del workspace (capa 2):` en el prefijo. El
   parser es tolerante: cabeceras en inglés o español (con o sin acentos),
   listas `-/*/1.`, cualquier nivel de encabezado.
3. **Fail-soft, siempre.** `CONTEXT.md` ilegible, vacío o sin secciones
   reconocibles → degradación honesta: si hay prosa de respaldo se usa la
   prosa, se anota el porqué en `error`, y la corrida NUNCA se rompe. El
   path-escape guard de C6 se aplica igual al contrato.
4. **Versión.** El hash del prefijo (campo `version`) se computa sobre el
   bloque final (contrato renderizado o prosa), así cualquier cambio de
   contrato mueve la versión y el KV-cache se invalida de forma observable.

Invariante duro (idem paso 2): **sin archivo ICM, el prefijo es
byte-idéntico.** Demostrado por `tests/test_routing_icm.py`
(`TestByteIdenticidadSinContrato`, ratchet literal capturado el 11-dic con
`a077f7d`).

### Walk test por workspace (motor nativo)

Para verificar que un workspace real usa el motor:

```bash
# 1. el contrato existe y el parser lo reconoce (no lanza, no inventa)
.venv/bin/python -c "
from pathlib import Path
from tlamati.context.routing import load_routing
r = load_routing(Path('.'), task='TU-TAREA-AQUI')
print('activo:', r.active.name if r.active else None)
print('contrato:', bool(r.active and r.active.contract))
print('error:', r.error or '—')
"
# 2. los links del contrato resuelven (invariante ICM)
.venv/bin/python -I scripts/links.py
# 3. suite verde (ratchet incluido)
.venv/bin/pytest tests/test_routing_icm.py -q
```

## Vendoring y licencia

El skill se vendeó VERBATIM en `examples/skills/icm-architect/` el 2026-12-11
(sin su `.git`, con su `LICENSE` MIT adentro; atribución en `NOTICE.md`).
Decisión deliberada: tlamati trae su propia metodología con el harness, sin
depender de que el repo upstream siga vivo. Los scripts de ICM
(`scripts/{links,index,quotes,viz}.py`, stdlib puro) se copian al workspace que
los necesite como `_tools/` según el propio método.

## Prueba de integración (paso 1)

El catálogo de skills de tlamati debe listar `icm-architect` cuando se apunta
a `examples/skills/` (`tlamati --skills-dir examples/skills`), y `skill_view`
debe cargarlo con sus linked files (`references/`, `assets/`, `scripts/`).
El frontmatter trae `license: MIT` — el parser lo conserva en `fm_extra` sin
romper el catálogo.
