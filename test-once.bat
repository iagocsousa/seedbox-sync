@echo off
cd /d "%~dp0"
echo Rodando verificacao unica...
.venv\Scripts\python.exe server.py --once
echo.
echo Pressione qualquer tecla para fechar.
pause > nul
