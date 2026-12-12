# evals/ — record library de campañas de evaluación

Forma ICM: **Record library** — un shelf de records (campañas H9, ablations,
baselines), cada uno con su estado en disco.

## Inputs

- Working (por corrida): el harness bajo prueba (`src/tlamati/`, build
  instalado en `.venv/`) + configuración de la campaña.
- Reference (every run): `EVALS.md` en la raíz (protocolo y protocolo de
  lectura del JSONL) y el diseño de la campaña activa (`H9_V3_DESIGN.md` o
  sucesor).

No cargar: resultados de campañas cerradas salvo comparación explícita.

## Process

1. Correr la campaña: `tlamati-eval` según su docstring/CLI.
2. Leer SIEMPRE el campo `error` del JSONL: 504/429 upstream NO es fallo
   nuestro; reintentar antes de concluir regresión.
3. Nombrar resultados con fecha: `*_RESULTS_<fecha>.md` / `.jsonl`.

## Outputs

- `H9_*`, `*_RESULTS*.md`, `baseline_*.jsonl` — records por campaña.
- `HANDOFF_V3*.md`, `HANDOFF_V4_CAMPAIGN.md` — handoffs PROPIOS de las
  campañas (se quedan aquí: son records de este shelf, no del shelf raíz
  `handoffs/`).

## Check

- Baseline real 5/5 (`tlamati-eval`) antes de declarar victoria.
- El record nuevo nombra fecha, config y delta vs. el baseline anterior.
