"""Memory tools (C2): `memory` (batch add/replace/remove) + `search_memory`.

Footprint rule respected: ONE new core tool (`memory`) with an operations
array — the exact shape the founder already knows from hermes. `search_memory`
is a tokenized scan over entries (memory is tiny by design — hard caps; no
embeddings, no index).

F3 (dogfood 10-dic sesión-4e75c802 — medido): la búsqueda era substring
exacta de la frase completa: queries reales como 's34 CERRADA', 'BUG #5 purga
nivel', 'T164 set_properties' devolvieron NADA aunque la entrada existía
(recetas pagadas irrecuperables → el agente re-diagnostica). Ahora: AND de
tokens case-insensitive (la frase se parte por whitespace; cada token debe
aparecer en la entrada), con ranking por proporción de tokens cubiertos y el
substring de la frase completa como bonus de precisión. El recall sube sin
embeddings.

search_memory output is microcompact-whitelisted (GUIA C3/C2 destilada, donor:
CC keeps search_memory re-fetchable): its results can be cleared from context
because the tool can always re-read them from disk.

Permission: memory writes are `auto` — they only touch the local memory dir,
never egress (B4 policy: no untrusted, no escalation needed).
"""

from __future__ import annotations

import contextlib
from typing import Any

from tlamati.memory.store import MemoryError, MemoryStore
from tlamati.tools.registry import Tool

MEMORY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "target": {
            "type": "string",
            "enum": ["memory", "user", "sticky"],
            "description": (
                "'memory' = notas del proyecto/agente; 'user' = perfil del "
                "usuario; 'sticky' = hechos RESUELTOS/CERRADOS que sobreviven "
                "toda compactación (escribe aquí cada deuda cerrada con su "
                "evidencia, en el mismo turno del cierre)"
            ),
        },
        "operations": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["add", "replace", "remove"]},
                    "content": {
                        "type": "string",
                        "description": "texto de la entrada (add/replace)",
                    },
                    "old_text": {
                        "type": "string",
                        "description": "subcadena ÚNICA que identifica la entrada (replace/remove)",
                    },
                },
                "required": ["action"],
            },
            "description": "cambios atómicos: se validan todos y se escribe una sola vez",
        },
    },
    "required": ["target", "operations"],
}

SEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": (
                "términos a buscar (case-insensitive; la frase se parte por "
                "espacios y TODOS sus tokens deben estar en la entrada)"
            ),
        },
        "target": {
            "type": "string",
            "enum": ["memory", "user", "sticky", "all"],
            "description": "dónde buscar (default: all = memory + user + sticky)",
        },
    },
    "required": ["query"],
}


def _entry_score(query: str, entry: str) -> float:
    """F3: score de relevancia. AND de tokens (frase partida por whitespace)
    + bonus si la frase completa aparece literal (precisión). Devuelve 0 si
    algún token no está (hard AND: el recall viene de tokenizar, no de
    relajar el match)."""
    low_entry = entry.lower()
    if query in low_entry:
        return 2.0  # substring literal: máxima precisión
    tokens = query.split()
    if not tokens:
        return 0.0
    hits = sum(1 for t in tokens if t in low_entry)
    if hits < len(tokens):
        return 0.0  # hard AND
    return hits / len(tokens)  # 1.0 = todos los tokens presentes


def make_memory_tools(store: MemoryStore) -> list[Tool]:
    async def memory_run(args: dict[str, Any]) -> str:
        target = str(args.get("target", ""))
        ops_raw = args.get("operations") or []
        operations = [
            {str(k): str(v) for k, v in op.items()} for op in ops_raw if isinstance(op, dict)
        ]
        try:
            stats = store.apply_batch(target, operations)
        except MemoryError as e:
            mf_hint = ""
            with contextlib.suppress(MemoryError):
                mf_hint = f" Estado actual: {store.load(target).stats.human()}."
            return f"ERROR: {e}.{mf_hint} El archivo NO fue modificado."
        return f"OK {target}: {stats.human()}."

    async def search_memory_run(args: dict[str, Any]) -> str:
        query = str(args.get("query", "")).lower().strip()
        target = str(args.get("target", "all"))
        if not query:
            return "ERROR: query vacío"
        targets = ("memory", "user", "sticky") if target == "all" else (target,)
        # F3: score por entrada, ranking descendente, corte en 20. El
        # substring literal (score 2.0) gana al AND de tokens (≤1.0).
        scored: list[tuple[float, str, str]] = []
        for t in targets:
            try:
                mf = store.load(t)
            except MemoryError as e:
                return f"ERROR: {e}"
            for entry in mf.entries:
                score = _entry_score(query, entry)
                if score > 0:
                    scored.append((score, t, entry))
        if not scored:
            tokens = query.split()
            hint = (
                " Prueba con menos tokens o un término más corto: la búsqueda "
                "exige que TODOS los términos aparezcan en la entrada."
                if len(tokens) > 1
                else ""
            )
            return f"(sin coincidencias para {query!r}){hint}"
        scored.sort(key=lambda x: x[0], reverse=True)
        return "\n---\n".join(f"[{t}] {entry}" for _score, t, entry in scored[:20])

    return [
        Tool(
            name="memory",
            description=(
                "Guardar hechos durables (preferencias del usuario, decisiones, "
                "estado del proyecto) en MEMORY.md/USER.md con límites duros. "
                "Batch atómico: add/replace/remove en una sola llamada; si el "
                "archivo se llena, consolida (replace/remove) en el mismo batch."
            ),
            input_schema=MEMORY_SCHEMA,
            run=memory_run,
        ),
        Tool(
            name="search_memory",
            description=(
                "Buscar subcadena en la memoria durable (memory + user). "
                "Resultado re-obtenible: la compactación puede limpiarlo sin pérdida."
            ),
            input_schema=SEARCH_SCHEMA,
            run=search_memory_run,
        ),
    ]
