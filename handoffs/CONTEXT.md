# handoffs/ — shelf de handoffs de sesión

Registro histórico de handoffs entre sesiones del desarrollo de tlamati
(fases A→E, dogfood, ICM). Son L4/producto: artefactos por corrida, no
referencia. Uno por evento de cierre de sesión o compactación grande.

## Inputs

- Working (por corrida): el texto del handoff que cierra una sesión
  (formato libre; primera línea = título con fase/tema).
- Reference (every run): `HANDOFF_ICM_CIERRE.md` — el handoff VIGENTE del
  desarrollo (ciclo ICM cerrado el 11-dic: pasos 1-2-3 mergeados); es el
  único que una sesión nueva debe leer primero (junto con el skill
  `tlamati-harness-project`).

No cargar: los 34 handoffs restantes de golpe; cada uno se lee solo si la
tarea actual nombra su fase (grep por `HANDOFF_FASE_X` en los docstrings de
`src/` indica cuál documenta cada decisión).

## Process

1. Al cerrar una sesión que deja trabajo pendiente: escribir el handoff
   nuevo AQUÍ (no en la raíz del repo), nombre `HANDOFF_<TEMA>.md`.
2. Regenerar el índice: `python -I scripts/index.py handoffs` desde la raíz.

## Outputs

- `HANDOFF_*.md` — un archivo por handoff.
- `_index.md` — generado por `scripts/index.py`; NUNCA editar a mano.

## Check

- `python -I scripts/links.py` pasa (todo link del shelf resuelve).
- El handoff vigente responde: estado verificado, pitfalls nuevos, próximo
  paso y quién lo autoriza. Si falta alguno de los cuatro, el handoff falla
  su check y se corrige antes de cerrar la sesión.

Nota: el patrón `HANDOFF_*.md` del `.gitignore` cubre cualquier
profundidad, así que este shelf (salvo este contrato y el índice) nunca
entra a git — es historia local del desarrollo, no contenido publicado.
