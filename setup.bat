@echo off
REM gpt_signup_hybrid — 1 lệnh setup + start web UI (Windows)
REM Coi thư mục này là project root: .venv, runtime, .env đều nằm
REM trong gpt_signup_hybrid/, không leak ra parent.
REM
REM Usage: double-click setup.bat hoặc chạy trong cmd/powershell.

setlocal enabledelayedexpansion
cd /d "%~dp0"

set "ROOT_DIR=%CD%"
set "PKG_NAME=gpt_signup_hybrid"

echo ═══════════════════════════════════════════════════════════
echo   gpt_signup_hybrid — auto setup + start (Windows)
echo   root:   %ROOT_DIR%
echo ═══════════════════════════════════════════════════════════
echo.

REM 1. Chọn venv hoạt động: ưu tiên local, fallback venv cấp trên.
set "VENV_DIR=.venv"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" --version >nul 2>nul
    if errorlevel 1 (
        if exist "..\.venv\Scripts\python.exe" (
            set "VENV_DIR=..\.venv"
            echo [1/6] Local .venv is stale; using parent .venv
        ) else (
            echo ERROR: Local .venv is stale and no working parent venv exists.
            exit /b 1
        )
    ) else (
        echo [1/6] .venv exists √
    )
) else if exist "..\.venv\Scripts\python.exe" (
    set "VENV_DIR=..\.venv"
    echo [1/6] Using parent .venv
) else (
    echo [1/6] Creating .venv...
    python -m venv .venv || exit /b 1
)
set "VENV_PY=!VENV_DIR!\Scripts\python.exe"

REM 2. Install deps
echo [2/6] Installing dependencies...
"!VENV_PY!" -m pip install -q --upgrade pip 2>nul
"!VENV_PY!" -m pip install -q -r "%ROOT_DIR%\requirements.txt" || exit /b 1

REM Gmail94 SDK (optional): env override first, otherwise sibling repository.
if defined GMAIL94_SDK_PATH (
    set "GMAIL94_SRC=%GMAIL94_SDK_PATH%"
) else (
    set "GMAIL94_SRC=%ROOT_DIR%\..\..\Gmail94"
)
if exist "!GMAIL94_SRC!\pyproject.toml" (
    "!VENV_PY!" -m pip install -q -e "!GMAIL94_SRC!"
    "!VENV_PY!" scripts\check_gmail94_sdk.py || exit /b 1
) else (
    echo   [optional] Gmail94 SDK not found — skipping ^(gmail94 mail mode disabled^)
)

REM Multilogin SDK (Python >= 3.11): env override first, otherwise local MultiloginSDK folder.
if defined MULTILOGIN_SDK_PATH (
    set "MULTILOGIN_SRC=%MULTILOGIN_SDK_PATH%"
) else (
    set "MULTILOGIN_SRC=%ROOT_DIR%\MultiloginSDK"
)
if not exist "!MULTILOGIN_SRC!\pyproject.toml" (
    echo ERROR: Multilogin SDK not found at !MULTILOGIN_SRC!
    echo Set MULTILOGIN_SDK_PATH to the MultiloginSDK repository.
    exit /b 1
)
"!VENV_PY!" -m pip install -q -e "!MULTILOGIN_SRC!"
if errorlevel 1 (
    echo ERROR: pip install Multilogin SDK failed from !MULTILOGIN_SRC!
    exit /b 1
)
"!VENV_PY!" scripts\check_multilogin_sdk.py || exit /b 1

REM 3. Shim dir + junction + .pth để import package bất kể tên folder
echo [3/6] Wiring package import via shim junction...
set "SITE_PKG=%VENV_DIR%\Lib\site-packages"
if defined SITE_PKG (
    set "SHIM_DIR=%SITE_PKG%\_gpt_signup_hybrid_shim"
    if not exist "!SHIM_DIR!" mkdir "!SHIM_DIR!"
    set "SHIM_LINK=!SHIM_DIR!\%PKG_NAME%"
    if exist "!SHIM_LINK!" rmdir "!SHIM_LINK!" 2>nul
    mklink /J "!SHIM_LINK!" "%ROOT_DIR%" >nul
    echo !SHIM_DIR!> "%SITE_PKG%\_gpt_signup_hybrid_root.pth"
    echo   √ junction !SHIM_LINK! → %ROOT_DIR%
    echo   √ pth      %SITE_PKG%\_gpt_signup_hybrid_root.pth
) else (
    echo   ERROR: không xác định được site-packages.
    exit /b 1
)

REM 4. Playwright Chromium + Firefox
echo [4/6] Installing Playwright Chromium + Firefox...
"!VENV_PY!" -m playwright install chromium firefox 2>nul

REM 5. Camoufox binary + GeoIP
echo [5/6] Fetching Camoufox binary...
"!VENV_PY!" -m camoufox fetch 2>nul

REM 6. .env
if not exist ".env" (
    echo [6/6] Creating .env...
    (
        echo BROWSER_ENGINE=camoufox
        echo RUNTIME_DIR=runtime
        echo BROWSER_VIEWPORT_WIDTH=1440
        echo BROWSER_VIEWPORT_HEIGHT=800
        echo BROWSER_USE_PROFILE_TEMPLATE=true
        echo BROWSER_PROFILE_TEMPLATE_DIR=runtime/profiles/template
        echo BROWSER_CAMOUFOX_PROFILE_DIR=runtime/profiles/camoufox_template
        echo HYBRID_MAX_CONCURRENT=2
        echo HYBRID_OUTLOOK_PROXY=
        echo HYBRID_JOB_TIMEOUT=240
    ) > .env
    echo   √ .env created
) else (
    echo [6/6] .env exists √
)

REM Tạo runtime dirs
if not exist "runtime\profiles\template" mkdir "runtime\profiles\template"
if not exist "runtime\profiles\camoufox_template" mkdir "runtime\profiles\camoufox_template"
if not exist "runtime\sessions" mkdir "runtime\sessions"
if not exist "runtime\outlook_state" mkdir "runtime\outlook_state"
if not exist "runtime\outlook_pool" mkdir "runtime\outlook_pool"
if not exist "runtime\har_hybrid" mkdir "runtime\har_hybrid"
if not exist "runtime\upi_qr" mkdir "runtime\upi_qr"

"!VENV_PY!" -m gpt_signup_hybrid migrate

if /I "%~1"=="--setup-only" (
    echo   √ Setup completed ^(--setup-only^).
    exit /b 0
)

echo.
echo ═══════════════════════════════════════════════════════════
echo   √ Setup done. Starting web UI...
echo   → http://127.0.0.1:8083/
echo.
echo   Paste combo vao textarea + bam Run.
echo   Format: email^|password^|refresh_token^|client_id
echo ═══════════════════════════════════════════════════════════
echo.

"!VENV_PY!" -m gpt_signup_hybrid web --host 127.0.0.1 --port 8083

pause
