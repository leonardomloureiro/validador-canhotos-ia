"""
VALIDADOR DE CANHOTOS — o maestro.

Um ciclo, por ETAPA (cada site é visitado uma vez por ciclo, não uma vez por canhoto):

  A. COLETAR   Portal de comprovantes: lê a fila; para cada ocorrência nova, abre, lê a tabela
               (CNPJ, embarcador, NF), baixa os documentos /img/<n> com a sessão.
  B. LER       n8n + Gemini: cada ocorrência vai para uma thread que manda os arquivos
               ao webhook, em paralelo com a coleta. Para no primeiro que trouxer a NF.
  C. DECIDIR   regras.py: NF no documento → aprova; CT-e ou ticket → TMS; resto → humano.
  D. TMS       só para quem precisa: um login, uma consulta por NF (com cache).
  E. APROVAR   Portal de comprovantes: reabre cada ocorrência pelo número, confere, clica em aprovar.
               No modo SOMBRA esta etapa só registra "aprovaria".

Comandos (rodar na raiz do projeto):
  python src/validador.py                         um ciclo, no MODO do .env
  python src/validador.py --modo sombra           força o modo deste ciclo
  python src/validador.py --parar-em coleta       só coleta e baixa (não chama o n8n)
  python src/validador.py --parar-em leitura      coleta + leitura + decisão sem TMS
  python src/validador.py --parar-em tms          tudo menos aprovar
  python src/validador.py --ocorrencia 710198     processa só esta (relê mesmo se já julgada)
  python src/validador.py --limite 5              no máximo 5 ocorrências novas neste ciclo
  python src/validador.py --relatorio 710198      histórico completo de uma ocorrência
  python src/validador.py --exportar saida.csv    tudo o que o robô já decidiu, para o Excel
  python src/validador.py --testar-n8n foto.jpg   manda um arquivo ao n8n e mostra a leitura
  python src/validador.py --testar-registro       manda uma linha de TESTE para a planilha

Detalhes em docs/OPERACAO.md.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests
from selenium.common.exceptions import WebDriverException

import config
import leitor_ia
import regras
import registro as rg
from navegador import ErroRobo, Navegador, abrir_chrome
from trava import OutroProcessoRodando as OutroCicloRodando
from trava import Trava as _TravaArquivo
from portal import OcorrenciaOcupada, Portal
from tms import Tms

log = logging.getLogger("validador")

# Abrir uma ocorrência no portal a tira da fila por alguns minutos. Ver _marcar_fora_da_fila.
CARENCIA_FORA_MIN = 20


# ═════════════════════════════════════════════════════════════════════════════
# Trava: um ciclo de cada vez
# ═════════════════════════════════════════════════════════════════════════════

def _esperar_avisando(segundos: float, motivo: str) -> None:
    """Espera longa que AVISA a cada minuto: o vigia do pipeline encerra etapa calada por 5 min."""
    fim = time.time() + segundos
    while (falta := fim - time.time()) > 0:
        time.sleep(min(60, falta))
        if fim - time.time() > 1:
            log.info("   … aguardando %s (faltam %.0fs)", motivo, fim - time.time())


class CicloAbortado(Exception):
    """
    A recuperação desistiu (internet fora por mais de RECUPERACAO_MAX_S, ou navegador caindo
    toda hora). NÃO é ErroRobo de propósito: não pode ser tratada como erro de UMA ocorrência
    (isso gastaria as tentativas de todas as que sobraram). Sobe até o ciclo, que termina; a
    próxima rodada continua de onde parou.
    """


class Trava(_TravaArquivo):
    """
    O Agendador de Tarefas pode disparar um ciclo novo enquanto o anterior ainda roda
    (TMS lento, por exemplo). Dois ciclos juntos abririam a mesma ocorrência duas vezes.
    A trava é um arquivo criado de forma atômica com o pid de quem a criou (ver trava.py).
    Fica órfã quando o ciclo é morto no meio (botão Parar, janela fechada, PC desligado):
    se o pid não existe mais, ela é removida na hora; se não der para saber, expira em
    TRAVA_MAX_MINUTOS.
    """

    def __init__(self) -> None:
        super().__init__(config.TRAVA, config.TRAVA_MAX_MINUTOS)

    def __enter__(self) -> "Trava":
        super().__enter__()
        if self.aviso:
            log.warning("⚠️  %s", self.aviso)
        return self


# ═════════════════════════════════════════════════════════════════════════════
# O ciclo
# ═════════════════════════════════════════════════════════════════════════════

class Ciclo:
    def __init__(self, modo: str, parar_em: str | None, limite: int, forcadas: list[int]):
        self.modo = modo
        self.parar_em = parar_em
        self.limite = limite
        self.forcadas = forcadas
        self.id = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.reg = rg.Registro(ciclo=self.id)
        self.nav_portal: Navegador | None = None
        self.portal: Portal | None = None
        self.nav_tms: Navegador | None = None
        self.para_aprovar: list[int] = []
        self.tocadas: set[int] = set()
        self.tipos: dict[int, str] = {}
        self.execucoes: dict[int, str] = {}
        self.lido: dict[int, str] = {}
        self.resolvidas: list[int] = []  # eram HUMANO e saíram da fila neste ciclo
        self.n_fila = 0
        self.n_ler = 0
        self.recuperacoes = 0

    # ── execução ─────────────────────────────────────────────────────────────

    def executar(self) -> int:
        inicio = time.time()
        log.info("═" * 72)
        log.info("CICLO %s — modo %s%s%s", self.id, self.modo,
                 f" — parando em '{self.parar_em}'" if self.parar_em else "",
                 f" — rodada {os.environ['PIPELINE_RODADA']}" if os.environ.get("PIPELINE_RODADA") else "")
        log.info("═" * 72)
        self.reg.evento(None, "ciclo", f"início modo={self.modo} parar_em={self.parar_em}")
        codigo = 0
        try:
            self.nav_portal = Navegador(abrir_chrome("portal"), "Portal de comprovantes")
            self.portal = portal = Portal(self.nav_portal)
            self._no_portal(lambda: self.portal.entrar(), "entrar no portal")
            fila = {int(x["id"]) for x in self._no_portal(lambda: self.portal.listar(), "ler a fila")}
            portal = self.portal

            if not self.forcadas and portal.lista_completa:
                self._marcar_fora_da_fila(fila)
            a_ler, a_aprovar = self._separar(fila)
            self.n_fila, self.n_ler = len(fila), len(a_ler)
            log.info("A LER: %s · A APROVAR (de ciclos anteriores): %s", len(a_ler), len(a_aprovar))

            fila_tms = self._coletar_e_ler(portal, a_ler)
            if self.parar_em in ("coleta", "leitura"):
                return 0

            if fila_tms:
                self._conferir_tms(fila_tms)
            if self.parar_em == "tms":
                return 0

            self._aprovar(portal, a_aprovar + self.para_aprovar)

        except Exception as e:  # noqa: BLE001 — o ciclo nunca morre calado
            codigo = 1
            log.exception("❌ FALHA GERAL DO CICLO: %s", e)
            self.reg.evento(None, "ciclo", f"falha geral: {type(e).__name__}: {e}")
            if self.nav_portal:
                self.nav_portal.evidencia(config.PASTA_LOGS / "falhas", f"ciclo_{self.id}")
        finally:
            for nav in (self.nav_tms, self.nav_portal):
                if nav:
                    nav.fechar()
            if not self.parar_em:  # ciclo de teste não polui a planilha
                pendencias = [rg.linha_pendencia(self.reg, o, self.lido.get(o, "")) for o in sorted(self.tocadas)
                              if (self.reg.obter(o) or {}).get("status") == rg.HUMANO]
                pendencias += [rg.linha_pendencia_resolvida(o) for o in self.resolvidas]
                # Estava na lista da analista (já foi HUMANO) e agora o robô aprovou (ex.: reaberta
                # quando a regra mudou): fecha a linha dela na aba Pendentes_Robo.
                for o in sorted(self.tocadas):
                    if (self.reg.obter(o) or {}).get("status") == rg.APROVADA and self.reg.con.execute(
                            "SELECT 1 FROM eventos WHERE ocorrencia=? AND etapa='status' AND resumo LIKE 'HUMANO%' "
                            "LIMIT 1", (o,)).fetchone():
                        pendencias.append({**rg.linha_pendencia_resolvida(o), "Situação": "RESOLVIDA (o robô aprovou)"})
                rg.enviar_resumo([rg.linha_resumo(self.reg, o, self.modo, self.tipos.get(o, ""),
                                                  self.execucoes.get(o, ""), self.lido.get(o, ""))
                                  for o in sorted(self.tocadas)], pendencias)
            apagadas = rg.limpar_dossies_antigos()
            if apagadas:
                log.info("   %s pasta(s) de dossiê com mais de %s dias apagada(s)", apagadas, config.RETENCAO_DIAS)
            outros = {k: q for k, q in rg.limpar_arquivos_antigos(self.reg.con).items() if q}
            if outros:
                log.info("   retenção de %s dias: apagados %s", config.RETENCAO_DIAS, outros)
            self._resumo_final(inicio)
            self.reg.fechar()
        return codigo

    # ── recuperação: navegador morto / internet caiu ───────────
    # Pedido do dono do processo: "se cair a internet ou parar de responder, recomeçar de onde parou,
    # relogando se precisar". Dentro do ciclo: espera a internet voltar (até
    # RECUPERACAO_MAX_S), reabre o Chrome, refaz o login e repete A MESMA ação uma vez.
    # O que já foi feito no ciclo está no banco; nada é refeito à toa.

    @staticmethod
    def _vivo(nav: Navegador | None) -> bool:
        if nav is None:
            return False
        try:
            _ = nav.driver.title
            return True
        except WebDriverException:
            return False

    def _esperar_internet(self, url: str) -> None:
        inicio = time.time()
        while True:
            try:
                requests.get(url, timeout=10)
                if time.time() - inicio > 1:
                    log.info("   internet de volta (%s alcançável) depois de %.0fs", url, time.time() - inicio)
                return
            except requests.RequestException:
                passou = time.time() - inicio
                if passou > config.RECUPERACAO_MAX_S:
                    raise CicloAbortado(f"sem acesso a {url} há {passou:.0f}s — desisto neste ciclo")
                log.warning("   sem acesso a %s — tentando de novo (%.0fs de %ss)", url, passou,
                            config.RECUPERACAO_MAX_S)
                time.sleep(15)

    def _contar_recuperacao(self, onde: str) -> None:
        self.recuperacoes += 1
        if self.recuperacoes > 5:
            raise CicloAbortado("mais de 5 recuperações de navegador neste ciclo — desisto (a próxima rodada continua)")
        self.reg.evento(None, "recuperacao", f"navegador reaberto ({onde}) — {self.recuperacoes}ª no ciclo")

    def _recuperar_portal(self, onde: str) -> None:
        self._contar_recuperacao(f"Portal de comprovantes: {onde}")
        log.warning("↻ Portal de comprovantes: o navegador parou de responder (%s) — reabrindo e relogando", onde)
        if self.nav_portal:
            self.nav_portal.fechar()
        self._esperar_internet(config.PORTAL_BASE)
        self.nav_portal = Navegador(abrir_chrome("portal"), "Portal de comprovantes")
        self.portal = Portal(self.nav_portal)
        self.portal.entrar()
        log.info("✅ Portal de comprovantes: recuperado, continuando de onde parou")

    def _recuperar_tms(self) -> Tms:
        self._contar_recuperacao("TMS")
        log.warning("↻ TMS: o navegador parou de responder — reabrindo e relogando")
        if self.nav_tms:
            self.nav_tms.fechar()
        self._esperar_internet(config.TMS_URL)
        self.nav_tms = Navegador(abrir_chrome("tms"), "TMS")
        tms = Tms(self.nav_tms)
        tms.entrar()
        log.info("✅ TMS: recuperada, continuando de onde parou")
        return tms

    def _no_portal(self, acao, onde: str):
        """Faz a ação no portal; se o navegador tiver morrido, recupera e faz de novo (1x)."""
        try:
            return acao()
        except WebDriverException:
            if self._vivo(self.nav_portal):
                raise  # navegador vivo: é erro da página, segue o tratamento normal
            self._recuperar_portal(onde)
            return acao()

    # ── separar o que fazer com cada ocorrência da fila ─────────────────────

    def _marcar_fora_da_fila(self, fila: set[int]) -> None:
        """
        Ocorrências que o robô conhecia e sumiram da fila sem ele aprovar: alguém resolveu à mão.

        CARÊNCIA: abrir uma ocorrência no portal a TIRA da fila por alguns minutos. As que
        o robô abre somem da fila logo depois e voltam minutos mais tarde. Sem carência, o robô marcava FORA_DA_FILA e relia tudo
        quando elas voltavam. Por isso só marca o que sumiu há mais de CARENCIA_FORA_MIN
        minutos desde a última vez que o robô mexeu na ocorrência.
        """
        limite = (datetime.now() - timedelta(minutes=CARENCIA_FORA_MIN)).strftime("%Y-%m-%d %H:%M:%S")
        for o in self.reg.com_status(rg.HUMANO, rg.SOMBRA, rg.APROVAR, rg.ERRO):
            if o["id"] not in fila and (o.get("atualizado") or "") < limite:
                if o["status"] == rg.HUMANO:
                    self.resolvidas.append(o["id"])
                self.reg.marcar(o["id"], rg.FORA_DA_FILA)

    def _separar(self, fila: set[int]) -> tuple[list[int], list[int]]:
        a_ler: list[int] = []
        a_aprovar: list[int] = []

        if self.forcadas:
            for o in self.forcadas:
                if o in fila:
                    a_ler.append(o)
                else:
                    log.warning("   ocorrência %s não está na fila do portal — ignorada", o)
            return a_ler, a_aprovar

        for o in sorted(fila):
            atual = self.reg.obter(o)
            status = atual["status"] if atual else None
            if status in (None, "NOVA", rg.ERRO, rg.FORA_DA_FILA):
                # FORA_DA_FILA de volta à fila = alguém devolveu; julga de novo.
                a_ler.append(o)
            elif status == rg.APROVAR or (status == rg.SOMBRA and self.modo == "ATIVO"):
                # Decisão já tomada. Ao passar de SOMBRA para ATIVO, o que o robô
                # "aprovaria" e continua na fila é aprovado agora, sem reler.
                a_aprovar.append(o)
            elif status == rg.APROVADA:
                self.reg.marcar(o, rg.HUMANO, "APROVADA_MAS_NA_FILA",
                                f"O robô aprovou em {atual['aprovado_em']}, mas a ocorrência continua na fila. "
                                "Conferir no portal.")
                self.tocadas.add(o)
            # HUMANO e SOMBRA (no modo SOMBRA): já julgadas, o robô não mexe.

        if self.limite > 0 and len(a_ler) > self.limite:
            log.info("   limite de %s por ciclo: %s ficam para o próximo", self.limite, len(a_ler) - self.limite)
            a_ler = a_ler[: self.limite]
        return a_ler, a_aprovar

    # ── A + B + C: coletar, ler, decidir ────────────────────────────────────

    def _coletar_e_ler(self, portal: Portal, a_ler: list[int]) -> list[tuple[int, regras.Decisao, str, Path]]:
        """
        A coleta (navegador) e a leitura (n8n) andam juntas: assim que uma ocorrência
        termina de baixar, a leitura dela já começa numa thread, enquanto o navegador
        abre a próxima. O navegador nunca fica parado esperando o Gemini.
        """
        fila_tms: list[tuple[int, regras.Decisao, str, Path]] = []
        leituras_pendentes: dict[Any, tuple[int, str, Path]] = {}
        assert self.nav_portal is not None

        with ThreadPoolExecutor(max_workers=config.IA_PARALELO) as pool:
            for o in a_ler:
                atual = self.reg.obter(o)
                pasta = rg.pasta_dossie(o, atual["dossie"] if atual else None)
                self.tocadas.add(o)
                try:
                    tela = self._no_portal(lambda: self.portal.abrir(o), f"abrir a {o}")
                except (ErroRobo, WebDriverException) as e:
                    self.nav_portal.evidencia(pasta, "erro_abrir")
                    self.reg.erro(o, "abrir", getattr(e, "mensagem", None) or f"{type(e).__name__}: {e}")
                    continue

                self.reg.registrar_tela(tela, pasta)
                rg.salvar_json(pasta, "tela.json", tela)
                self.nav_portal.evidencia(pasta, "tela_portal", html=False)

                problema = regras.checar_tela(tela)
                if problema:
                    if problema.regra == "SEM_ARQUIVO":
                        # HTML completo: é o que mostra onde o documento estava, se estava.
                        self.nav_portal.evidencia(pasta, "sem_arquivo")
                    self._decidido(o, problema, pasta)
                    continue

                nfs = regras.nfs_da_tela(tela)
                # Uma NF: texto (fluxo normal, com TMS). Várias: lista (regra 1b).
                numero_nf: str | list[str] = nfs[0] if len(nfs) == 1 else nfs
                baixados = []
                for arquivo in tela["arquivos"]:
                    try:
                        baixados.append(self._no_portal(lambda: self.portal.baixar(arquivo, pasta), f"baixar da {o}"))
                    except ErroRobo as e:
                        self.reg.evento(o, "baixar", f"arquivo {arquivo['id']}: {e.mensagem}")
                if len(baixados) < len(tela["arquivos"]):
                    self.reg.erro(o, "baixar", f"baixei {len(baixados)} de {len(tela['arquivos'])} arquivo(s)")
                    continue
                self.reg.evento(o, "baixar", f"{len(baixados)} arquivo(s)",
                                [{k: a[k] for k in ("id", "mime", "bytes", "sha256", "caminho")} for a in baixados])

                if self.parar_em == "coleta":
                    continue
                futuro = pool.submit(leitor_ia.ler_ocorrencia, o, numero_nf, baixados)
                leituras_pendentes[futuro] = (o, numero_nf, pasta)

            for futuro in as_completed(leituras_pendentes):
                o, numero_nf, pasta = leituras_pendentes[futuro]
                try:
                    resultados = futuro.result()
                except Exception as e:  # noqa: BLE001
                    self.reg.erro(o, "leitura IA", f"{type(e).__name__}: {e}")
                    continue
                decisao = self._registrar_leituras(o, numero_nf, pasta, resultados)
                if decisao is None:
                    continue
                if decisao.acao == regras.TMS:
                    rg.salvar_json(pasta, "decisao_previa.json", decisao.como_dict())
                    self.reg.evento(o, "decisao", f"precisa do TMS — {decisao.motivo}")
                    fila_tms.append((o, decisao, numero_nf, pasta))
                elif self.parar_em == "leitura":
                    rg.salvar_json(pasta, "decisao_previa.json", decisao.como_dict())
                    self.reg.evento(o, "decisao", f"[parar-em leitura] seria {decisao.acao} — {decisao.motivo}")
                else:
                    self._decidido(o, decisao, pasta)
        return fila_tms

    def _registrar_leituras(self, o: int, numero_nf: str | list[str], pasta: Path,
                            resultados: list[dict[str, Any]]) -> regras.Decisao | None:
        for r in resultados:
            extra = "_releitura" if r.get("releitura") else ""
            rg.salvar_json(pasta, f"ia_{r['arquivo_id']}{extra}.json", r)
            if r.get("ok"):
                tipos = ", ".join(d["tipo"] for d in r["leitura"]["documentos"]) or "nenhum documento"
                self.reg.evento(o, "leitura", f"arquivo {r['arquivo_id']}{' (releitura)' if extra else ''}: {tipos} "
                                f"(n8n {r.get('execucao_n8n') or '?'}, {r.get('duracao_s')}s)",
                                {"modelo": r.get("modelo"), "versao_prompt": r.get("versao_prompt"),
                                 "execucao_n8n": r.get("execucao_n8n"), "leitura": r["leitura"]})
            else:
                self.reg.evento(o, "leitura", f"arquivo {r['arquivo_id']}: {r.get('erro')}")

        lidos = [r for r in resultados if r.get("ok")]
        falhas = [r for r in resultados if not r.get("ok") and not r.get("pulado")]
        self.tipos[o] = ", ".join(sorted({d["tipo"] for r in lidos for d in r["leitura"]["documentos"]}))
        self.execucoes[o] = ", ".join(str(r.get("execucao_n8n")) for r in lidos if r.get("execucao_n8n"))
        self.lido[o] = rg.resumir_leituras(resultados)

        if isinstance(numero_nf, list):
            decisao = regras.decidir_varias_nfs(numero_nf, lidos)
        else:
            decisao = regras.decidir_documentos(numero_nf, lidos)
        if decisao.acao != regras.APROVAR and falhas:
            # Não se conclui "humano" com arquivo sem ler: o documento que faltou pode ser
            # justamente o que tem a NF. Tenta de novo no próximo ciclo.
            self.reg.erro(o, "leitura IA", f"{len(falhas)} arquivo(s) sem leitura: "
                          + "; ".join(f"{f['arquivo_id']}: {f.get('erro')}" for f in falhas))
            return None
        return decisao

    def _decidido(self, o: int, decisao: regras.Decisao, pasta: Path) -> None:
        rg.salvar_json(pasta, "decisao.json", {**decisao.como_dict(), "modo": self.modo, "quando": rg.agora(),
                                                "ciclo": self.id})
        if decisao.acao == regras.APROVAR:
            if self.modo == "ATIVO":
                self.reg.marcar(o, rg.APROVAR, decisao.regra, decisao.motivo)
                self.para_aprovar.append(o)
            else:
                self.reg.marcar(o, rg.SOMBRA, decisao.regra, f"[aprovaria] {decisao.motivo}")
        else:
            self.reg.marcar(o, rg.HUMANO, decisao.regra, decisao.motivo)
        log.info("   [%s] %s — %s", o, decisao.acao, decisao.motivo)

    # ── D: TMS ───────────────────────────────────────────────────────────────

    def _conferir_tms(self, fila_tms: list[tuple[int, regras.Decisao, str, Path]]) -> None:
        log.info("TMS: %s ocorrência(s) para conferir", len(fila_tms))
        try:
            self.nav_tms = Navegador(abrir_chrome("tms"), "TMS")
            tms = Tms(self.nav_tms)
            tms.entrar()
        except (ErroRobo, WebDriverException) as e:
            msg = getattr(e, "mensagem", None) or f"{type(e).__name__}: {e}"
            if self.nav_tms:
                self.nav_tms.evidencia(config.PASTA_LOGS / "falhas", f"tms_login_{self.id}")
            for o, *_ in fila_tms:
                self.reg.erro(o, "tms", f"não entrei no TMS: {msg}")
            return

        # Duas ocorrências com a mesma NF → uma consulta só.
        cache: dict[str, dict[str, Any]] = {}
        for o, previa, numero_nf, pasta in fila_tms:
            try:
                try:
                    resultado = cache.get(numero_nf) or tms.consultar_nf(numero_nf, pasta)
                except WebDriverException:
                    if self._vivo(self.nav_tms):
                        raise
                    tms = self._recuperar_tms()  # navegador do TMS morreu: reabre, reloga, tenta 1x
                    resultado = tms.consultar_nf(numero_nf, pasta)
                cache[numero_nf] = resultado
                rg.salvar_json(pasta, "tms.json", resultado)
                self.reg.evento(o, "tms", f"NF {numero_nf}: {resultado['status']}, "
                                f"{len(resultado['linhas'])} linha(s)", resultado)
                self._decidido(o, regras.decidir_tms(previa, resultado), pasta)
            except (ErroRobo, WebDriverException) as e:
                self.nav_tms.evidencia(pasta, "erro_tms")
                self.reg.erro(o, "tms", getattr(e, "mensagem", None) or f"{type(e).__name__}: {e}")
        self.nav_tms.fechar()
        self.nav_tms = None

    # ── E: aprovar ───────────────────────────────────────────────────────────

    def _aprovar(self, portal: Portal, ids: list[int]) -> None:
        ids = list(dict.fromkeys(ids))  # sem repetidos, na ordem
        if self.modo != "ATIVO" or not ids:
            return
        log.info("APROVAR: %s ocorrência(s)%s", len(ids),
                 f" (limite de {config.LIMITE_APROVACOES_POR_CICLO} por ciclo)" if config.LIMITE_APROVACOES_POR_CICLO else "")
        aprovadas = 0
        ocupadas: list[int] = []
        for o in ids:
            if config.LIMITE_APROVACOES_POR_CICLO and aprovadas >= config.LIMITE_APROVACOES_POR_CICLO:
                log.info("   limite de aprovações do ciclo atingido — o resto fica para o próximo")
                return
            resultado = self._aprovar_uma(portal, o)
            if resultado == "aprovada":
                aprovadas += 1
            elif resultado == "ocupada":
                ocupadas.append(o)

        # Rodadas de nova tentativa para as que o site não deixou abrir (reserva de "outro
        # usuário"): espera a reserva passar e tenta de novo, até OCUPADA_RODADAS vezes. O que
        # continuar ocupado fica decidido (SOMBRA/APROVAR) e volta no próximo ciclo, sem erro.
        for rodada in range(1, config.OCUPADA_RODADAS + 1):
            if not ocupadas or (config.LIMITE_APROVACOES_POR_CICLO and aprovadas >= config.LIMITE_APROVACOES_POR_CICLO):
                break
            ocupadas = self._ocupadas_ainda_na_fila(ocupadas)
            if not ocupadas:
                break
            espera = config.OCUPADA_ESPERA_S * rodada
            log.info("   %s ocorrência(s) ocupada(s) — rodada %s/%s em %ss",
                     len(ocupadas), rodada, config.OCUPADA_RODADAS, espera)
            _esperar_avisando(espera, "reserva das ocupadas passar")
            ainda: list[int] = []
            for o in ocupadas:
                if config.LIMITE_APROVACOES_POR_CICLO and aprovadas >= config.LIMITE_APROVACOES_POR_CICLO:
                    break
                resultado = self._aprovar_uma(portal, o)
                if resultado == "aprovada":
                    aprovadas += 1
                elif resultado == "ocupada":
                    ainda.append(o)
            ocupadas = ainda
        if ocupadas:
            log.info("   %s ocorrência(s) continuam ocupadas — ficam para o próximo ciclo", len(ocupadas))

    def _ocupadas_ainda_na_fila(self, ocupadas: list[int]) -> list[int]:
        """
        Antes de esperar mais uma rodada, confere se a ocupada ainda está na fila (caso
        712066: o robô ficou vários minutos retentando uma ocorrência que já tinha saído da fila).
        Ocupada E fora da fila = outro usuário está com ela ou já resolveu: não adianta esperar.
        Ela não é marcada como nada — se voltar para a fila, o próximo ciclo tenta aprovar.
        Se não der para ler a fila inteira, na dúvida continua tentando todas.
        """
        try:
            self.portal.recarregar_fila()
            fila = {int(x["id"]) for x in self._no_portal(lambda: self.portal.listar(), "ler a fila")}
        except (ErroRobo, WebDriverException) as e:
            log.warning("   não consegui ler a fila para conferir as ocupadas (%s) — sigo tentando", e)
            return ocupadas
        if not self.portal.lista_completa:
            return ocupadas
        for o in ocupadas:
            if o not in fila:
                log.info("   [%s] ⏭ saiu da fila (outro usuário está com ela ou já resolveu) — "
                         "não espero mais; se voltar, o próximo ciclo aprova", o)
                self.reg.evento(o, "aprovar", "ocupada e fora da fila — fica para o próximo ciclo")
        return [o for o in ocupadas if o in fila]

    def _aprovar_uma(self, portal: Portal, o: int) -> str:
        """Uma aprovação. Devolve 'aprovada', 'ocupada', 'humano', 'erro' ou 'pulada'."""
        atual = self.reg.obter(o)
        if not atual or atual["status"] not in (rg.APROVAR, rg.SOMBRA):
            return "pulada"
        pasta = rg.pasta_dossie(o, atual["dossie"])
        nf = regras.nf_da_tela(atual["nf"])["numero"]
        self.tocadas.add(o)
        # Trava: a decisão é refeita com as regras de AGORA antes do clique.
        refeita = rg.redecidir_do_dossie(pasta)
        if refeita is None or refeita.acao != regras.APROVAR:
            motivo = refeita.motivo if refeita else "dossiê incompleto para reconferir antes de aprovar"
            self.reg.marcar(o, rg.HUMANO, refeita.regra if refeita else "SEM_DOSSIE_PARA_APROVAR",
                            f"[reconferida antes de aprovar] {motivo}")
            log.info("   [%s] não aprovada: a decisão mudou com as regras atuais → humano", o)
            return "humano"
        try:
            r = self._no_portal(lambda: self.portal.aprovar(o, nf, pasta), f"aprovar a {o}")
            rg.salvar_json(pasta, "aprovacao.json", r)
            self.reg.marcar(o, rg.APROVADA, aprovado_em=r["aprovado_em"])
            log.info("   [%s] ✅ APROVADA", o)
            return "aprovada"
        except OcorrenciaOcupada as e:
            # Reserva de outro usuário: não é falha, não conta tentativa. Fica como estava
            # (SOMBRA/APROVAR) e volta depois — sempre com a reconferência de novo.
            self.reg.evento(o, "aprovar", e.mensagem)
            log.info("   [%s] ⏸ ocupada (reserva de outro usuário) — nenhum clique", o)
            return "ocupada"
        except (ErroRobo, WebDriverException) as e:
            self.reg.erro(o, "aprovar", getattr(e, "mensagem", None) or f"{type(e).__name__}: {e}")
            return "erro"

    # ── fim ──────────────────────────────────────────────────────────────────

    def _resumo_final(self, inicio: float) -> None:
        contagem: dict[str, int] = {}
        for o in self.tocadas:
            status = (self.reg.obter(o) or {}).get("status", "?")
            contagem[status] = contagem.get(status, 0) + 1
        texto = ", ".join(f"{k}: {v}" for k, v in sorted(contagem.items())) or "nada a fazer"
        log.info("🏁 CICLO %s concluído em %s — %s", self.id, rg.tempo_decorrido(inicio), texto)
        self.reg.evento(None, "ciclo", f"fim em {rg.tempo_decorrido(inicio)} — {texto}", contagem)
        # Para o Painel (pipeline.py lê este arquivo e manda a linha da rodada para a planilha).
        try:
            (config.PASTA_LOGS / "ultimo_ciclo.json").write_text(json.dumps({
                "ciclo": self.id, "rodada": os.environ.get("PIPELINE_RODADA", ""), "modo": self.modo,
                "fila": self.n_fila, "lidas": self.n_ler, "contagem": contagem,
                "recuperacoes": self.recuperacoes, "duracao": rg.tempo_decorrido(inicio)},
                ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


# ═════════════════════════════════════════════════════════════════════════════
# Linha de comando
# ═════════════════════════════════════════════════════════════════════════════

def _testar_n8n(caminho: str) -> int:
    """Manda um arquivo ao webhook e mostra a resposta. Não toca em site nenhum."""
    p = Path(caminho)
    conteudo = p.read_bytes()[:12]
    mime = ("application/pdf" if conteudo.startswith(b"%PDF") else
            "image/png" if conteudo.startswith(b"\x89PNG") else
            "image/webp" if conteudo[8:12] == b"WEBP" else "image/jpeg")
    try:
        r = leitor_ia.ler_arquivo({"id": "teste", "caminho": str(p), "mime": mime}, ocorrencia=0)
    except ErroRobo as e:
        print(f"ERRO: {e.mensagem}")
        return 1
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    return 0


def _testar_registro() -> int:
    """Manda UMA linha de teste ao workflow CANHOTO - REGISTRO. Não toca em site nenhum."""
    if not config.N8N_WEBHOOK_REGISTRO:
        print("ERRO: N8N_WEBHOOK_REGISTRO está vazio no .env")
        return 1
    linha = {c: "" for c in rg.COLUNAS_PLANILHA}
    linha.update(quando=rg.agora(), ciclo="teste", modo="TESTE", ocorrencia=0, status="TESTE",
                 motivo="Linha de teste do --testar-registro. Pode apagar.")
    pendencia = {c: "" for c in rg.COLUNAS_PENDENCIAS}
    pendencia.update({"Ocorrência": 0, "Situação": "TESTE", "Entrou na lista": rg.agora(),
                      "Por que ficou com você": "Linha de teste do --testar-registro. Pode apagar."})
    painel = {"Rodada": "TESTE", "Início": rg.agora(), "Fim": rg.agora(), "Situação": "TESTE",
              "Primeiro erro": "Linha de teste do --testar-registro. Pode apagar."}
    if rg.enviar_resumo([linha], [pendencia], [painel]):
        print("OK: o n8n aceitou. Confira a linha TESTE nas abas Log_Canhotos, Pendentes_Robo e Painel.")
        return 0
    print("ERRO: o n8n não aceitou (veja o aviso acima).")
    return 1


def _checar_fila() -> int:
    """
    Só LÊ a lista da fila do portal (não abre ocorrência nenhuma, então não reserva nada)
    e diz se alguma ocorrência que o robô marcou como APROVADA ainda está lá.
    """
    reg = rg.Registro()
    aprovadas = {o["id"]: o for o in reg.com_status(rg.APROVADA)}
    nav = Navegador(abrir_chrome("portal"), "Portal de comprovantes")
    try:
        portal = Portal(nav)
        portal.entrar()
        fila = {int(x["id"]) for x in portal.listar()}
    finally:
        nav.fechar()
        reg.fechar()
    ainda = sorted(o for o in aprovadas if o in fila)
    print(f"Fila do portal agora: {len(fila)} ocorrência(s).")
    print(f"Marcadas como APROVADA pelo robô: {len(aprovadas)} → fora da fila: {len(aprovadas) - len(ainda)}, "
          f"AINDA NA FILA: {len(ainda)}")
    for o in ainda:
        print(f"   ⚠️  {o} (NF {aprovadas[o]['nf']}, aprovada em {aprovadas[o]['aprovado_em']}) continua na fila")
    return 1 if ainda else 0


def _enviar_pendencias() -> int:
    """Manda para a aba Pendentes_Robo TODAS as ocorrências que estão com a analista hoje."""
    reg = rg.Registro()
    linhas = [rg.linha_pendencia(reg, o["id"]) for o in reg.com_status(rg.HUMANO)]
    reg.fechar()
    if not linhas:
        print("Nenhuma ocorrência com a analista agora.")
        return 0
    if rg.enviar_resumo([], linhas):
        print(f"OK: {len(linhas)} pendência(s) enviada(s) para a aba Pendentes_Robo.")
        return 0
    print("ERRO: o n8n não aceitou (veja o aviso acima).")
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validador de canhotos do portal")
    ap.add_argument("--modo", choices=["sombra", "ativo"], help="sobrepõe o MODO do .env neste ciclo")
    ap.add_argument("--parar-em", choices=["coleta", "leitura", "tms"], help="para o ciclo nesta etapa")
    ap.add_argument("--limite", type=int, default=config.LIMITE_POR_CICLO, help="máximo de ocorrências novas")
    ap.add_argument("--ocorrencia", type=int, action="append", default=[], help="processa só esta (pode repetir)")
    ap.add_argument("--relatorio", type=int, metavar="OCORRENCIA", help="mostra o histórico de uma ocorrência")
    ap.add_argument("--exportar", metavar="ARQUIVO.csv", help="exporta tudo o que o robô decidiu")
    ap.add_argument("--desde", default="", metavar="AAAA-MM-DD", help="com --exportar: só a partir desta data")
    ap.add_argument("--testar-n8n", metavar="ARQUIVO", help="manda um arquivo ao n8n e mostra a leitura")
    ap.add_argument("--testar-registro", action="store_true", help="manda uma linha de teste para a planilha")
    ap.add_argument("--checar-fila", action="store_true",
                    help="só lê a fila e diz se alguma APROVADA pelo robô continua lá")
    ap.add_argument("--enviar-pendencias", action="store_true",
                    help="manda para a aba Pendentes_Robo tudo o que está com a analista agora")
    args = ap.parse_args(argv)

    config.configurar_log()

    if args.relatorio:
        reg = rg.Registro()
        print(reg.relatorio(args.relatorio))
        reg.fechar()
        return 0
    if args.exportar:
        reg = rg.Registro()
        n = reg.exportar_csv(Path(args.exportar), args.desde)
        reg.fechar()
        print(f"{n} ocorrência(s) exportada(s) para {args.exportar}")
        return 0
    if args.testar_n8n:
        return _testar_n8n(args.testar_n8n)
    if args.testar_registro:
        return _testar_registro()
    if args.enviar_pendencias:
        return _enviar_pendencias()
    if args.checar_fila:
        return _checar_fila()

    modo = (args.modo or config.MODO).upper()
    try:
        with Trava():
            return Ciclo(modo, args.parar_em, args.limite, args.ocorrencia).executar()
    except OutroCicloRodando as e:
        log.info("Outro ciclo já está rodando (%s) — saindo sem fazer nada.", e)
        return 0


if __name__ == "__main__":
    sys.exit(main())
