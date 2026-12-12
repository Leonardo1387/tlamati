# examples/skills/ — factory shelf de skills vendored

Forma ICM: **Factory shelf** — referencia estable, sin estado por corrida.
Cada skill es un subdirectorio autocontenido con su `SKILL.md`.

## Inputs

- Reference (every run): el catálogo de skills del harness
  (`src/tlamati/memory/skills.py`; smoke: `tlamati --skills-dir examples/skills`).

No cargar: el contenido completo de cada skill hasta que una tarea lo pida
(`skill_view` hace la carga bajo demanda).

## Process

1. Vendear VERBATIM: copiar el skill sin su `.git`, con su `LICENSE` adentro.
2. Registrar la atribución en `NOTICE.md` (raíz).
3. No editar el contenido vendored: los fixes van upstream o se documenta
   la desviación en un `CONTEXT.md` del propio skill.

## Outputs

- Un directorio por skill: `SKILL.md` + `references/` `assets/` `scripts/`
  según el skill (el parser conserva frontmatter extra, p.ej. `license:`,
  en `fm_extra`).

## Check

- El catálogo lista el skill con sus linked files (smoke del paso 1 de ICM).
- `NOTICE.md` tiene la entrada correspondiente.
- Licencia del repo (BSL 1.1) no se contamina: `NOTICE.md` documenta cada
  licencia externa (MIT de icm-architect).
