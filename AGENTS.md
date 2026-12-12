# tlamati

Harness de agentes open-source en Python (BSL 1.1): contexto por capas
(C4 instrucciones / C6 workspaces+routing / compactación), evaluación
(`tlamati-eval`) y dogfooding sobre sí mismo. Metodología oficial de
workspaces: **ICM** — ver `docs/ICM.md` y el skill vendored
`examples/skills/icm-architect/`.

## Where things live

| Carpeta | Qué guarda |
|---|---|
| `src/tlamati/` | el harness (paquetes: context, core, mcp, memory, tui...) |
| `tests/` | suite pytest (paquete con `__init__.py`; CI corre `pytest` a secas) |
| `docs/` | documentación publicada (`ICM.md` = declaración oficial) |
| `examples/skills/` | skills vendored (incl. `icm-architect`, MIT adentro) |
| `evals/` | campañas de evaluación (record library; resultados + handoffs propios) |
| `handoffs/` | shelf de handoffs de sesión (histórico local; `_index.md` generado) |
| `scripts/` | tooling del repo: auditorías + `links.py`/`index.py` de ICM |
| `research/`, `bench/`, `fixtures/` | investigación, benchmarks, datos de test |
| `README.md`, `PRD_TLAMATI.md`, `CHANGELOG.md` | identidad, producto, historia |

## Route by task

| Si la tarea es... | Ve a | Stop at |
|---|---|---|
| tocar código del harness | `src/tlamati/` (+ su docstring de donor) | suite verde + ruff/mypy |
| sesión nueva de desarrollo | `handoffs/` (el handoff VIGENTE) + su skill | leer antes de actuar |
| estructura de workspaces | `docs/ICM.md` + `examples/skills/icm-architect/SKILL.md` | walk test |
| evals / regresión de calidad | `evals/` + `EVALS.md` | baseline `tlamati-eval` |
| docs publicadas | `docs/`, `README.md` | links.py verde |

## Comandos canónicos (CI-exactos)

    uv run ruff check --no-cache . && uv run ruff format --check --no-cache . && uv run mypy && .venv/bin/pytest -q

## Reglas duras

1. Nada pasa sin su check (suite + lint). Ruff local miente por caché:
   SIEMPRE `--no-cache`.
2. `HANDOFF_*.md`, `CLASE_*`/material `edu/` de sesión: NUNCA a git.
3. Prefijo del system prompt = sagrado (caché): sin archivos ICM el
   prefijo es byte-idéntico; cualquier cambio a C4/C6 lo demuestra con
   smoke de system-tokens antes/después (`docs/ICM.md`).

## Desviación ICM deliberada

ICM guarda sus scripts en `_tools/`; tlamati los tiene en `scripts/`
porque YA existía con tooling propio — un solo home para "scripts del
repo" (invariante 1 sobre el 10; SKILL.md lo permite si se escribe el
porqué). Los checks de ICM corren como
`python -I scripts/links.py` / `python -I scripts/index.py <carpeta>`.
