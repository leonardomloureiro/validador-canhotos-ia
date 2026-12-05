"""
TMS — consulta da viagem pela NF, para as regras 2 (CT-e) e 3 (ticket: motorista + placa).

É o mesmo caminho que a assistente faz e que o bot_pagamentos e o robô de complementares
já fazem: menu de viagens → consulta de viagens → Nº da nota → data inicial → Filtrar. O
validador só LÊ a tabela; não clica em viagem nenhuma e não altera nada no TMS.

Seletores (fictícios na vitrine) em seletores.py, seção TMS:
  · login, menu e filtro: os mesmos do bot_pagamentos.py;
  · leitura da tabela pelo FIM DO ID da célula (':numConhec', ':motorista', ':veiculo'),
    não pela posição da coluna: se o TMS inserir ou reordenar colunas, continua certo.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import config
import seletores as S
from navegador import ErroRobo, Navegador

log = logging.getLogger("tms")

# Todos os localizadores vêm de seletores.py (fictícios na vitrine).
SEL = {
    "login_usuario": S.TMS_LOGIN_USUARIO,
    "login_senha": S.TMS_LOGIN_SENHA,
    "login_entrar": S.TMS_LOGIN_ENTRAR,
    "menu_viagens": S.TMS_MENU_VIAGENS,
    "menu_emissao": S.TMS_SUBMENU_CONSULTA,
    "filtro_nf": S.TMS_FILTRO_NF,
    "filtro_data_ini": S.TMS_FILTRO_DATA_INI,
    "filtro_data_popup": S.TMS_FILTRO_DATA_POPUP,
    "cal_ano_anterior": S.TMS_CAL_ANO_ANTERIOR,
    "filtrar": S.TMS_FILTRAR,
}

# Marca as linhas e mensagens que já estão na tela ANTES de filtrar. Depois do filtro,
# só vale o que for novo. Sem isso, a tabela da busca anterior podia ser lida como
# resultado da busca atual durante o AJAX.
JS_MARCAR_ANTIGOS = S.js(r"""
document.querySelectorAll("{{TMS_TABELA_LINHAS_CSS}}, {{TMS_MENSAGEM_ERRO_CSS}}").forEach(e => e.dataset.velho = '1');
""")

JS_LER_RESULTADO = S.js(r"""
const tb = document.getElementById('{{TMS_TABELA_ID}}') || document.querySelector("{{TMS_TABELA_CSS}}");
const linhas = !tb ? [] : Array.from(tb.rows).filter(tr => !tr.dataset.velho).map(tr => {
  const o = {};
  tr.querySelectorAll('td[id]').forEach(td => { o[td.id.split(':').pop()] = td.innerText.trim(); });
  return o;
}).filter(o => o.numConhec !== undefined || o.motorista !== undefined);
const vazia = Array.from(document.querySelectorAll('{{TMS_MENSAGEM_ERRO_CSS}}'))
  .some(li => !li.dataset.velho && /consulta vazia/i.test(li.innerText));
const outrasMsgs = Array.from(document.querySelectorAll('{{TMS_MENSAGEM_ERRO_CSS}}'))
  .filter(li => !li.dataset.velho).map(li => li.innerText.trim()).filter(t => t);
const unica = Array.from(document.querySelectorAll('span'))
  .some(s => s.innerText && s.innerText.trim() === '{{TMS_TEXTO_ABA_FINANCEIRO}}' && s.offsetParent !== null);
const paginada = !!document.querySelector("{{TMS_PAGINADOR_CSS}}");
return {linhas: linhas, vazia: vazia, unica: unica, mensagens: outrasMsgs, paginada: paginada};
""")


class Tms:
    def __init__(self, nav: Navegador):
        self.nav = nav

    def entrar(self) -> None:
        if not (config.TMS_URL and config.TMS_USUARIO and config.TMS_SENHA):
            raise ErroRobo("TMS_URL/TMS_USUARIO (.env) ou TMS_SENHA (cofre) vazios", "login TMS")
        # Às vezes o TMS não carrega logo ao abrir o link (o dono do processo resolvia apertando
        # "recarregar"). O robô faz o mesmo: até 3 vezes, recarrega se não aparecer nem o
        # login nem o menu.
        self.nav.driver.get(config.TMS_URL)
        for tentativa in range(1, 4):
            self.nav.esperar_overlay()
            if self.nav.existe(SEL["menu_viagens"], timeout=4):
                log.info("✅ TMS: sessão recuperada pelo perfil do Chrome")
                return
            if self.nav.existe(SEL["login_usuario"], timeout=12):
                break
            log.warning("   TMS: a página de login não carregou — recarregando (%s/3)", tentativa)
            self.nav.evidencia(config.PASTA_LOGS / "falhas", f"tms_nao_carregou_{tentativa}")
            self.nav.driver.refresh()
        else:
            raise ErroRobo("O TMS não carregou a página de login depois de 3 recarregamentos", "login TMS")
        self.nav.preencher(SEL["login_usuario"], config.TMS_USUARIO, "usuário", sensivel=True)
        campo = self.nav.buscar(SEL["login_senha"], visivel=True, nome="senha")
        campo.clear()
        campo.send_keys(config.TMS_SENHA)  # direto, para a senha não ir para o log
        self.nav.clicar(SEL["login_entrar"], "Entrar")
        if not self.nav.existe(SEL["menu_viagens"], timeout=25):
            raise ErroRobo("Login no TMS não concluído — o menu de viagens não apareceu", "login TMS")
        log.info("✅ TMS: login concluído")

    def _ir_para_emissao(self) -> None:
        self.nav.clicar(SEL["menu_viagens"], "menu de viagens")
        time.sleep(0.4)  # o menu do TMS anima antes de aceitar clique
        self.nav.clicar(SEL["menu_emissao"], "consulta de viagens")
        self.nav.buscar(SEL["filtro_nf"], timeout=25, nome="campo Nº Nota")

    def _data_inicial(self) -> None:
        """
        Data inicial = 01/01 de (ano - TMS_ANOS_PARA_VOLTAR). Digitar é mais estável que
        navegar no calendário; o calendário fica de reserva (mesma estratégia do robô de
        complementares).
        """
        data = f"01/01/{datetime.now().year - config.TMS_ANOS_PARA_VOLTAR}"
        el = self.nav.buscar(SEL["filtro_data_ini"], timeout=5, obrigatorio=False)
        if el is not None:
            self.nav.js("arguments[0].removeAttribute('readonly');", el)
            self.nav.preencher(SEL["filtro_data_ini"], data, "data inicial")
            if (el.get_attribute("value") or "").strip():
                return
        log.info("   TMS: digitar a data não funcionou — usando o calendário")
        self.nav.clicar(SEL["filtro_data_popup"], "calendário")
        for _ in range(config.TMS_ANOS_PARA_VOLTAR):
            self.nav.clicar(SEL["cal_ano_anterior"], "ano anterior")
        dia = self.nav.js(S.js("""
            const c = Array.from(document.querySelectorAll("{{TMS_CAL_DIA_CLICAVEL_CSS}}"))
              .find(td => td.offsetParent !== null && /^\\d+$/.test(td.innerText.trim()));
            if (c) { c.click(); return c.innerText.trim(); } return null;
        """))
        if not dia:
            raise ErroRobo("Nenhum dia clicável no calendário do TMS", "data inicial")
        self.nav.esperar_overlay()

    def consultar_nf(self, numero_nf: str, pasta_evidencia: Path) -> dict[str, Any]:
        """
        Filtra a consulta de viagens pela NF e devolve:
          {status: OK | VAZIA | VIAGEM_UNICA, linhas: [{numConhec, motorista, veiculo, ...}],
           mensagens, paginada, evidencia, consultado_em}
        Todas as colunas da linha vão para o dossiê, não só as que a regra usa.
        """
        self._ir_para_emissao()
        self.nav.preencher(SEL["filtro_nf"], numero_nf, "Nº Nota")
        self._data_inicial()
        self.nav.js(JS_MARCAR_ANTIGOS)
        self.nav.clicar(SEL["filtrar"], "Filtrar")

        def respondeu() -> dict[str, Any] | None:
            r = self.nav.js(JS_LER_RESULTADO)
            return r if (r["linhas"] or r["vazia"] or r["unica"]) else None

        try:
            r = self.nav.esperar_ate(respondeu, timeout=40, intervalo=0.5,
                                     descricao=f"o resultado da NF {numero_nf} no TMS")
        except ErroRobo:
            self.nav.evidencia(pasta_evidencia, f"tms_sem_resposta_nf_{numero_nf}")
            raise

        status = "OK" if r["linhas"] else ("VAZIA" if r["vazia"] else "VIAGEM_UNICA")
        if r["paginada"]:
            log.warning("   TMS: a tabela da NF %s tem paginação — só a primeira página foi lida", numero_nf)
        evid = self.nav.evidencia(pasta_evidencia, f"tms_nf_{numero_nf}", html=False)
        log.info("   TMS: NF %s → %s, %s linha(s)", numero_nf, status, len(r["linhas"]))
        return {**r, "status": status, "nf": numero_nf, "evidencia": evid,
                "consultado_em": time.strftime("%Y-%m-%d %H:%M:%S")}
