"""
PIPELINE — os dois robôs (validador + pagamentos) numa rodada só.

  1. VALIDADOR      lê a fila do portal, o agente lê os canhotos, decide e aprova
                    (MODO=ATIVO) ou só registra "aprovaria" (MODO=SOMBRA).
  2. PAGAMENTOS     o bot_pagamentos: baixa o relatório de viagens (BI) e o relatório do
                    portal de comprovantes, cruza e paga no TMS. SÓ RODA COM PIPELINE_PAGAR=1.
  3. CONFERÊNCIA    planilha conferencia_<dia>.xlsx (robô × equipe).

PARALELO (PIPELINE_PARALELO=1): o VALIDADOR e o PAGAMENTOS-1 (bot_pagamentos --fase 1:
paga as pendentes + baixa o relatório de viagens) rodam AO MESMO TEMPO; o PAGAMENTOS-2 (--fase 2:
relatório do portal, cruzamento, pagar as novas) só começa depois dos dois, para o relatório
já trazer as aprovações da rodada. Testado: duas sessões no TMS com o mesmo usuário
convivem. Com PIPELINE_PARALELO=0 volta a ser tudo em fila, como antes.

CENTRALIZADOR
  · logs/central.log — TUDO o que cada etapa escreve, inclusive o bot_pagamentos (cujo próprio
    log em arquivo nunca gravou), numa linha só por evento: data, RODADA, ETAPA, texto.
    Procure pelo número da rodada para ver tudo o que aconteceu nela.
  · logs/pipeline.log — uma linha por etapa (começou / terminou / travou / reiniciou).
  · aba "Painel" da planilha — uma linha por rodada, com a situação de cada etapa, os
    números e o primeiro erro (via n8n, mesmo webhook do resumo).

VIGIA (pedido do dono do processo: "no máximo 5 minutos")
  Se uma etapa ficar PIPELINE_INATIVIDADE_S segundos (padrão 300) sem escrever nada, ela é
  considerada travada: o pipeline encerra a etapa (e o Chrome dela) e a recomeça, até
  PIPELINE_REINICIOS vezes. Recomeçar é seguro: o validador continua de onde parou pelo
  banco (canhotos.db), e o bot_pagamentos pela fila de pendentes da planilha.

Chaves de segurança (no .env):
  MODO=SOMBRA        o validador não aprova nada        (aprovar = MODO=ATIVO)
  PIPELINE_PAGAR=0   o bot_pagamentos não roda          (pagar   = PIPELINE_PAGAR=1)
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import config
import mascarar
from trava import OutroProcessoRodando, Trava

log = logging.getLogger("pipeline")
TRAVA = config.PASTA_DADOS / "pipeline.lock"
PERFIL_PAGAMENTOS = config.PASTA_PERFIS / "pagamentos"
CENTRAL = config.PASTA_LOGS / "central.log"
RESUMO_VALIDADOR = config.PASTA_LOGS / "ultimo_ciclo.json"

# Linha que conta como ERRO no painel (o primeiro de cada etapa vai para "Primeiro erro").
_ERRO = re.compile(r"\[ERROR\]|❌|✖|Traceback|FALHA GERAL|Erro grave|Erro sistêmico|CRASH DETECTADO", re.I)


def _configurar_log() -> None:
    for fluxo in (sys.stdout, sys.stderr):  # o console do Windows não é UTF-8 (✔, ✖, acentos)
        try:
            fluxo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    fmt = mascarar.FormatadorMascarado("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    arq = RotatingFileHandler(config.PASTA_LOGS / "pipeline.log", maxBytes=2_000_000, backupCount=5,
                              encoding="utf-8")
    arq.setFormatter(fmt)
    tela = logging.StreamHandler(sys.stdout)
    tela.setFormatter(fmt)
    for h in (arq, tela):
        h.addFilter(mascarar.FiltroDadosPessoais())
    log.handlers[:] = [arq, tela]
    log.setLevel(logging.INFO)
    log.propagate = False


class Central:
    """logs/central.log: uma linha por evento de qualquer etapa, com rodada e etapa."""

    def __init__(self, rodada: str):
        self.rodada = rodada
        self.trava = threading.Lock()
        self._girar()
        self.arq = CENTRAL.open("a", encoding="utf-8")

    @staticmethod
    def _girar() -> None:
        try:
            if CENTRAL.exists() and CENTRAL.stat().st_size > 20_000_000:
                antigo = CENTRAL.with_name(f"central_{datetime.now():%Y%m%d_%H%M%S}.log")
                CENTRAL.rename(antigo)
        except OSError:
            pass

    def escrever(self, etapa: str, texto: str) -> None:
        # A saída das etapas chega aqui crua (stdout dos subprocessos): mascara antes de gravar.
        linha = (f"{datetime.now():%Y-%m-%d %H:%M:%S} | {self.rodada} | {etapa:<12} | "
                 f"{mascarar.texto(texto.rstrip())}")
        with self.trava:
            self.arq.write(linha + "\n")
            self.arq.flush()

    def fechar(self) -> None:
        self.arq.close()


def _matar_arvore(pid: int) -> None:
    """Encerra o processo da etapa e tudo o que ele abriu (Chrome, chromedriver)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def _fechar_chromes_da_etapa(pasta_perfis: list[Path]) -> None:
    """Chrome que sobrou com o perfil da etapa travada (o taskkill /T às vezes não alcança)."""
    try:
        from navegador import _fechar_chrome_orfao
    except Exception:  # noqa: BLE001
        return
    for perfil in pasta_perfis:
        _fechar_chrome_orfao(perfil)


class Etapa:
    """Uma etapa do pipeline: roda, espelha a saída no console e no central.log, e vigia."""

    def __init__(self, nome: str, comando: list[str], pasta: Path, perfis: list[Path], central: Central,
                 limite_inatividade: int | None = None):
        self.nome, self.comando, self.pasta, self.perfis, self.central = nome, comando, pasta, perfis, central
        # Segundos sem escrever nada até a etapa ser dada como travada (0 = sem vigia).
        self.limite = config.PIPELINE_INATIVIDADE_S if limite_inatividade is None else limite_inatividade
        self.primeiro_erro = ""
        self.linhas: list[str] = []
        self.reinicios = 0
        self.travou = False

    def _uma_vez(self) -> int | None:
        """Roda uma vez. Devolve o código de saída, ou None se travou (e foi encerrada)."""
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
               "PIPELINE_RODADA": self.central.rodada}
        proc = subprocess.Popen(self.comando, cwd=self.pasta, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        fila: queue.Queue[bytes | None] = queue.Queue()

        def ler() -> None:
            assert proc.stdout is not None
            for bruta in iter(proc.stdout.readline, b""):
                fila.put(bruta)
            fila.put(None)

        threading.Thread(target=ler, daemon=True).start()
        ultimo = time.time()
        while True:
            try:
                bruta = fila.get(timeout=5)
            except queue.Empty:
                parado = time.time() - ultimo
                if self.limite and parado > self.limite:
                    msg = (f"TRAVOU: {parado:.0f}s sem escrever nada (limite "
                           f"{self.limite}s) — encerrando a etapa")
                    log.error("✖ %s — %s", self.nome, msg)
                    self.central.escrever(self.nome, "❌ " + msg)
                    self.primeiro_erro = self.primeiro_erro or msg
                    _matar_arvore(proc.pid)
                    _fechar_chromes_da_etapa(self.perfis)
                    proc.wait(timeout=30)
                    return None
                continue
            if bruta is None:
                break
            ultimo = time.time()
            texto = bruta.decode("utf-8", errors="replace").rstrip("\r\n")
            print(mascarar.texto(texto), flush=True)
            self.central.escrever(self.nome, texto)
            self.linhas.append(texto)
            if not self.primeiro_erro and _ERRO.search(texto):
                self.primeiro_erro = texto[-300:]
        return proc.wait()

    def rodar(self) -> int:
        inicio = time.time()
        log.info("▶ %s — começando (%s)", self.nome, self.pasta)
        self.central.escrever(self.nome, "▶ começando")
        while True:
            try:
                codigo = self._uma_vez()
            except OSError as e:
                log.error("✖ %s — não consegui iniciar: %s", self.nome, e)
                self.primeiro_erro = self.primeiro_erro or f"não iniciou: {e}"
                return -1
            if codigo is not None:
                break
            self.travou = True
            if self.reinicios >= config.PIPELINE_REINICIOS:
                log.error("✖ %s — travou %s vez(es); desisto nesta rodada (a próxima continua de onde parou)",
                          self.nome, self.reinicios + 1)
                return -2
            self.reinicios += 1
            log.warning("↻ %s — recomeçando (%s/%s). Continua de onde parou.",
                        self.nome, self.reinicios, config.PIPELINE_REINICIOS)
            self.central.escrever(self.nome, f"↻ recomeçando ({self.reinicios}/{config.PIPELINE_REINICIOS})")
            time.sleep(10)
        duracao = time.time() - inicio
        if codigo == 0:
            log.info("✔ %s — terminou em %.0fs", self.nome, duracao)
        else:
            log.error("✖ %s — terminou com erro (código %s) em %.0fs. Ver logs/central.log.", self.nome, codigo, duracao)
        self.central.escrever(self.nome, f"{'✔' if codigo == 0 else '✖'} terminou (código {codigo}) em {duracao:.0f}s")
        return codigo


def _relatorio_mais_recente() -> Path | None:
    candidatos = list(config.PASTA_DOWNLOADS.glob("relatorio_comprovantes*.xlsx"))
    return max(candidatos, key=lambda p: p.stat().st_mtime) if candidatos else None


def _numeros_pagamento(linhas: list[str]) -> dict[str, Any]:
    """O que dá para tirar da saída do bot_pagamentos sem mexer no código dele."""
    cruzamento = next((l.split("Cruzamento concluído:")[1].strip() for l in linhas if "Cruzamento concluído:" in l), "")
    return {"tentados": sum("--- INICIANDO NF:" in l for l in linhas), "cruzamento": cruzamento,
            "erros": sum(bool(_ERRO.search(l)) for l in linhas)}


def _situacao(etapa: Etapa | None, codigo: int | None) -> str:
    if etapa is None:
        return "DESLIGADA"
    if codigo == 0:
        return "OK" + (f" (reiniciou {etapa.reinicios}x)" if etapa.reinicios else "")
    if codigo == -2:
        return "TRAVOU"
    return "ERRO"


def main() -> int:
    _configurar_log()
    rodada = datetime.now().strftime("%Y%m%d-%H%M%S")
    log.info("═" * 60)
    log.info("PIPELINE %s — validador (MODO=%s) → pagamentos (%s) → conferência", rodada,
             config.MODO, "LIGADO" if config.PIPELINE_PAGAR else "DESLIGADO")
    trava = Trava(TRAVA, max_minutos=24 * 60)
    try:
        trava.__enter__()
    except OutroProcessoRodando as e:
        log.info("Outro pipeline já está rodando (%s) — saindo.", e)
        return 0
    if trava.aviso:
        log.warning("⚠️  %s", trava.aviso)
    central = Central(rodada)
    central.escrever("PIPELINE", f"▶ rodada começou — MODO={config.MODO}, PAGAR={int(config.PIPELINE_PAGAR)}")
    inicio = datetime.now()
    etapas: dict[str, tuple[Etapa | None, int | None]] = {}
    try:
        RESUMO_VALIDADOR.unlink(missing_ok=True)
        val = Etapa("VALIDADOR", [sys.executable, "validador.py"], config.PASTA, [config.PASTA_PERFIS / "portal",
                    config.PASTA_PERFIS / "tms"], central)
        tem_bot = (config.PASTA / "bot_pagamentos.py").exists()

        if config.PIPELINE_PAGAR and config.PIPELINE_PARALELO and tem_bot:
            # BLOCO 3: validador ‖ pagamentos fase 1; depois pagamentos fase 2.
            def _pag(fase: str) -> Etapa:
                return Etapa(f"PAGAMENTOS-{fase}", [sys.executable, "bot_pagamentos.py", "--fase", fase],
                             config.PASTA, [PERFIL_PAGAMENTOS], central,
                             limite_inatividade=config.PIPELINE_INATIVIDADE_PAGAMENTOS_S)
            log.info("⇉ validador e pagamentos (fase 1) AO MESMO TEMPO — PIPELINE_PARALELO=1")
            pag1 = _pag("1")
            res: dict[str, int] = {}
            fio = threading.Thread(target=lambda: res.__setitem__("pag1", pag1.rodar()), name="pagamentos-1")
            fio.start()
            etapas["validador"] = (val, val.rodar())
            fio.join()
            etapas["pagamentos"] = (pag1, res.get("pag1", -1))
            pag2 = _pag("2")  # só depois do validador: o relatório do portal já traz as aprovações
            etapas["pagamentos_2"] = (pag2, pag2.rodar())
        else:
            etapas["validador"] = (val, val.rodar())

        if "pagamentos" in etapas:
            pass  # já rodou em paralelo (acima)
        elif config.PIPELINE_PAGAR:
            if not (config.PASTA / "bot_pagamentos.py").exists():
                log.error("✖ PAGAMENTOS — não achei bot_pagamentos.py em %s", config.PASTA)
                etapas["pagamentos"] = (None, -1)
            else:
                pag = Etapa("PAGAMENTOS", [sys.executable, "bot_pagamentos.py"], config.PASTA,
                            [PERFIL_PAGAMENTOS], central,
                            limite_inatividade=config.PIPELINE_INATIVIDADE_PAGAMENTOS_S)
                etapas["pagamentos"] = (pag, pag.rodar())
        else:
            log.info("⏸ PAGAMENTOS — desligado (PIPELINE_PAGAR=0 no .env). Nada foi pago.")
            central.escrever("PAGAMENTOS", "⏸ desligado (PIPELINE_PAGAR=0)")
            etapas["pagamentos"] = (None, None)

        relatorio = _relatorio_mais_recente()
        if relatorio:
            conf = Etapa("CONFERÊNCIA", [sys.executable, "conferir_com_equipe.py", str(relatorio), "--dia",
                         datetime.now().strftime("%Y-%m-%d")], config.PASTA, [], central)
            etapas["conferencia"] = (conf, conf.rodar())
        else:
            etapas["conferencia"] = (None, None)

        rodou = {k: v for k, v in etapas.items() if v[0] is not None or v[1] == -1}
        ok = all(c == 0 for _, c in rodou.values())
        log.info("PIPELINE concluído: %s", ", ".join(f"{k}={_situacao(e, c)}" for k, (e, c) in etapas.items()))
        central.escrever("PIPELINE", f"{'✔' if ok else '✖'} rodada terminou")
        return 0 if ok else 1
    finally:
        try:
            _enviar_painel(rodada, inicio, etapas)
        except Exception as e:  # noqa: BLE001 — o painel nunca derruba o pipeline
            log.warning("⚠️  painel não enviado: %s", e)
        central.fechar()
        trava.__exit__()


def _enviar_painel(rodada: str, inicio: datetime, etapas: dict[str, tuple[Etapa | None, int | None]]) -> None:
    """Uma linha na aba Painel da planilha (via n8n): a rodada inteira num lugar só."""
    import registro as rg

    val_resumo: dict[str, Any] = {}
    try:
        val_resumo = json.loads(RESUMO_VALIDADOR.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    contagem = val_resumo.get("contagem", {})
    pag, _ = etapas.get("pagamentos", (None, None))
    pag2, _ = etapas.get("pagamentos_2", (None, None))  # só existe com PIPELINE_PARALELO=1
    numeros_pag = _numeros_pagamento((pag.linhas if pag else []) + (pag2.linhas if pag2 else [])) \
        if (pag or pag2) else {}
    primeiro_erro, onde = "", ""
    for nome, (etapa, _) in etapas.items():
        if etapa and etapa.primeiro_erro:
            primeiro_erro, onde = f"[{etapa.nome}] {etapa.primeiro_erro}", f"logs/central.log — procure {rodada}"
            break
    situacoes = {k: _situacao(e, c) for k, (e, c) in etapas.items()}
    geral = "OK" if all(s.startswith("OK") or s == "DESLIGADA" for s in situacoes.values()) else "COM PROBLEMA"
    if "pagamentos_2" in situacoes:  # paralelo: as duas fases numa coluna só
        situacoes["pagamentos"] = f"fase 1 {situacoes['pagamentos']} · fase 2 {situacoes.pop('pagamentos_2')}"
    fim = datetime.now()
    linha = {
        "Rodada": rodada, "Início": f"{inicio:%Y-%m-%d %H:%M:%S}", "Fim": f"{fim:%Y-%m-%d %H:%M:%S}",
        "Duração (min)": round((fim - inicio).total_seconds() / 60, 1), "Situação": geral,
        "Validador": situacoes.get("validador", ""), "Pagamentos": situacoes.get("pagamentos", ""),
        "Conferência": situacoes.get("conferencia", ""), "Modo": config.MODO,
        "Na fila": val_resumo.get("fila", ""), "Lidas": val_resumo.get("lidas", ""),
        "Aprovadas": contagem.get(rg.APROVADA, 0), "Aprovaria (sombra)": contagem.get(rg.SOMBRA, 0),
        "Para o humano": contagem.get(rg.HUMANO, 0), "Com erro (relê depois)": contagem.get(rg.ERRO, 0),
        "Aguardando aprovação": contagem.get(rg.APROVAR, 0),
        "Pagamentos tentados": numeros_pag.get("tentados", ""), "Cruzamento": numeros_pag.get("cruzamento", ""),
        "Primeiro erro": primeiro_erro[:400], "Onde olhar": onde,
    }
    rg.enviar_resumo([], [], [linha])


if __name__ == "__main__":
    sys.exit(main())
