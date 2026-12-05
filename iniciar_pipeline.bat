@echo off
REM ===================================================================
REM  PIPELINE: validador -> bot_pagamentos -> conferencia.
REM  E este arquivo que o Agendador de Tarefas do Windows deve chamar.
REM  Chaves no .env:
REM     MODO=SOMBRA        validador nao aprova    (ATIVO = aprova)
REM     PIPELINE_PAGAR=0   bot_pagamentos nao roda (1 = paga)
REM  (sem acentos de proposito: o cmd le .bat em outra codificacao)
REM ===================================================================
chcp 65001 > nul
set PYTHONUTF8=1
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Crie o ambiente primeiro: python -m venv .venv  e  .venv\Scripts\pip install -r requirements.txt
    exit /b 1
)
".venv\Scripts\python.exe" src\pipeline.py %*
