# Tlamati + Fortnite: Blender + Unreal Engine

Kit de inicio para usar tlamati con Blender y Unreal Engine en Windows.

## Requisitos

- Python 3.12+
- [tlamati instalado](https://github.com/Leonardo1387/tlamati)
- [Blender](https://www.blender.org/download/) (4.0+)
- [Unreal Engine 5.5+](https://www.unrealengine.com/) (con plugin MCP incluido desde 5.8)
- API key de [OpenRouter](https://openrouter.ai/) (o cualquier provider OpenAI-compatible)

## Setup — 3 pasos (5 minutos, una sola vez)

### 1. Instalar el puente de Blender

Ejecuta `setup_blender_mcp.bat`. Copia el addon a la carpeta de Blender.

Luego abre Blender, ve a **Edit > Preferences > Add-ons**, busca "mcp" y activa
**Blender MCP Server**, y dale **Start**. El addon escucha un **socket TCP
crudo** en puerto 9876 (JSON propio — NO es un servidor HTTP/MCP).

tlamati no habla directo con ese socket: se conecta vía `uvx mcp-for-blender`
(el servidor stdio oficial, declarado en `tlamati.yaml` como `command`), que
traduce MCP <-> socket de Blender. Necesitas `uv` instalado (es el mismo que
instala tlamati, así que ya lo tienes). La primera vez `uvx` baja el paquete.

> Opcional pero recomendado: `uvx mcp-for-blender install-addon` instala la
> versión MÁS RECIENTE del addon directamente en tu Blender. El addon de este
> kit puede quedar desactualizado respecto al protocolo que espera el puente;
> si ves el aviso "addon on disk is outdated", corre ese comando y reactiva el
> addon en Blender.

### 2. Configurar el puente de Unreal Engine

No hay que instalar nada. Usa `launch_unreal_mcp.bat` para abrir tu proyecto:

```
launch_unreal_mcp.bat "C:\Users\...\MiProyecto.uproject"
```

O arrastra tu `.uproject` sobre el `.bat`. Los flags
`-ModelContextProtocolStartServer` hacen todo — no necesitas tocar plugins ni
archivos `.ini`. El servidor MCP queda en puerto 8000.

### 3. Configurar tlamati

Copia `tlamati.yaml` a la raíz de tu proyecto. Configura tu API key:

```powershell
set OPENROUTER_API_KEY=sk-or-...
```

O añádela como variable de entorno permanente.

## Uso diario

Cada vez que quieras trabajar:

1. **Abre Blender** (con el addon MCP activado)
2. **Abre Unreal** con `launch_unreal_mcp.bat`
3. **Arranca tlamati** desde tu proyecto:

```bash
cd C:\Users\...\MiProyecto
tlamati
```

Ejemplos de lo que puedes pedirle:

- "crea un mesh low-poly de una torre de castillo en Blender, exportalo a FBX"
- "importa este FBX a Unreal, asignale material de piedra, colocalo en X=500 Y=200"
- "configura Lumen para escena interior con luz natural de ventana"
- "genera un bosque con PCG alrededor de esta estructura"
- "renderiza una captura desde la posicion del jugador y guardala"

## Skills disponibles

Si tienes los skills del repo en `~/.hermes/skills/`, tlamati los carga
automáticamente. Los más útiles para Fortnite:

| Skill | Cubre |
|---|---|
| `blender-game-art-playbook` | Modelado low-poly, retopo, FBX |
| `unreal-engine-playbook` | Iluminación, materiales PBR, PCG, World Partition |
| `creative-apps-mcp-bridges` | 120+ trampas conocidas de los puentes MCP |

## Solución de problemas

**Diagnóstico general**: corre `tlamati doctor` — revisa config, API key
(incluido el tipo: una key administrativa da 401 "User not found" en chat),
proveedor, modelo y servidores MCP. Gratis, sin tokens.

**tlamati no ve Unreal**: el puente de Unreal SÍ es HTTP — verifica que esté vivo:

```powershell
curl http://127.0.0.1:8000/mcp       # Unreal (debe responder si el editor esta abierto)
```

**tlamati no ve Blender**: el addon NO es HTTP (es TCP crudo en 9876, no se
puede probar con curl). Verifica en este orden:

1. Blender abierto con el addon activado y **Start MCP Server** presionado
2. `uvx mcp-for-blender` funciona (la primera vez tarda: descarga el paquete)
3. Si el log dice "addon on disk is outdated": `uvx mcp-for-blender install-addon`
   y reactiva el addon en Blender

**Error 401 de OpenRouter**: revisa tu key con `tlamati doctor`. Causas típicas:
key mal copiada, key expirada, o key ADMINISTRATIVA (management/provisioning —
sirve para gestionar keys, no para chat; crea una normal en
https://openrouter.ai/settings/keys).

**Blender no arranca el servidor**: asegúrate de que el addon está ACTIVADO
en Edit > Preferences > Add-ons (no basta con instalarlo).

**Unreal: "could not connect"**: el editor tarda ~20-30s en arrancar el
servidor MCP después de abrirse. Espera un minuto y vuelve a intentar.