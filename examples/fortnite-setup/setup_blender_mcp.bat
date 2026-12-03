@echo off
REM =============================================================================
REM Tlamati — Blender MCP addon installer
REM =============================================================================
REM Instala el addon blender_mcp en Blender y lo habilita.
REM Ejecutar UNA SOLA VEZ. Despues Blender ya arranca con el servidor MCP.
REM =============================================================================
setlocal enabledelayedexpansion

set "ADDON_SRC=%~dp0blender_mcp_addon.py"

if not exist "%ADDON_SRC%" (
    echo ERROR: No se encuentra blender_mcp_addon.py junto a este .bat
    pause
    exit /b 1
)

echo ============================================
echo  Tlamati — Instalando puente MCP de Blender
echo ============================================

REM Buscar versiones de Blender instaladas
set "BLENDER_EXE="

REM Rutas comunes
for %%v in (4.5 4.4 4.3 4.2 4.1 4.0) do (
    if exist "%ProgramFiles%\Blender Foundation\Blender %%v\blender.exe" (
        set "BLENDER_EXE=%ProgramFiles%\Blender Foundation\Blender %%v\blender.exe"
        set "BLENDER_VER=%%v"
        goto :found
    )
    if exist "C:\Program Files\Blender Foundation\Blender %%v\blender.exe" (
        set "BLENDER_EXE=C:\Program Files\Blender Foundation\Blender %%v\blender.exe"
        set "BLENDER_VER=%%v"
        goto :found
    )
)

REM Buscar en AppData (instalacion por usuario)
for /d %%d in ("%USERPROFILE%\Blender\*") do (
    if exist "%%d\blender.exe" (
        set "BLENDER_EXE=%%d\blender.exe"
        for %%a in ("%%d") do set "BLENDER_VER=%%~nxa"
        goto :found
    )
)

echo ERROR: No se encontro Blender instalado.
echo Busca en: %ProgramFiles%\Blender Foundation\
echo O instala Blender desde https://www.blender.org/download/
pause
exit /b 3

:found
echo  Blender %BLENDER_VER% encontrado: %BLENDER_EXE%

REM Determinar la carpeta de addons
set "BLENDER_MAJOR=%BLENDER_VER:~0,3%"
set "ADDONS_DIR=%APPDATA%\Blender Foundation\Blender\%BLENDER_MAJOR%\scripts\addons"

echo  Carpeta de addons: %ADDONS_DIR%

if not exist "%ADDONS_DIR%" (
    echo Creando carpeta de addons...
    mkdir "%ADDONS_DIR%" 2>nul
)

REM Copiar el addon
echo  Instalando blender_mcp_addon.py...
copy /Y "%ADDON_SRC%" "%ADDONS_DIR%\blender_mcp_addon.py" >nul

if errorlevel 1 (
    echo ERROR: No se pudo copiar el addon a %ADDONS_DIR%
    pause
    exit /b 4
)

echo.
echo ============================================
echo  Instalacion completada.
echo ============================================
echo.
echo  RECOMENDADO: instala mejor la version mas reciente del addon:
echo    uvx mcp-for-blender install-addon
echo  (el addon de este kit puede quedar desactualizado respecto al
echo   puente; si el log dice "addon on disk is outdated", usa ese comando)
echo.
echo  Ahora abre Blender normalmente.
echo  Ve a Edit - Preferences - Add-ons.
echo  Busca "mcp" y activa "Blender MCP Server".
echo  En el sidebar del 3D Viewport pulsa "Start MCP Server".
echo.
echo  El addon escucha un socket TCP en puerto 9876 (no es HTTP).
echo  tlamati se conecta via "uvx mcp-for-blender" (ya esta en el yaml).
echo  Luego arranca tlamati desde tu proyecto:
echo    tlamati
echo ============================================

endlocal
pause