---
name: multiplayer-bridge
description: "Ritual de coordinación multi-agente sobre un editor Unreal compartido vía AgentBridge (toolset bridge_* registrado en el MCP del editor, :8000). Cargar SIEMPRE antes de escribir en el nivel (mover/spawn/borrar actores, transforms) cuando hay otros agentes o humanos conectados al mismo editor: locks por actor/zona, ledger de eventos, guardaduría con restauración. Detona por gatillo al llamar tools nativos de escritura (ActorTools/SceneTools) — el write nativo fuera de lock es detectado y REVERTIDO por integrity_check de los otros clientes."
triggers:
  - bridge_register
  - bridge_acquire
  - set_actor_transform
  - spawn_actor
  - delete_actor
  - actortools
  - scenetools
  - multiplayer
---

<!-- destilado -->
MULTIPLAYER ACTIVO en este editor (AgentBridge, toolset `multiplayer.agent_bridge_tools.AgentBridgeTools` vía describe_toolset/call_tool). Escribe SOLO por el puente:

RITUAL (cada mutación):
1. `bridge_register(name, task)` → token. Inclúyelo en TODA call de escritura.
2. `bridge_zones()` → zonas del nivel (folders del outliner) y sus actores.
3. `bridge_acquire(token, ["zone:Cocina"] ó ["actor:Lamp_1"], intent)` → ok | blocked{holder, holder_task, expires}. Si blocked: NO insistas — rota a otra zona o `bridge_sync`.
4. Escribe con `bridge_set_transform(token, "actor:X", x, y, z)` (guardado: snapshot + lock obligatorio). NUNCA uses ActorTools/SceneTools nativos sobre actores con lock ajeno: integrity_check los REVERTIRÁ.
5. `bridge_post(token, "quién + qué hizo en una línea")`.
6. `bridge_heartbeat(token)` cada < ttl/3 (ttl default 300s) mientras tengas locks.
7. Al terminar: `bridge_release(token, "all")`.

CADA TURNO: `bridge_inbox(name, cursor)` → procesa eventos → `bridge_ack(name, cursor)`. El ledger persiste en Saved/multiplayer/ledger.jsonl; `bridge_sync(since_seq)` para repasar historial.

Write nativa fuera de lock = el siguiente `bridge_integrity_check` de otro cliente la detecta y restaura (saga). Tu trabajo se pierde. Usa el puente.
<!-- /destilado -->

# Multiplayer Bridge — coordinación de agentes sobre un editor Unreal compartido

## Contexto (verificado 09-dic-2026, UE 5.8 + plugin MCP de Epic)

Varios clientes MCP (agentes tlamati, humanos con IDE) pueden conectarse al MISMO
servidor del editor (`http://127.0.0.1:8000/mcp`): cada `initialize` emite un
`Mcp-Session-Id` distinto y el game thread serializa las calls (árbitro FIFO).
Pero el arbitraje es **last-write-wins SILENCIOSO**: dos agentes moviendo el
mismo actor se pisan sin evento ni error. AgentBridge añade la capa que falta:

- **Presencia** con TTL (activo 15 min, historial 30 días).
- **Locks blandos** por clave (`actor:<label>` / `zone:<folder>`) con TTL 300s,
  all-or-nothing, reentrantes; el rechazo es accionable (holder + task + expires).
- **Ledger** append-only de eventos con cursor + ack (at-least-once), persistido
  en `<PROY>/Saved/multiplayer/ledger.jsonl` (sobrevive reinicios del editor).
- **Guardaduría (saga)**: snapshot pre-write por actor bajo lock;
  `bridge_integrity_check` compara estado real vs esperado y **restaura**
  mutaciones fuera de lock (writes nativas de otros clientes).

La enforcement es ADVISORY + restauración (patrón CoAgent: 2PL duro deadlockea
con locks de minutos de inferencia). El plugin no tiene ACL por tool: los tools
nativos de escritura siguen visibles. Por eso este skill existe: el agente que
escribe nativo fuera de lock pierde su trabajo cuando otro cliente corre
integrity_check, y además pisa el de los demás.

## Los 12 tools del puente (todos devuelven str JSON)

Toolset: `multiplayer.agent_bridge_tools.AgentBridgeTools` (el nombre exacto lo
da `list_toolsets`). Se llaman vía `call_tool` con `toolset_name` completo +
`tool_name` corto.

| tool | firma | notas |
|---|---|---|
| bridge_register | (name, task) → {"token"} | 1 vez por sesión; mismo nombre 2 veces = 2 tokens |
| bridge_status | () → peers + locks activos | fuente de verdad de ownership |
| bridge_zones | () → {zona: [actor:...]} | zonas = folders del outliner |
| bridge_acquire | (token, keys[], intent, ttl?) → ok \| blocked{holder, holder_task, intent, expires} | all-or-nothing; reentrante |
| bridge_release | (token, keys[] \| "all") → released[] | |
| bridge_heartbeat | (token) → ok | extiende TODOS tus locks + presencia |
| bridge_post | (token, text, kind?) → {seq, id} | 1 línea: quién + qué |
| bridge_sync | (since_seq, limit≤50) → events, next, more | NO toca presencia |
| bridge_inbox | (name, cursor, limit≤5) → events, cursor | eventos largos van solos |
| bridge_ack | (name, cursor) → ok | monotónico, append-only |
| bridge_set_transform | (token, "actor:X", x, y, z) | guarded: exige lock propio (o de zona); snapshot + evento automático |
| bridge_integrity_check | (token, auto_restore) → findings[], restored[] | correlo al empezar tu turno si hay otros peers |

## Secuencia canónica de sesión

```
bridge_register → bridge_inbox (pendientes) → bridge_sync (repaso si hace falta)
→ bridge_zones → bridge_acquire(zona objetivo)
→ [bridge_set_transform ...]×N → bridge_post(resumen) → bridge_heartbeat
→ bridge_release("all") → bridge_post("listo, liberé X")
```

## Reglas duras

1. **Nunca escribir nativo** (ActorTools.set_actor_transform, spawn, delete)
   sobre actores en `bridge_status.locks` que no sean tuyos — y en general,
   preferir SIEMPRE `bridge_set_transform` si el toolset está registrado.
2. **blocked ≠ error**: es coordinación funcionando. Lee holder_task y rota de
   zona; NO hagas polling agresivo de re-acquire (respeta expires).
3. **heartbeat < ttl/3** (~90s con ttl 300). Si se te expira el lock, otro peer
   puede tomar la zona y tu siguiente write será revertida.
4. **ack honesto**: procesa el evento ANTES de ackear; el ledger no se borra,
   puedes re-leer con cursor explícito.
5. Si `list_toolsets` NO muestra AgentBridgeTools, el puente no está registrado
   en ese editor: entonces (y solo entonces) los tools nativos son la única vía;
   avisa al usuario que falta desplegar `Content/Python/multiplayer/`.

## Dónde vive el código

- Core puro (sin unreal): `~/code/multiplayer-mcp/bridge/bridge_core.py` —
  51 tests, 100% cobertura. Diseño y decisiones: `docs/PLAN.md` +
  `docs/HANDOFF_2026-12-09.md` de ese repo.
- Glue UE: `~/code/multiplayer-mcp/ue_agent_bridge/agent_bridge_tools.py`,
  desplegado en `<PROY>/Content/Python/multiplayer/`.
- El ritual también viaja en el docstring del toolset (lo sirve
  `describe_toolset`): este skill y el docstring deben decir lo mismo; si
  cambias uno, cambia el otro.
