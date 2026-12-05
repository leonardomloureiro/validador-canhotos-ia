@echo off
REM ===================================================================
REM  Roda UM ciclo do validador de canhotos. E este arquivo que o
REM  Agendador de Tarefas do Windows chama (ver docs/OPERACAO.md).
REM  Aceita os mesmos argumentos do validador.py, por exemplo:
REM     iniciar_validador.bat --modo sombra --limite 5
REM  (sem acentos de proposito: o cmd le .bat em outra codificacao)
REM ===================================================================
chcp 65001 > nul
set PYTHONUTF8=1
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Crie o ambiente primeiro: python -m venv .venv  e  .venv\Scripts\pip install -r requirements.txt
    exit /b 1
)
".venv\Scripts\python.exe" src\validador.py %*
