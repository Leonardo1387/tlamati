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
