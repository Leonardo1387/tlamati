"""C7 — Skill authoring: the closing-the-loop tools.

Motivation (dogfood audit, 08-dic): the harness could READ skills (C3:
skill_view/skill_list) but had no way to PERSIST one. Two weeks of closing-
ritual prompts produced CLASE_*.md prose and confabulated "skill saved"
claims because the write path simply did not exist. This module is the
missing kilometer: session -> distilled skill -> library, in one tool call.

Three tools (footprint rule honored: skill_* namespace kept intact):

- ``skill_manage``  create | patch | edit | delete on SKILL.md files
- ``skill_write_file``  linked files (references/ templates/ scripts/ assets/)
- ``skill_remove_file``  one linked file

Write target is the USER library (``~/.local/share/tlamati/skills``) resolved
from the first root that either exists or can be created — never the project
dir, never the hermes fallback (that root is read-compatible on purpose;
writing there would silently fork two libraries).

Safety contract:
- names: [a-z0-9_-]{1,64}, never dot-prefixed (dot-dirs are skipped by the
  catalog scanner, so a dot-skill is an invisible skill = dishonest);
- every write runs through the SAME parse_skill() the loader uses: an invalid
  frontmatter write is rejected BEFORE landing (no broken files in the library);
- the library rescan happens right after the write: success return means the
  skill is (or is not) visible in the catalog — no self-congratulation gap.
  (dogfood rule: verify after write, report what the disk says);
- path-escape guard on file_path (same as skill_view) and on name.

Cache rule (research/03): the distillation rule below is ONE line appended to
the SKILLS prompt block, identical for every session — the prefix stays
byte-stable within a run. It is injected ONLY when the write tools are wired
(i.e. not in --read-only-ish paths that skip skills), and it must state where
skills go so the model never promises to write to a vendored dir.
"""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path
from typing import Any

import yaml

from tlamati.memory.skills import SkillLibrary, parse_skill
from tlamati.tools.registry import Tool

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_LINKED_SUBDIRS = ("references", "templates", "scripts", "assets")
MAX_SKILL_CHARS = 100_000  # same honest ceiling as the read spout

# One-line rule appended to the # SKILLS block (cache-safe: static per run).
SKILL_DISTILL_RULE = (
    "\n\n# REGLA DE DESTILADO (C7)\n"
    "Cuando una sesión te costó (errores, diagnósticos, trabajo no obvio): "
    "ANTES de decir TERMINADO, destila la lección con skill_manage(action=create "
    "o patch) a la librería de usuario, y reporta la ruta exacta que devolvió la "
    "tool. Si no hay nada reutilizable, di en una línea por qué no. "
    "NUNCA afirmes 'skill guardada' sin el resultado exitoso de la tool.\n"
    "Skills se escriben SOLO en la librería de usuario (~/.local/share/tlamati/"
    "skills), nunca en vendor/ ni examples/."
)


def user_skill_root(roots: list[Path]) -> Path:
    """Pick the writable user root from default_skill_roots() order.

    Roots come as [project, user, *extra, hermes]. The user root is position
    1 by construction; fall back to it anyway so a weird call site can never
    make the tool write into the project dir."""
    for r in roots:
        # position 1 == ~/.local/share/tlamati/skills by construction
        if r.parent.name == "share" and r.parent.parent.name == ".local":
            return r
    if len(roots) > 1:
        return roots[1]
    return Path.home() / ".local" / "share" / "tlamati" / "skills"


def _render(
    name: str,
    description: str,
    category: str,
    body: str,
    provenance: dict[str, Any] | None = None,
    status: str = "",
    fm_extra: dict[str, Any] | None = None,
) -> str:
    """SKILL.md with hermes-compatible frontmatter (name + description;
    extra keys are preserved by the loader, we emit only the two canonical)."""
    fm: dict[str, Any] = {"name": name, "description": description}
    if fm_extra:
        for k, v in fm_extra.items():
            fm.setdefault(k, v)
    if status:
        fm["status"] = status
    if provenance:
        fm["provenance"] = provenance
    head = f"---\n{yaml.safe_dump(fm, sort_keys=False, width=10_000).strip()}\n---\n\n"
    body = body.strip("\n")
    return head + (body + "\n" if body else "")


def _check_parse(tmp_path: Path, expect_name: str) -> str | None:
    sk = parse_skill(tmp_path)
    if sk is None:
        return (
            "ERROR: frontmatter inválido (YAML roto o name/description ausentes) — no se escribió"
        )
    if sk.name != expect_name:
        return f"ERROR: nombre en frontmatter ({sk.name!r}) != name argument ({expect_name!r})"
    return None


def _guard_name(name: str) -> str | None:
    if not _NAME_RE.match(name):
        return (
            "ERROR: nombre inválido — minúsculas, dígitos, guiones/bajos, "
            "1-64 chars, sin punto inicial ni '/'"
        )
    return None


def _skill_dir(user_root: Path, category: str, name: str) -> Path:
    d = user_root / category / name if category else user_root / name
    return d


def _guard_rel(rel_path: str) -> str | None:
    p = Path(rel_path)
    if p.is_absolute() or ".." in p.parts:
        return "ERROR: file_path debe ser relativo y dentro del skill"
    if not p.parts or p.parts[0] not in _LINKED_SUBDIRS:
        return f"ERROR: file_path debe empezar por {'/'.join(_LINKED_SUBDIRS)}/"
    return None


def _stamp_touched(skill_md: Path, session_id: str, status: str | None = None) -> None:
    """Append session_id to provenance.touched_by, frontmatter only.

    ``status`` (Pieza A): si no es None, reescribe el campo status del
    frontmatter en la misma pasada ("" lo elimina).

    Best-effort by design: the body was already written+validated; losing the
    stamp must never turn a successful patch into a failed write. On any
    frontmatter trouble the file is left exactly as the patch wrote it."""
    try:
        text = skill_md.read_text(encoding="utf-8")
        m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.DOTALL)
        if m is None:
            return
        fm = yaml.safe_load(m.group(1))
        if not isinstance(fm, dict):
            return
        _raw = fm.get("provenance")
        prov = dict(_raw) if isinstance(_raw, dict) else {}
        tb = list(prov.get("touched_by") or [])
        if not tb:
            base = str(prov.get("source_session") or "")
            if base and base != session_id:
                tb = [base]
        if session_id not in tb:
            tb = [*tb, session_id][-5:]
        prov["touched_by"] = tb
        prov.setdefault("source_session", session_id)
        fm["provenance"] = prov
        if status is not None:
            if status:
                fm["status"] = status
            else:
                fm.pop("status", None)
        new_fm = yaml.safe_dump(fm, sort_keys=False, width=10_000).strip()
        skill_md.write_text(f"---\n{new_fm}\n---\n" + text[m.end() :], encoding="utf-8")
    except (OSError, yaml.YAMLError):
        return


def _apply_status(skill_md: Path, status: str | None) -> None:
    """Pieza A: reescribe SOLO el campo status del frontmatter (best-effort).
    None = no tocar; "" = eliminar (verificada); cualquier otro valor se escribe."""
    if status is None:
        return
    try:
        text = skill_md.read_text(encoding="utf-8")
        m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.DOTALL)
        if m is None:
            return
        fm = yaml.safe_load(m.group(1))
        if not isinstance(fm, dict):
            return
        if status:
            fm["status"] = status
        else:
            fm.pop("status", None)
        new_fm = yaml.safe_dump(fm, sort_keys=False, width=10_000).strip()
        skill_md.write_text(f"---\n{new_fm}\n---\n" + text[m.end() :], encoding="utf-8")
    except (OSError, yaml.YAMLError):
        return


def make_skill_authoring_tools(
    library: SkillLibrary, user_root: Path, ctx: dict[str, Any] | None = None
) -> list[Tool]:
    """Write tools bound to a loaded SkillLibrary (for collision checks and
    post-write rescan) and the resolved user root (single write target).

    ``ctx`` (C7+): {"session_id", "cwd"} from the caller — stamps every
    create/patch with provenance so the skill links to its session trace in
    sessions.db / audit.db (the "ships with the audit trail" claim, made
    true). Patch preserves existing provenance and appends the touching
    session under ``touched_by`` (max 5, oldest dropped)."""
    ctx = dict(ctx or {})
    session_id = str(ctx.get("session_id") or "")
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")

    async def skill_manage_run(args: dict[str, Any]) -> str:
        action = str(args.get("action", "")).strip()
        name = str(args.get("name", "")).strip()
        category = str(args.get("category", "")).strip().strip("/")

        if action not in ("create", "patch", "edit", "delete"):
            return f"ERROR: action {action!r} no vale — usa create|patch|edit|delete"
        if err := _guard_name(name):
            return err
        if category and any(not _NAME_RE.match(seg) for seg in category.split("/")):
            return "ERROR: category inválida — segmentos minúsculos con guiones/bajos"

        d = _skill_dir(user_root, category, name)
        if not str(d.resolve()).startswith(str(user_root.resolve())):
            return "ERROR: ruta resuelta fuera de la librería de usuario"
        existing = library.get(name)
        # Bug real dogfooding 12-dic (mismo que skill_write_file): una skill
        # con category vive en user_root/<cat>/<name>; con category="" la
        # búsqueda pelada caía en user_root/<name> (inexistente) y devolvía
        # "raíz de solo-lectura" FALSA. Resolver desde la ubicación real.
        if (
            action != "create"
            and existing is not None
            and existing.path.is_file()
            and str(existing.path.parent.resolve()).startswith(str(user_root.resolve()))
        ):
            d = existing.path.parent
        sk_md = d / "SKILL.md"

        # ---- create ----
        if action == "create":
            # Catch-22 dogfood 10-dic: si la skill vive en una raíz read-only
            # (hermes/extra/project), patch/edit la rechazan con "créala con
            # create"... y create la rechazaba con "ya existe" (el catálogo ve
            # TODAS las raíces). Skill eternamente ineditable. Fix: colisión
            # REAL es solo en la user root; si existe en otra raíz, create la
            # PROMUEVE — la copia nueva cae en la user root y la sombrea
            # (first-root-wins del catálogo). No destructivo: la original
            # queda intacta para otros consumidores (ej. el arnés hermes).
            existing_in_user_root = existing is not None and str(
                existing.path.parent.resolve()
            ).startswith(str(user_root.resolve()))
            if existing_in_user_root or sk_md.is_file():
                where = f"{existing.path}" if existing else sk_md
                return (
                    f"ERROR: skill {name!r} ya existe ({where}). "
                    "Usa action=edit para reescribirla o action=patch para tocar una parte."
                )
            desc = str(args.get("description", "")).strip()
            body = str(args.get("content", ""))
            if not desc:
                return "ERROR: create requiere description (qué hace y cuándo usarla)"
            if not body.strip():
                return "ERROR: create requiere content (el cuerpo markdown de la skill)"
            prov: dict[str, Any] = {
                "source_session": session_id,
                "created_by": "session-distill",
                "cwd": str(ctx.get("cwd") or ""),
                "created_at": stamp,
            }
            text = _render(
                name,
                desc,
                category,
                body,
                provenance={k: v for k, v in prov.items() if v},
                # Pieza A (09-dic): TODA skill destilada de un auto-reporte es
                # no-verificada por construcción. KISS: nacen todas unverified;
                # la validación humana (verified: true) las PROMUEVE.
                status="unverified",
            )
            d.mkdir(parents=True, exist_ok=False)
            tmp = d / "SKILL.md"
            try:
                tmp.write_text(text, encoding="utf-8")
            except OSError as e:
                return f"ERROR: no se pudo escribir: {e}"
            if (perr := _check_parse(tmp, name)) is not None:
                tmp.unlink(missing_ok=True)
                return perr
            library.rescan()
            visible = library.get(name) is not None
            return f"OK: skill {name!r} creada en {tmp} — visible en catálogo: {visible}"

        # ---- edit / patch need an existing skill IN THE USER ROOT ----
        # (a skill visible via hermes/project fallback is READ-only here:
        # writing to those roots would fork libraries — honest refusal.)
        if not sk_md.is_file():
            if existing is not None:
                return (
                    f"ERROR: skill {name!r} vive en {existing.path.parent} (raíz de "
                    "solo-lectura). Para editarla, créala en la librería de usuario "
                    "con action=create y content= (copia editada)."
                )
            return (
                f"ERROR: skill {name!r} no existe en la librería de usuario. "
                "Con action=create la creo."
            )

        if action == "edit":
            body = str(args.get("content", ""))
            if not body.strip():
                return "ERROR: edit requiere content (reemplazo completo del body)"
            desc = str(args.get("description", "")).strip()
            old = sk_md.read_text(encoding="utf-8")
            cur = parse_skill(sk_md)
            desc = desc or (cur.description if cur else "")
            if not desc:
                return "ERROR: no hay description (ni argumento ni frontmatter válido)"
            prov = dict(cur.provenance) if cur and cur.provenance else {}
            if session_id:
                tb = list(prov.get("touched_by") or [])
                if not tb and prov.get("source_session") and prov["source_session"] != session_id:
                    tb = [prov["source_session"]]
                if session_id not in tb:
                    tb = [*tb, session_id][-5:]
                prov["touched_by"] = tb
                prov.setdefault("source_session", session_id)
                prov.setdefault("created_at", stamp)
            verified = bool(args.get("verified"))
            text = _render(
                name,
                desc,
                category,
                body,
                provenance=prov or None,
                status=("" if verified else (cur.status if cur else "")),
                fm_extra=(cur.fm_extra if cur and cur.fm_extra else None),
            )
            try:
                sk_md.write_text(text, encoding="utf-8")
            except OSError as e:
                return f"ERROR: {e}"
            if (perr := _check_parse(sk_md, name)) is not None:
                sk_md.write_text(old, encoding="utf-8")
                return f"{perr} (archivo restaurado)"
            library.rescan()
            return f"OK: skill {name!r} reescrita ({len(body)} chars) en {sk_md}"

        if action == "patch":
            old_string = str(args.get("old_string", ""))
            new_string = str(args.get("new_string", ""))
            if not old_string:
                return "ERROR: patch requiere old_string (fragmento exacto a reemplazar)"
            text = sk_md.read_text(encoding="utf-8")
            n = text.count(old_string)
            if n == 0:
                return (
                    "ERROR: old_string no aparece en SKILL.md — lee la skill con skill_view primero"
                )
            if n > 1 and not args.get("replace_all"):
                return (
                    f"ERROR: old_string aparece {n} veces — "
                    "dalo más contexto o usa replace_all=true"
                )
            cnt = -1 if args.get("replace_all") else 1
            text = text.replace(old_string, new_string, cnt)
            if len(text) > MAX_SKILL_CHARS:
                return "ERROR: el patch deja el archivo sobre el límite de tamaño"
            sk_md.write_text(text, encoding="utf-8")
            if (perr := _check_parse(sk_md, name)) is not None:
                return f"{perr} (aviso: el frontmatter quedó roto tras el patch)"
            if session_id:
                _stamp_touched(sk_md, session_id)
            # Pieza A: verified: true tras evidencia real PROMUEVE a verificada;
            # sin verified, el patch deja el status intacto (unverified sigue).
            if bool(args.get("verified")):
                _apply_status(sk_md, "")
            library.rescan()
            modo = "todos" if args.get("replace_all") else "1"
            return f"OK: skill {name!r} parcheada ({modo} reemplazo) en {sk_md}"

        # ---- delete ----
        if not d.is_dir():
            return f"ERROR: directorio {d} no existe"
        shutil.rmtree(d)
        library.rescan()
        gone = library.get(name) is None
        return f"OK: skill {name!r} eliminada de {d} — removida del catálogo: {gone}"

    async def skill_write_file_run(args: dict[str, Any]) -> str:
        name = str(args.get("name", "")).strip()
        file_path = str(args.get("file_path", "")).strip()
        content = str(args.get("file_content", ""))
        if err := _guard_name(name):
            return err
        if err := _guard_rel(file_path):
            return err
        if len(content) > MAX_SKILL_CHARS:
            return f"ERROR: contenido de {len(content)} chars sobre el límite"
        existing = library.get(name)
        # Bug real dogfooding 12-dic: una skill con category ("creative/sk")
        # vive en user_root/<category>/<name>, NO en user_root/<name>. La
        # búsqueda pelada daba "raíz de solo-lectura" FALSA para skills que
        # SÍ están en la librería de usuario. Resolver primero desde la
        # ubicación real de la skill y validar que esté dentro de user_root.
        if existing is not None and existing.path.is_file():
            base = existing.path.parent
            if not str(base.resolve()).startswith(str(user_root.resolve())):
                return (
                    f"ERROR: skill {name!r} vive en {base} "
                    "(raíz de solo-lectura); los linked files solo se escriben "
                    "en la librería de usuario"
                )
        else:
            base = _skill_dir(user_root, "", name)
        if not (base / "SKILL.md").is_file():
            if existing is not None:
                return (
                    f"ERROR: skill {name!r} vive en {existing.path.parent} "
                    "(raíz de solo-lectura); los linked files solo se escriben "
                    "en la librería de usuario"
                )
            return (
                f"ERROR: skill {name!r} no existe — créala primero con "
                "skill_manage(action=create) y luego escribe sus archivos"
            )
        target = (base / Path(file_path)).resolve()
        if not str(target).startswith(str(base.resolve())):
            return "ERROR: ruta resuelta fuera del directorio del skill"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        library.rescan()
        return f"OK: {file_path} escrito en {target} ({len(content)} chars)"

    async def skill_remove_file_run(args: dict[str, Any]) -> str:
        name = str(args.get("name", "")).strip()
        file_path = str(args.get("file_path", "")).strip()
        if err := _guard_name(name):
            return err
        if err := _guard_rel(file_path):
            return err
        existing = library.get(name)
        if existing is None:
            return f"ERROR: skill {name!r} no existe"
        target = (existing.dir / Path(file_path)).resolve()
        if not str(target).startswith(str(existing.dir.resolve())):
            return "ERROR: ruta resuelta fuera del directorio del skill"
        if not target.is_file():
            return f"ERROR: {file_path} no existe en {name}"
        target.unlink()
        return f"OK: {file_path} eliminado de {name}"

    return [
        Tool(
            name="skill_manage",
            description=(
                "Crear (create), reescribir (edit), parchear (patch) o borrar "
                "(delete) una skill en la librería de usuario. create: name + "
                "description + content (markdown con pasos probados, comandos "
                "exactos y trampas). patch: old_string/new_string. Usa create "
                "al cerrar una sesión que produjo conocimiento reutilizable."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "action": {"enum": ["create", "patch", "edit", "delete"]},
                    "name": {"type": "string", "description": "id kebab/snake de la skill"},
                    "category": {
                        "type": "string",
                        "description": "subdir opcional de agrupación (ej. blender)",
                    },
                    "description": {"type": "string"},
                    "content": {"type": "string", "description": "cuerpo markdown (create/edit)"},
                    "old_string": {"type": "string", "description": "patch: texto exacto a buscar"},
                    "new_string": {"type": "string", "description": "patch: reemplazo"},
                    "replace_all": {"type": "boolean"},
                    "verified": {
                        "type": "boolean",
                        "description": (
                            "patch/edit: pasar true SOLO tras verificación real en el "
                            "dominio (motor, output medido) o validación humana — "
                            "promueve una skill unverified a verificada"
                        ),
                    },
                },
                "required": ["action", "name"],
            },
            run=skill_manage_run,
        ),
        Tool(
            name="skill_write_file",
            description=(
                "Escribir un archivo vinculado de una skill existente: "
                "file_path debe empezar por references/ templates/ scripts/ o assets/."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "file_path": {"type": "string"},
                    "file_content": {"type": "string"},
                },
                "required": ["name", "file_path", "file_content"],
            },
            run=skill_write_file_run,
        ),
        Tool(
            name="skill_remove_file",
            description=(
                "Eliminar un archivo vinculado (references/… templates/… "
                "scripts/… assets/…) de una skill."
            ),
            input_schema={
                "type": "object",
                "properties": {"name": {"type": "string"}, "file_path": {"type": "string"}},
                "required": ["name", "file_path"],
            },
            run=skill_remove_file_run,
        ),
    ]
