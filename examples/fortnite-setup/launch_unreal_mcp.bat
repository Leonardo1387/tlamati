@echo off
REM =============================================================================
REM Tlamati — Unreal Engine launcher con MCP
REM =============================================================================
REM Arranca Unreal Editor con el servidor MCP encendido.
REM Los flags -ModelContextProtocolStartServer montan los plugins y arrancan el
REM servidor. NO necesitas tocar el .uproject ni el .ini del proyecto.
REM
REM Uso:
REM   1) Arrastra tu .uproject sobre este .bat, O
REM   2) launch_unreal_mcp.bat "C:\ruta\a\Proyecto.uproject"
REM
REM El servidor MCP queda escuchando en http://127.0.0.1:8000/mcp
REM =============================================================================
setlocal

set "UPROJECT=%~1"
set "PORT=8000"

if "%UPROJECT%"=="" (
    echo USO: launch_unreal_mcp.bat "C:\ruta\a\Proyecto.uproject"
    echo.
    echo O arrastra tu .uproject sobre este archivo.
    pause
    exit /b 2
)

if not exist "%UPROJECT%" (
    echo ERROR: No se encuentra el archivo: %UPROJECT%
    pause
    exit /b 1
)

echo ============================================
echo  Tlamati MCP Bridge - Unreal Engine
echo ============================================
echo  Proyecto: %UPROJECT%
echo  Puerto MCP: %PORT%
echo.
echo  Abriendo Unreal Editor...
echo  (el servidor MCP arranca en ~15-30 segundos)
echo ============================================

REM Rutas tipicas de Unreal Engine
set "UE_EDITOR=%ProgramFiles%\Epic Games\UE_5.8\Engine\Binaries\Win64\UnrealEditor.exe"
if exist "%UE_EDITOR%" goto :launch

set "UE_EDITOR=%ProgramFiles%\Epic Games\UE_5.7\Engine\Binaries\Win64\UnrealEditor.exe"
if exist "%UE_EDITOR%" goto :launch

set "UE_EDITOR=%ProgramFiles%\Epic Games\UE_5.5\Engine\Binaries\Win64\UnrealEditor.exe"
if exist "%UE_EDITOR%" goto :launch

set "UE_EDITOR=%ProgramFiles%\Epic Games\UE_5.4\Engine\Binaries\Win64\UnrealEditor.exe"
if exist "%UE_EDITOR%" goto :launch

echo ERROR: No se encontro UnrealEditor.exe.
echo Rutas buscadas:
echo   %ProgramFiles%\Epic Games\UE_5.8\Engine\Binaries\Win64\
echo   %ProgramFiles%\Epic Games\UE_5.7\Engine\Binaries\Win64\
echo   ...
echo Si tienes UE en otra ruta, edita este .bat o crea un acceso directo.
pause
exit /b 3

:launch
echo  Ejecutable: %UE_EDITOR%
start "" "%UE_EDITOR%" "%UPROJECT%" -ModelContextProtocolStartServer -ModelContextProtocolPort=%PORT%

echo.
echo  Editor lanzado. Espera ~30s mientras carga y luego arranca tlamati:
echo    cd tu-proyecto
echo    tlamati

endlocal