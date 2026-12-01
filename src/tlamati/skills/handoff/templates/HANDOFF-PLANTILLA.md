# HANDOFF <fecha o NN> — <slug de la tarea>

> Proyecto: <nombre>. Sesión que cierra: <id o fecha>. Autor: <agente>.

## 0. ESTADO EN UNA CAJA

| Campo | Valor |
|---|---|
| Hilo principal | <qué se estaba construyendo, 1 línea> |
| Fase/hito en curso | <P0/P1…> — <N>% MEDIDO |
| Bloqueante actual | <nada / descripción> |
| Detenido por | <muro de turnos / cierre / pausa用户> |

## 1. OBJETIVO FINAL (goalpost, literal)

<copiar el objetivo tal como lo dio el usuario, sin reinterpretar>

## 2. DÓNDE ESTÁN LOS PASOS

- Lista de pasos vigente: <ruta exacta § sección>
- Reglas del proyecto: <ruta o "no existen">

## 3. HECHO (medido en esta sesión)

- <artefacto>: <ruta> — <sha256|tamaño|conteo>. Comando que lo produjo:
  `<comando literal>`
- <otro>

## 4. PENDIENTE (ejecutable)

1. <paso> — comando: `<literal>` (verificar con: `<comando>`)
2. …

## 5. CORRECCIONES a notas/handoffs previos

- <afirmación FALSA que existía> → <lo verdadero> (evidencia: <comando/medida>)

## 6. TRAMPAS PAGADAS EN ESTA SESIÓN

| Trampa | Hipótesis falsa que se siguió | Qué midió | Ejecución ganadora | Regla |
|---|---|---|---|---|
| <x> | <y> | <z> | <comando/ruta> | <imperativa> |

## 7. RETOMAR EN N COMANDOS

```sh
<comando 1>
<comando 2>
```

Y en la sesión nueva: "continúa según <ruta de este handoff>, punto 4".
