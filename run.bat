@echo off
cd /d "%~dp0"
python -c "import pymupdf, PIL" 1>nul 2>nul
if errorlevel 1 (
    echo Installing dependencies...
    python -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo.
        echo Could not install dependencies.
        pause
        exit /b 1
    )
)
python "%~dp0veilpdf.py"
if errorlevel 1 (
    echo.
    echo The tool exited with an error.
    pause
)
