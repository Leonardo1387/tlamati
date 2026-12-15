# CHANGELOG

Formato: secciones por release; lo no liberado vive en "Unreleased".
Los cambios que rompen la superficie estable (STABILITY.md) se etiquetan
`BREAKING` y siguen la regla de deprecation documentada allí.

## Unreleased

### Agregado

- **MODO HANDOFF-RESET (s24, 14-dic, default ON)** — el flujo de compactación
  pedido por el fundador: (1) trigger `max(input_tokens REAL del provider,
  estimate tiktoken local) >= compaction.handoff_at_ratio (default 0.80) ×
  ventana`; (2) el loop inyecta un AVISO (user message en frontera de turno,
  prefijo sagrado intacto) con la ruta exacta
  `<handoff_dir>/HANDOFF-AUTO-<ts>.md` (default `<cwd>/handoffs`); (3) el MISMO
  modelo escribe el handoff; (4) en la siguiente frontera, SOLO si el archivo
  existe con texto, `Compactor.compact_to_handoff` deja prefijo + marker
  `[SESIÓN COMPACTADA A CERO]` con el contenido LITERAL inline + el turno
  escritor (frontera limpia); el rango descartado se vuelca a dump. Sin
  archivo NO se descarta nada. El camino viejo (ancla/resumidor) queda como
  red SOLO en `exceeded` duro (95%); `compaction.handoff_reset: false` lo
  restaura como camino principal. Cierra las 2 causas raíz de "la
  compactación se apaga sola": merge de config multi-archivo (`_deep_merge`,
  un tlamati.yaml de proyecto ya no eclipsa el del home) y calibración
  provider-vs-estimate. Tests: `tests/test_handoff_reset.py` (9).
  Verificador: `python3 -I scripts/check_compaction_ancla.py --cwd <proyecto>`.

- **Opción h (handoff) en el muro de turnos + skill builtin `handoff` (s28,
  cherry-pick de b17e7ee)** — el muro ahora ofrece handoff MANUAL bajo
  demanda (centinela `HANDOFF_REQUEST=-2`: inyecta la solicitud al final del
  turno, evento `turn_limit_handoff`, re-bloque con margen de 12 turnos). El
  agente nunca cierra la sesión: entrega la ruta del handoff y decide el
  humano. Nueva raíz de skills builtin (`src/tlamati/skills/`, ALWAYS-LAST:
  proyecto/usuario/extra/hermes ganan) con la skill genérica `handoff`
  (reglas + plantilla de 7 secciones). Complementa el modo handoff-reset
  (muro de TURNOS vs trigger de TOKENS). Tests:
  `tests/test_handoff_wall_s28.py` (9).

### Cambiado

- **Kill-switch de compactación (13-dic)** — `compaction.enabled` default
  False en el resolver (el dataclass queda True por compat de tests) y
  `compaction.checkpoint_turns` default 0 (handoffs forzados por bloque de
  turnos APAGADOS; la entrada s27 de abajo describe el diseño original con
  90, ya no el default vigente). Reactivable por config.

- **Handoff en vida + cuasi-stall con evidencia (s27, auditoría dogfooding
  30-nov)** — medición: s26 compactó 291 mensajes (seq 128→400) en 821
  caracteres y el fundador percibía "se pierde". (a) `SUMMARY_SYSTEM` ya NO
  viaja huérfano: `ModelSummarizer.summarize` lo antepone al transcript con
  contrato de 6 secciones (objetivo/estado/datos duros literales/hipótesis
  refutadas/reglas del usuario/siguiente acción, piso 300-500 palabras).
  (b) `compaction.checkpoint_turns` (diseño original 90; default VIGENTE 0
  por el kill-switch del 13-dic, 0=off): el loop fuerza un
  resumen-handoff cada bloque de N turnos AUNQUE el presupuesto siga en "ok"
  — una vez por bloque, compartido headless/TUI vía `resolve_checkpoint_turns`.
  (c) El detector cuasi-stall ahora guarda (firma_args, fingerprint_sha256 del
  resultado): repite SOLO si comando cuasi-idéntico Y salida cuasi-idéntica
  (dígitos/whitespace normalizados). Los 4 falsos positivos de s26 (re-runs
  de pipeline con lote nuevo) ya no apilan; el bucle real (mismo comando,
  mismo error) sigue cayendo. (d) Las meta-tools MCP (`call_tool`,
  `describe_toolset`, `list_toolsets`) llevan la regla de nombres cualificados
  en su OWN description — viaja con los schemas, sobrevive la compactación
  (los 9 errores MCP medidos eran todos adivinar toolset_name).
  Tests: `tests/test_s27_handoff_quasi.py` (8).

- **Muro: auto-continuar + compactación a 95k (s23)** — (a) el modal del
  muro de turnos ahora corre un TIMER de 180s: sin respuesta se decide
  CONTINUAR (fundador ausente = no cerrar), y "seguir" quita el tope
  DENTRO de la corrida (`turn_limit_unbounded`) — ya NO frena cada 30.
  Escape/cerrar sigue siendo cierre explícito. (b) Resumen de contexto con
  disparador ABSOLUTO `compaction.summary_at_tokens` (default 95_000): el
  ratio 80/95% llegaba tarde (95k en ventana 128k es 74% = "ok", nunca
  compactaba). (c) El TUI ya no hardcodea 128k: `provider.context_window`
  en tlamati.yaml gobierna budget en ambas caras (pitfall #5: resolutores
  `resolve_context_window`/`resolve_summary_trigger` compartidos).

### Agregado

- **Muro de turnos interactivo (T3)** — default `max_turns` 60→90 (loop,
  CLI, TUI, config). Al topar el muro el loop emite el evento nuevo
  `turn_limit_reached` {turns, max_turns}; la TUI abre un modal "Seguir 30
  turnos más (s) / Cerrar (c)" mid-run (donor: QuasiAskScreen) y la
  extensión ocurre DENTRO de la misma corrida: `LoopState` intacto — la
  ventana cuasi-stall (T1) y el detector exacto NO se reinician ("seguir"
  nunca evade detectores; dos tests lo protegen). Evento
  `turn_limit_extended` {extra, max_turns} al conceder. Headless nunca
  cuelga: sin handler el muro cierra honesto (stop=max_turns, exit 1) y, si
  hay summarizer, imprime un resumen de cierre en stderr.

- **Ergonomía de errores skill_view/memory (T6)** — skill_view causaba el
  50% de los errores reales de dogfooding (nombre mal transcrito del
  catálogo). Ahora `SkillLibrary.get()` es case-insensitive como último
  recurso y el error de no-encontrado sugiere candidatos cercanos
  (`difflib.get_close_matches`, "no existe X; ¿quisiste Y?") en vez de solo
  volcar el listado. En `memory` (17% de los errores), replace/remove con
  `old_text` que no matchea devuelve la entrada más parecida (ratio ≥0.6) en
  el mensaje de error; la semántica atómica del batch NO cambia (una op
  falla → nada aplica).

- **Detector de cuasi-stall (T1)** — el agente que reintentaba la misma
  estrategia con mutaciones menores (timeout 90→110, un flag extra, ruta
  cambiada) quemaba el presupuesto entero: el detector exacto
  (`stall_repeats`, firma idéntica) nunca lo cazaba. Ahora el loop firma
  cada turno NORMALIZADO (dígitos→`#`, whitespace colapsado) y compara
  similitud (`SequenceMatcher`) contra una ventana deslizante. Umbrales:
  ≥5 cuasi-idénticas en las últimas 15 (similitud ≥0.85) → aviso SOFT
  inyectado al modelo como user message al final del turno (prefijo
  cacheable intacto); ≥8 → ASK al usuario. Configurable vía
  `stall.quasi_similarity` / `stall.quasi_window` / `stall.quasi_warn_count`
  / `stall.quasi_ask_count` en `tlamati.yaml` (`quasi_similarity: 0`
  desactiva). En la TUI el ASK abre un modal seguir/redirigir/parar
  (donor: ApproveScreen); en headless degrada a corte honesto
  `stop_reason=stall` con exit code 8. "seguir"/"redirigir" limpian la
  ventana y continúan — NUNCA hay corte duro por cuasi-similitud (el
  detector exacto sigue operando independiente). Eventos nuevos:
  `quasi_stall_warning`, `quasi_stall_ask`, `quasi_stall_stop`.

- **examples/skills/** — tres skills de apps creativas saneadas para
  publicación (clon + sustitución de rutas/nombres de proyecto; los
  originales locales quedan intactos): `unreal-engine-playbook` (UE 5.8
  como herramienta: iluminación, cámaras, archviz, VR, PCG),
  `blender-game-art-playbook` (pipeline de assets low-poly→game-ready) y
  `creative-apps-mcp-bridges` (puentes MCP WSL⇄Windows medidos en
  producción). Verificación: grep de patrones privados = 0 hits.

## v2.1.0 (2026-11-26)

### Agregado

- **Visión nativa v2.1** — `ImageBlock` en el waist del loop: `read_file`
  ve imágenes, `--image` en CLI las adjunta al primer mensaje. Los adapters
  las serializan al formato nativo de cada proveedor (OpenAI content blocks
  / Anthropic image blocks).

### Arreglado

- **Retry con backoff en errores transitorios del proveedor** — un rate
  limit del upstream (p.ej. Alibaba vía OpenRouter) mataba la corrida con
  respuesta vacía (`stop=error`, `in=0 out=0`): el loop nunca consultaba
  `ProviderError.retryable`. Ahora `_stream_one_turn` reintenta hasta 4
  veces con backoff exponencial 4s·2^n + jitter ante 429/5xx/transporte o
  mensajes transitorios en `MessageEnd(error)` ("rate limit", "overloaded",
  "upstream error", in-flight credits). Errores deterministas no se
  reintentan. Nuevo evento `retry` {attempt, delay_s, error} para TUI/JSON.

## v2.0.0 (2026-11-26)

Release de especialización creativa: el arnés ya habla con aplicaciones
creativas (Blender, Unreal Engine) DENTRO del loop, no alrededor.

### Agregado

- **MCP Streamable HTTP** (`mcp.servers[].url`) — el transporte que faltaba
  para el MCP oficial de Epic (HTTP/SSE-only). Carnet `Mcp-Session-Id`
  automático con renegociación si el editor reinicia, llamadas en serie
  (restricción medida del servidor de Unreal), header `Origin`. Verificado
  contra Unreal Engine 5.8.4 vivo: 53 toolsets navegables con 3 meta-tools
  (`list_toolsets`/`describe_toolset`/`call_tool`). Dogfooding completo:
  nivel construido desde un DXF importado, limpieza de escenario y spawn
  de actores, todo vía arnés.
- **web_fetch** — lectura de URLs (GET, solo texto, cap 200 KB cortado en
  la fuente con marcador honesto). ASK + `produces_untrusted` SIEMPRE;
  corre fuera de la jaula bwrap (la puerta de red es el permiso).
- **ctrl+c detiene al agente** sin matar la app + **steering** a mitad de
  turno (mensajes out-of-band mientras el modelo trabaja).
- **ctrl+c copia selección** en reposo (ya no sale de la TUI; ctrl+q sale).
- (Ya incluido en el tag v0.1.0 remapeado: endurecimiento sandbox
  `bwrap --clearenv` + whitelist fail-closed — las API keys del proceso
  padre ya NO son visibles dentro de la jaula.)
- `tlamati audit`: eventos MCP registrados en el ledger append-only como
  cualquier tool (decisión + args + hash de resultado).

### Cambiado

- README: instalación vía `pip install git+https://...` (PyPI aún no);
  documentación de `web_fetch` y `mcp.servers` con `url:`; ejemplo de
  config MCP corregido (lista de servidores, no mapa).
- Sanitización completa de historia pública (filter-repo) + poda de ramas
  de desarrollo pre-sanitización del remoto.

### Notas de la release

- Salto 0.1.0 → 2.0.0 por convención de producto del maintainer (el
  breaking SEC.1 de red del sandbox, documentado en STABILITY.md, y la
  superficie nueva de v2: red + MCP HTTP).
- Suite: 690 tests, ruff + mypy strict verdes, CI GitHub Actions.

## v0.1.0

- Primera release taggeada (tag `v0.1.0`).
