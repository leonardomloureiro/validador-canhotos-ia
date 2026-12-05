"""
Travas de processo e gravação atômica de arquivos de estado.

  · `Trava(caminho, max_minutos)`: um arquivo criado com O_CREAT|O_EXCL (atômico no sistema de
    arquivos) com o pid do dono. Dois processos nunca pegam a mesma trava. Trava órfã (processo
    morto no meio) é removida na hora; se não der para saber, expira em `max_minutos`.
  · `gravar_json(caminho, dados)`: escreve num arquivo temporário e troca com `os.replace` — quem
    lê nunca vê um JSON pela metade, e uma queda no meio não corrompe o estado anterior.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any


class OutroProcessoRodando(Exception):
    pass


def processo_vivo(pid: int) -> bool:
    """O processo ainda existe? (no Windows, os.kill(pid, 0) NÃO serve: o sinal 0 lá é CTRL_C_EVENT.)"""
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            codigo = ctypes.c_ulong()
            k32.GetExitCodeProcess(h, ctypes.byref(codigo))
            return codigo.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class Trava:
    def __init__(self, caminho: Path, max_minutos: int = 60):
        self.caminho = Path(caminho)
        self.max_minutos = max_minutos
        self.aviso = ""  # preenchido quando uma trava órfã foi removida

    def _criar(self) -> None:
        fd = os.open(self.caminho, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, f"pid={os.getpid()} desde={datetime.now():%Y-%m-%d %H:%M:%S}".encode())
        finally:
            os.close(fd)

    def __enter__(self) -> "Trava":
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._criar()
            return self
        except FileExistsError:
            pass
        texto = self.caminho.read_text(encoding="utf-8", errors="ignore")
        idade = (time.time() - self.caminho.stat().st_mtime) / 60
        try:
            pid = int(texto.split("pid=")[1].split()[0])
        except (IndexError, ValueError):
            pid = None
        if pid is not None and not processo_vivo(pid):
            self.aviso = f"trava de um processo que já morreu ({texto}) — removida"
        elif idade < self.max_minutos:
            raise OutroProcessoRodando(texto)
        else:
            self.aviso = f"trava órfã de {idade:.0f} min — removida"
        self.caminho.unlink(missing_ok=True)
        self._criar()  # se outro processo ganhou a corrida aqui, FileExistsError sobe: ninguém roda em dobro
        return self

    def __exit__(self, *_: Any) -> None:
        self.caminho.unlink(missing_ok=True)


def gravar_json(caminho: Path, dados: Any) -> None:
    """Grava JSON de forma atômica (temporário na mesma pasta + os.replace)."""
    caminho = Path(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=caminho.parent, prefix=caminho.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(dados, f, ensure_ascii=False, indent=1)
        os.replace(tmp, caminho)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
