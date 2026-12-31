@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo   BOT BINARIAS QUOTEX DEMO (LOCAL EN TU PC)
echo   Independiente de Damaris / Deriv
echo ==================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] No se encontro Python. Instala Python 3.12+ desde python.org y marca "Add Python to PATH".
    pause
    exit /b 1
)

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"
if errorlevel 1 (
    echo [ERROR] pyquotex requiere Python 3.12 o superior.
    python --version
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creando entorno virtual .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] No se pudo crear .venv.
        pause
        exit /b 1
    )
)

echo [2/3] Verificando dependencias (puede tardar la primera vez)...
".venv\Scripts\python.exe" -m pip install --quiet -r requirements_binarias.txt
if errorlevel 1 (
    echo [ERROR] Fallo la instalacion de dependencias. Verifica que tengas Git instalado y conexion a internet.
    pause
    exit /b 1
)

if not exist ".env.binarias" (
    copy /Y ".env.binarias.example" ".env.binarias" >nul
    echo.
    echo [PASO NECESARIO] Se creo el archivo .env.binarias.
    echo Abrelo, llena tus datos privados (TG_API_ID, TG_API_HASH, TG_BIN_SESSION,
    echo QUOTEX_EMAIL y QUOTEX_PASSWORD DEMO) y vuelve a ejecutar este archivo.
    echo.
    echo Tip: para senales SIN OTC (ej. BIN5_MAGICO), pon:
    echo   BIN_LISTEN_CHATS=-1001803023509
    echo   BIN_FORCE_OTC=0
    echo   DRY_RUN=0
    echo.
    start notepad ".env.binarias"
    pause
    exit /b 0
)

echo [3/3] Arrancando bot_binarias_quotex.py...
echo.
".venv\Scripts\python.exe" bot_binarias_quotex.py
echo.
echo [FIN] El bot se detuvo. Revisa el mensaje de arriba si hubo algun error.
pause
