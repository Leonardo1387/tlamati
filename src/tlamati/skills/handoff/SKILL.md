---
name: handoff
description: Escribir un documento de handoff de sesión (estado, hecho medido, pendientes con comandos, hipótesis refutadas, retomable en N comandos). Usar cuando el usuario pide "handoff", al elegir la opción h del muro de turnos, o al cerrar una sesión larga que otra sesión debe retomar desde cero.
---

# Handoff de sesión (reglas genéricas del arnés)

Un handoff existe para que un agente SIN MEMORIA (sesión fresh) retome el trabajo
exactamente donde quedó, solo leyendo el archivo. No es una bitácora: es un punto
de entrada ejecutable.

## 0. Orden de autoridad (SIEMPRE verificar, nunca asumir)

1. **Reglas del proyecto**: busca `HANDOFF-REGLAS.md` (raíz del proyecto y `docs/`),
   y handoffs existentes (`ls docs/HANDOFF-* docs/*handoff* HANDOFF-* 2>/dev/null`).
   Si existen, SUS convenciones ganan: nombre, numeración, índice, banners
   (ej. "SUPERADO"). NO sobrescribir ni renumerar handoffs ajenos.
2. **Esta skill** (reglas genéricas) si el proyecto no define las suyas.

## 1. Reglas genéricas

- **Nunca sobreescribir** un handoff existente: se abre uno nuevo (fecha o NN
  siguiente según la convención del proyecto; si no hay convención,
  `docs/HANDOFF-YYYY-MM-DD-<slug>.md`).
- Si el proyecto tiene índice de handoffs, actualizarlo en el MISMO turno.
- Si no hay `docs/`, escribir en la raíz del proyecto.

## 2. Estructura fija (plantilla en templates/HANDOFF-PLANTILLA.md)

| # | Sección | Qué responde |
|---|---------|--------------|
| 0 | ESTADO EN UNA CAJA | qué hito/fase está en curso, % avance MEDIDO |
| 1 | OBJETIVO FINAL | el goalpost, literal, sin reinterpretar |
| 2 | DÓNDE ESTÁN LOS PASOS | puntero explícito a la lista de pasos vigente |
| 3 | HECHO (medido) | artefactos con sha256/tamaño/rutas + el comando que los produjo |
| 4 | PENDIENTE (ejecutable) | cada paso con SU comando literal |
| 5 | CORRECCIONES | lo que resultó FALSO de handoffs/notas previas + la evidencia nueva |
| 6 | TRAMPAS PAGADAS | errores de esta sesión: hipótesis falsa que se siguió, qué midió, qué rompió el empate, regla final |
| 7 | RETOMAR EN N COMANDOS | copia-pega que reproduce el estado sin leer nada más |

## 3. Regla de verificabilidad (innegociable)

Nada se afirma sin medición en la misma sesión. Cada "hecho" lleva el comando que
lo produjo o el hash/tamaño del artefacto. Prohibido: "quedó listo", "debería
funcionar", "pendiente verificar" como estado final. Si no se pudo medir:
**NO VERIFICADO + por qué**. Los números y rutas van LITERALES, no parafraseados
(parafrasear una medida la destruye).

## 4. Procedimiento al elegirse en el muro (opción h)

1. Leer reglas del proyecto (§0). Determinar nombre/ruta del nuevo handoff.
2. Escribir el archivo con las 7 secciones, cargando el contexto REAL de la
   corrida: rutas exactas, IDs de sesión, medidas, hipótesis refutadas (lo que
   se intentó y NO funcionó y por qué — el siguiente agente no debe repetir ese
   camino), siguiente acción con su comando literal.
3. VERIFICAR en disco: `cat`/`wc` del archivo escrito (un write sin releer no es
   evidencia).
4. Mensaje final, exactamente con estos tres datos:
   - ruta del handoff creado;
   - cómo retomar desde cero: abrir sesión nueva (el usuario cierra; el agente
     NUNCA cierra la sesión por sí mismo) y pegar/instruir "continúa según
     <ruta>"; si el arnés persiste sesiones, también `tlamati --resume <id>`;
   - y: "si me dices 'continúa', sigo trabajando aquí sin cerrar".
5. Detenerse (end_turn). NO continuar la tarea original: el margen de turnos que
   concedió el muro es SOLO para escribir y verificar el handoff.

## 5. Anti-patrones

- Handoff narrativo ("hicimos A, luego B…") sin comandos: ilegible para retomar.
- Copiar el transcript en vez de destilar: el resumen denso vive de los puntos
  3, 4, 6 y 7; lo demás es relleno.
- Afirmar "listo" sin medición (viola §3).
- Escribir SOBRE el handoff vigente de otro proyecto/agente (viola §0).
