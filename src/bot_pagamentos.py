"""
BOT DE PAGAMENTOS — paga o saldo do frete no TMS depois que o canhoto foi aprovado.

Fluxo (main, ou --fase 1 / --fase 2 quando chamado pelo pipeline):
  1. lê a fila de pagamentos (Google Sheets, via API em Apps Script com token);
  2. baixa o relatório de viagens (BI) e o relatório de canhotos aprovados do portal;
  3. cruza NF + CT-e + embarcador (cruzamento_dados.py) e sobe as viagens novas para a fila;
  4. para cada linha pendente: abre a viagem no TMS, confere CT-e, status do conhecimento,
     saldo, adiantamento e parcela única, e só então clica em Pagar.

Travas de segurança do pagamento: uma parcela por vez (mais de uma → pessoa), CT-e do TMS igual
ao da planilha, aviso de "pagamento pendente" respeitado antes e depois do clique, e uma NF
nunca é repetida automaticamente depois que o botão Pagar foi clicado.
"""
import os
import time
import logging
import re
import glob
import json
import queue
import threading
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select
from selenium.common.exceptions import (StaleElementReferenceException, NoSuchElementException,
                                        ElementNotInteractableException, TimeoutException)
from selenium.webdriver.common.keys import Keys
from datetime import datetime

# config: .env + cofre (senhas/tokens) + HTTPS sempre conferido (tls) — nessa ordem
import config
import planilha_api
import seletores as S
import trava
from relatorio_viagens import RelatorioViagensBot
from portal_relatorio import PortalRelatorioBot
from cruzamento_dados import MotorCruzamento

logger = logging.getLogger("PagamentoBot")

# Downloads (relatórios) e arquivos de estado ficam em dados/ — nunca ao lado do código.
DIRETORIO_DOWNLOADS = str(config.PASTA_DOWNLOADS)
TRAVA_PAGAMENTOS = config.PASTA_DADOS / "pagamentos.lock"

URL_TMS = config.TMS_URL
USUARIO = config.TMS_USUARIO
SENHA = config.TMS_SENHA                                 # cofre
# Aba de meios de pagamento: código da operação de cartão e tipo de favorecido usados no pagamento.
# Na versão original eram constantes no código; na vitrine vêm do .env.
CARTAO_OPERACAO = os.getenv("PAG_CARTAO_OPERACAO", "").strip()
FAVORECIDO = os.getenv("PAG_FAVORECIDO", "").strip()

class BotPagamentoSelenium:
    def __init__(self):
        logger.info("Inicializando a engine blindada do Selenium...")
        chrome_options = Options()
        caminho_perfil = str(config.PASTA_PERFIS / "pagamentos")
        chrome_options.add_argument(f"--user-data-dir={caminho_perfil}")
        chrome_options.add_argument("--start-maximized")
        # Sem disfarce de automação nem User-Agent falso: o robô se apresenta como o Chrome que é.
        chrome_options.page_load_strategy = 'eager'

        # Selenium 4.6+ baixa/gerencia o chromedriver sozinho (sem webdriver_manager).
        self.driver = webdriver.Chrome(options=chrome_options)
        self.wait = WebDriverWait(self.driver, 20)

        self.aba_atual = "N/A"
        self.alerta_cte = ""

    # --- FUNÇÕES BASE COM RASTREABILIDADE (TRACE) ---
    def _esperar_click_js(self, by, seletor, desc=""):
        alvo = desc if desc else seletor
        logger.info(f"[TRACE] Iniciando clique em: {alvo}")
        try:
            elemento = self.wait.until(EC.presence_of_element_located((by, seletor)))
            self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", elemento)
            time.sleep(0.1)
            self.driver.execute_script("arguments[0].click();", elemento)
            logger.info(f"[TRACE] Clique concluído com sucesso: {alvo}")
            return elemento
        except Exception as e:
            logger.error(f"🚨 [TRACE] Falha ao tentar clicar em {alvo}. Detalhe: {e}")
            raise

    def _esperar_visivel(self, by, seletor, desc=""):
        alvo = desc if desc else seletor
        logger.info(f"[TRACE] Aguardando elemento ficar visível: {alvo}")
        try:
            elemento = self.wait.until(EC.visibility_of_element_located((by, seletor)))
            logger.info(f"[TRACE] Elemento carregado e visível: {alvo}")
            return elemento
        except Exception as e:
            logger.error(f"🚨 [TRACE] Elemento não apareceu na tela: {alvo}. Detalhe: {e}")
            raise

    def _preencher_campo(self, elemento, texto, desc=""):
        logger.info(f"[TRACE] Preenchendo {desc}...")
        try:
            elemento.clear()
            elemento.send_keys(texto)
            logger.info(f"[TRACE] {desc} preenchido.")
        except Exception as e:
            logger.error(f"🚨 [TRACE] Falha ao preencher {desc}. Detalhe: {e}")
            raise

    def _blur_js(self):
        try:
            self.driver.execute_script("document.body.click();")
            logger.info("[TRACE] Clique global (Blur) executado.")
        except Exception: pass

    def _forcar_eventos_jsf(self, elemento):
        logger.info("[TRACE] Forçando eventos JSF (Change/Blur)...")
        self.driver.execute_script("""
            arguments[0].dispatchEvent(new Event('change', {bubbles: true}));
            arguments[0].dispatchEvent(new Event('blur', {bubbles: true}));
        """, elemento)

    # --- FLUXO DE TRABALHO ---
    def login(self):
        logger.info(f"Acessando portal: {URL_TMS}")
        self.driver.get(URL_TMS)
        time.sleep(2)

        # Às vezes o TMS não carrega ao abrir o link e só volta apertando "recarregar"
        # Recarrega até 3 vezes se não aparecer nem o login nem o menu.
        for tentativa in range(1, 4):
            if self.driver.find_elements(*S.TMS_MENU_VIAGENS_SIMPLES) or \
                    self.driver.find_elements(*S.TMS_LOGIN_USUARIO_CSS):
                break
            time.sleep(8)
            if self.driver.find_elements(*S.TMS_MENU_VIAGENS_SIMPLES) or \
                    self.driver.find_elements(*S.TMS_LOGIN_USUARIO_CSS):
                break
            logger.warning(f"TMS não carregou a página de login — recarregando ({tentativa}/3)")
            self.driver.refresh()
            time.sleep(3)

        try:
            if self.driver.find_elements(*S.TMS_MENU_VIAGENS_SIMPLES):
                logger.info("Sessão recuperada via Cookies. Pulando Login!")
                return
        except Exception: pass

        campo_usuario = self._esperar_visivel(*S.TMS_LOGIN_USUARIO_CSS, "Campo Usuário")
        self._preencher_campo(campo_usuario, USUARIO, "Campo Usuário")

        campo_senha = self._esperar_visivel(*S.TMS_LOGIN_SENHA_CSS, "Campo Senha")
        self._preencher_campo(campo_senha, SENHA, "Campo Senha")

        self._esperar_click_js(*S.TMS_LOGIN_ENTRAR_CSS, "Botão Entrar")
        logger.info("Login realizado com sucesso.")
        time.sleep(2)

    def processar_pagamento(self, tarefa):
        row_idx = tarefa['row_index']
        embarcador_planilha = str(tarefa.get('embarcador', '')).strip()
        nfe_planilha = str(tarefa.get('nfe', '')).strip()
        cte_planilha = str(tarefa.get('cte', '')).strip()

        data_atual = datetime.now()
        meses_abrev = {1:"JAN", 2:"FEV", 3:"MAR", 4:"ABR", 5:"MAI", 6:"JUN", 7:"JUL", 8:"AGO", 9:"SET", 10:"OUT", 11:"NOV", 12:"DEZ"}
        self.aba_atual = f"TMS {meses_abrev[data_atual.month]} {data_atual.year}"
        self.alerta_cte = ""

        self.pagar_clicado = False
        logger.info(f"--- INICIANDO NF: {nfe_planilha} | CTE: {cte_planilha} ---")

        def limpar_razao_social(texto):
            t = str(texto).upper()
            t = re.sub(r'[^\w\s]', '', t)
            t = re.sub(r'\b(LTDA|SA|S A|ME|EPP|EI|EIRELI)\b', '', t)
            t = ' '.join(t.split())

            # --- ALIAS (APELIDO) PARA A CLIENTE NI ---
            if "CLIENTE NI" in t or "NI AGRO" in t or "COOPERATIVA CLIENTE NI" in t:
                return "CLIENTE NI"

            # --- ALIAS (APELIDO) PARA CLIENTE DELTA INDUSTRIA ---
            if "CLIENTE DELTA I INDUSTRIA" in t or "CLIENTE DELTA INDUSTRIA" in t:
                return "CLIENTE DELTA INDUSTRIA"

            # --- ALIAS (APELIDO) PARA CLIENTE PI OPERACOES ---
            if "CLIENTE PI OPERACOES" in t or "PI AGRO" in t:
                return "CLIENTE PI OPERACOES"

            # --- ALIAS (APELIDO) PARA A Cliente Eta ---
            if "CLIENTE ETA AGRONEGOCIO" in t or "CLIENTE ETA DO BRASIL" in t:
                return "CLIENTE ETA DO BRASIL"

            # --- ALIAS (APELIDO) PARA CLIENTE OMICRON (MARCA OMICRON é marca dela) ---
            if "MARCA OMICRON" in t or "CLIENTE OMICRON" in t:
                return "CLIENTE OMICRON"

            return t

        emb_plan_limpo = limpar_razao_social(embarcador_planilha)

        def executar_filtro_pesquisa():
            self._esperar_click_js(*S.TMS_MENU_VIAGENS_SIMPLES, "Menu de viagens")
            self._esperar_click_js(*S.TMS_SUBMENU_CONSULTA_SIMPLES, "Sub-menu consulta de viagens")
            time.sleep(1)

            campo_nf = self._esperar_visivel(*S.TMS_FILTRO_NF_CSS, "Filtro Número NF")
            self._preencher_campo(campo_nf, nfe_planilha, "Filtro Número NF")

            self._esperar_click_js(*S.TMS_FILTRO_DATA_POPUP_CSS, "Calendário Data Inicial")
            time.sleep(0.3)
            self._esperar_click_js(*S.TMS_CAL_VOLTAR, "Botão Voltar Mês (Calendário)")
            time.sleep(0.3)
            primeiro_dia = self.wait.until(EC.presence_of_element_located(S.TMS_CAL_DIA))
            self.driver.execute_script("arguments[0].click();", primeiro_dia)
            logger.info("[TRACE] Selecionado o primeiro dia no calendário.")
            time.sleep(0.3)
            self._blur_js()

            self._esperar_click_js(*S.TMS_FILTRAR_CSS, "Botão Filtrar")

            foi_direto = False
            achou_tabela = False
            consulta_vazia = False

            logger.info("[TRACE] Aguardando resposta do filtro (Processando tabela)...")
            for _ in range(30):
                if self.driver.find_elements(*S.TMS_ABA_FINANCEIRO):
                    foi_direto = True
                    break
                if self.driver.find_elements(*S.TMS_TABELA):
                    achou_tabela = True
                    break
                erros = self.driver.find_elements(*S.TMS_MENSAGEM_ERRO)
                if erros:
                    for e in erros:
                        if "Consulta vazia" in e.text:
                            consulta_vazia = True
                            break
                    if consulta_vazia:
                        break
                time.sleep(0.5)

            return foi_direto, achou_tabela, consulta_vazia

        foi_direto, achou_tabela, consulta_vazia = executar_filtro_pesquisa()

        if consulta_vazia:
            logger.warning("Alerta do TMS: Consulta vazia.")
            return "Consulta vazia, nenhuma informação encontrada.", self.aba_atual

        if not foi_direto and not achou_tabela:
            return "Erro: Nenhuma nota encontrada ou tela não carregou.", self.aba_atual

        cte_validado = False
        linhas_validas = []

        if foi_direto:
            logger.info("[TRACE] A pesquisa redirecionou direto para a Viagem Única.")
            campo_cte_interno = self._esperar_visivel(*S.TMS_CAMPO_CTE, "Campo CTE Interno")
            cte_site = campo_cte_interno.get_attribute("value").strip()

            try:
                inputs_texto = self.driver.find_elements(*S.TMS_CAMPOS_TEXTO)
                for inp in inputs_texto:
                    val = inp.get_attribute("value")
                    if val:
                        match = re.search(r"(\d{2}/\d{2}/\d{4})", val.strip())
                        if match:
                            data_obj = datetime.strptime(match.group(1), "%d/%m/%Y")
                            self.aba_atual = f"TMS {meses_abrev[data_obj.month]} {data_obj.year}"
                            logger.info(f"Data capturada direto da viagem: {match.group(1)} -> Aba Alvo: {self.aba_atual}")
                            break
            except Exception: pass

            if cte_site == cte_planilha:
                cte_validado = True
            else:
                self.alerta_cte = f"Atenção: NF vinculada a outro CTE no site ({cte_site})"
                return f"Erro: CTE divergente na viagem única. Planilha='{cte_planilha}' | Site='{cte_site}'", self.aba_atual
        else:
            logger.info("[TRACE] Tabela de viagens identificada. Lendo Remetentes/Destinatários...")
            celulas_rem = self.driver.find_elements(*S.TMS_CELULA_REMETENTE)
            celulas_dest = self.driver.find_elements(*S.TMS_CELULA_DESTINATARIO)
            nomes_vistos = []

            for i in range(len(celulas_rem)):
                rem_txt = celulas_rem[i].text.strip()
                dest_txt = celulas_dest[i].text.strip()
                nomes_vistos.append(f"R:{rem_txt} / D:{dest_txt}")

                rem_limpo = limpar_razao_social(rem_txt)
                dest_limpo = limpar_razao_social(dest_txt)

                # --- REGRA DE EXCEÇÃO: CLIENTE NI ---
                # Se a planilha exige CLIENTE NI, permitimos que CLIENTE XI AGRO ou CLIENTE ETA AGRONEGOCIO passem como ela (mesmo grupo)
                if emb_plan_limpo == "CLIENTE NI":
                    if "CLIENTE XI AGRO" in rem_limpo or "CLIENTE ETA AGRONEGOCIO" in rem_limpo:
                        rem_limpo = "CLIENTE NI"
                    if "CLIENTE XI AGRO" in dest_limpo or "CLIENTE ETA AGRONEGOCIO" in dest_limpo:
                        dest_limpo = "CLIENTE NI"
                # ---------------------------------

                if (rem_limpo in emb_plan_limpo or emb_plan_limpo in rem_limpo) or \
                   (dest_limpo in emb_plan_limpo or emb_plan_limpo in dest_limpo):

                    linha_tr = celulas_rem[i].find_element(*S.TMS_LINHA_DA_CELULA)
                    try:
                        frete_txt = linha_tr.find_element(*S.TMS_CELULA_FRETE).text.strip()
                        frete_valor = float(frete_txt.replace('.', '').replace(',', '.'))
                    except Exception:
                        frete_valor = 0.0

                    linhas_validas.append({
                        "indice_linha": i + 1,
                        "valor_frete": frete_valor
                    })

            if not linhas_validas:
                vistos = " | ".join(list(set(nomes_vistos)))
                return f"Divergência Embarcador: Nenhum Remetente/Destinatário bateu.", self.aba_atual

            linhas_validas.sort(key=lambda x: x["valor_frete"], reverse=True)

            for idx, tentativa in enumerate(linhas_validas):
                if idx > 0:
                    logger.info("Voltando ao filtro para tentar a próxima linha compatível...")
                    executar_filtro_pesquisa()
                    self.wait.until(EC.presence_of_element_located(S.TMS_TABELA))

                logger.info(f"Testando linha (Frete R$ {tentativa['valor_frete']})...")

                try:
                    xpath_linha = S.TMS_LINHA_XPATH.format(indice=tentativa['indice_linha'])
                    linha_inteira = self.driver.find_element(By.XPATH, xpath_linha)
                    match = re.search(r"(\d{2}/\d{2}/\d{4})", linha_inteira.text)
                    if match:
                        data_obj = datetime.strptime(match.group(1), "%d/%m/%Y")
                        self.aba_atual = f"TMS {meses_abrev[data_obj.month]} {data_obj.year}"
                        logger.info(f"Data capturada da tabela: {match.group(1)} -> Aba Alvo: {self.aba_atual}")
                except Exception: pass

                link_viagem = self.driver.find_element(By.XPATH, S.TMS_LINK_LINHA_XPATH.format(indice=tentativa['indice_linha']))
                logger.info(f"[TRACE] Clicando na linha da viagem ({tentativa['indice_linha']}).")
                self.driver.execute_script("arguments[0].click();", link_viagem)
                # Em vez de uma pausa fixa, espera o CT-e da viagem aparecer COM valor
                # (o TMS demora alguns segundos). Se não vier em 20 s, segue como antes.
                try:
                    WebDriverWait(self.driver, 20, ignored_exceptions=(StaleElementReferenceException,)).until(
                        lambda d: any((e.get_attribute("value") or "").strip()
                                      for e in d.find_elements(*S.TMS_CAMPO_CTE)
                                      if e.is_displayed()))
                except TimeoutException:
                    pass
                time.sleep(0.5)

                campo_cte_interno = self._esperar_visivel(*S.TMS_CAMPO_CTE, "Campo CTE Interno")
                cte_site = campo_cte_interno.get_attribute("value").strip()

                if cte_site == cte_planilha:
                    logger.info("CTE validado com sucesso!")
                    cte_validado = True
                    break
                else:
                    logger.warning(f"CTE não bateu nesta linha. Site='{cte_site}' x Planilha='{cte_planilha}'.")
                    if self.alerta_cte == "":
                        self.alerta_cte = f"Atenção: NF vinculada a outro CTE no site ({cte_site})"
                    else:
                        self.alerta_cte += f", ({cte_site})"

        if not cte_validado:
            return "Erro: CT-e não bateu em nenhuma linha validada", self.aba_atual

        # --- NOVA VERIFICAÇÃO: STATUS DO CONHECIMENTO ---
        logger.info("[TRACE] Verificando o Status do Conhecimento...")
        try:
            campo_status = self._esperar_visivel(*S.TMS_SELECT_SITUACAO, "Select de Status")
            select_status = Select(campo_status)
            valor_status = select_status.first_selected_option.get_attribute("value")
            texto_status = select_status.first_selected_option.text

            # "N" = Ativo | "F" = Canc. Fiscal
            if valor_status not in ["N", "F"]:
                logger.warning(f"Pagamento bloqueado! O status do conhecimento é '{texto_status}'.")
                return f"Erro: Conhecimento com status {texto_status}", self.aba_atual

            logger.info(f"Status '{texto_status}' permitido! Prosseguindo para o pagamento...")
        except Exception as e:
            logger.error(f"Falha ao tentar checar o status do conhecimento: {e}")
            return "Erro ao ler Status do Conhecimento", self.aba_atual
        # ------------------------------------------------

        self._esperar_click_js(*S.TMS_ABA_FINANCEIRO, "Aba Financeiro")
        self._esperar_click_js(*S.TMS_BOTAO_SOLICITAR_PAGAMENTO, "Botão abrir pagamento")

        campo_proprietario = self._esperar_visivel(*S.TMS_CAMPO_PROPRIETARIO, "Campo Proprietário")
        prop_nome_bruto = campo_proprietario.get_attribute("value")
        prop_nome_limpo = prop_nome_bruto.split('-')[0].strip()

        sucesso_salvar = False
        for tentativa in range(1, 4):
            logger.info(f"Preenchendo Fornecedor e Data (Tentativa {tentativa}/3)...")
            campo_saldo = self._esperar_visivel(*S.TMS_CAMPO_FORNECEDOR_SALDO, "Campo Saldo Fornecedor")
            time.sleep(1)

            if not campo_saldo.is_enabled():
                valor_atual = campo_saldo.get_attribute("value")
                if valor_atual and valor_atual.strip() != "":
                    logger.info(f"O campo Saldo Fornecedor já estava preenchido. Pulando gravação...")
                    sucesso_salvar = True
                    break
                else:
                    logger.warning("Campo Saldo está bloqueado, mas está vazio.")
                    return "Sem saldo para pagar", self.aba_atual

            campo_saldo.clear()
            campo_saldo.click()

            logger.info("[TRACE] Digitando o Fornecedor caractere por caractere (Turbo)...")
            for char in prop_nome_limpo:
                campo_saldo.send_keys(char)
                time.sleep(0.03)

            logger.info("[TRACE] Confirmando a seleção do fornecedor na caixa flutuante.")
            campo_saldo.send_keys(Keys.ENTER)
            self.wait.until(EC.presence_of_element_located(S.TMS_LISTA_AUTOCOMPLETAR))
            time.sleep(0.6)
            campo_saldo.send_keys(Keys.ARROW_DOWN)
            time.sleep(0.6)
            campo_saldo.send_keys(Keys.ENTER)
            time.sleep(0.5)

            self._esperar_click_js(*S.TMS_CAL_VENCIMENTO_SALDO, "Calendário Vencimento Saldo")
            time.sleep(0.3)
            self._esperar_click_js(*S.TMS_CAL_HOJE, "Botão Hoje (Vencimento)")

            self._esperar_click_js(*S.TMS_BOTAO_GRAVAR, "Botão Gravar Saldo")
            time.sleep(2)

            valor_salvo = self.driver.find_element(*S.TMS_CAMPO_FORNECEDOR_SALDO).get_attribute("value")

            if valor_salvo.strip() != "":
                logger.info("Fornecedor fixado com sucesso pelo sistema!")
                sucesso_salvar = True
                break
            else:
                logger.warning("O sistema apagou o fornecedor após salvar. Repetindo...")

        if not sucesso_salvar:
            return "Erro: Sistema apagou o fornecedor saldo.", self.aba_atual

        logger.info("Verificando status do adiantamento...")
        campo_adiant_forn = self._esperar_visivel(*S.TMS_CAMPO_FORNECEDOR_ADIANT, "Campo Adiantamento Fornecedor")
        campo_adiant_data = self._esperar_visivel(*S.TMS_CAMPO_DATA_ADIANT, "Campo Adiantamento Data")

        valor_adiant_forn = campo_adiant_forn.get_attribute("value").strip()
        valor_adiant_data = campo_adiant_data.get_attribute("value").strip()

        if not valor_adiant_forn or not valor_adiant_data:
            logger.warning("Sem Adiantamento (Mas o saldo já foi salvo!). Abortando pagamento...")
            return "Sem Adiantamento", self.aba_atual

        logger.info(f"Adiantamento confirmado. Prosseguindo...")

        self._esperar_click_js(*S.TMS_ABA_MEIOS_PAGAMENTO, "Aba Meios de Pagamento")

        self._selecionar_cartao_e_favorecido()

        self._esperar_click_js(*S.TMS_BOTAO_ABRIR_PARCELAS, "Botão abrir parcelas")
        time.sleep(1)

        logger.info("Aguardando tabela de duplicatas...")
        try:
            espera_curta = WebDriverWait(self.driver, 4)

            # TRAVA DE SEGURANÇA: Mapeia todas as linhas (tr) que apareceram na tabela
            linhas_duplicatas = espera_curta.until(EC.presence_of_all_elements_located(S.TMS_LINHAS_PARCELAS))
            # Conta de novo depois de um instante — se a tabela ainda estava
            # desenhando, a 2ª parcela pode aparecer depois da 1ª. Só decide com a contagem parada.
            for _ in range(5):
                time.sleep(0.7)
                recontagem = self.driver.find_elements(*S.TMS_LINHAS_PARCELAS)
                if len(recontagem) == len(linhas_duplicatas):
                    break
                linhas_duplicatas = recontagem
            qtd_parcelas = len(linhas_duplicatas)

            logger.info(f"[TRACE] O sistema carregou {qtd_parcelas} parcela(s) na tabela.")

            if qtd_parcelas > 1:
                logger.warning(f"Segurança ativada: {qtd_parcelas} parcelas encontradas. Abortando para verificação manual.")
                return "Verificar: Mais de uma parcela na tela", self.aba_atual

            # Se for exatamente 1 parcela, clica na primeira (índice 0)
            logger.info("[TRACE] Linha única de duplicata localizada, clicando nela.")
            self.driver.execute_script("arguments[0].click();", linhas_duplicatas[0])
            time.sleep(1)

        except Exception as e:
            logger.warning("Nenhuma linha de parcela encontrada (Abortado rapidamente).")
            return "Não foi encontrada parcela para pagamento", self.aba_atual

        historico_antes = self.driver.find_element(*S.TMS_CAMPO_LOG_PAGAMENTO).get_attribute("value")

        # Se o TMS JÁ avisa que o pagamento está Pendente / Em Processamento / Pago,
        # nem clica no Pagar.
        aviso = self._aviso_status_pagamento()
        if aviso:
            logger.warning(f"O TMS avisou antes do Pagar: '{aviso}' — não cliquei. {STATUS_PAG_PENDENTE}.")
            return STATUS_PAG_PENDENTE, self.aba_atual

        logger.info("Confirmando o botão Pagar...")
        self.pagar_clicado = True  # daqui em diante a NF NUNCA é repetida automaticamente
        self._esperar_click_js(*S.TMS_BOTAO_PAGAR, "Botão Final PAGAR")

        tempo_maximo = 120
        inicio_espera = time.monotonic()
        proximo_aviso = 10
        historico_depois = historico_antes

        logger.info("[TRACE] Lendo retorno do TMS de forma assíncrona...")
        # Confere a cada 0,5 s — mesma regra, só percebe a resposta antes.
        while time.monotonic() - inicio_espera < tempo_maximo:
            # A mensagem "Status de pagamento 'Pendente', 'Em Processamento' ou Pago"
            # pode vir JUNTO com a linha "Tentativa de pagamento" no histórico — e aí NÃO foi pago.
            aviso = self._aviso_status_pagamento()
            if aviso:
                logger.warning(f"O TMS avisou depois do Pagar: '{aviso}' → {STATUS_PAG_PENDENTE}")
                return STATUS_PAG_PENDENTE, self.aba_atual
            try:
                historico_depois = self.driver.find_element(*S.TMS_CAMPO_LOG_PAGAMENTO).get_attribute("value")
                if historico_depois != historico_antes:
                    logger.info(f"Resposta do TMS carregada com sucesso em {time.monotonic() - inicio_espera:.1f} segundos!")
                    break
            except Exception: pass

            time.sleep(0.5)
            if time.monotonic() - inicio_espera >= proximo_aviso:
                logger.info(f"TMS processando... ({proximo_aviso}s / {tempo_maximo}s)")
                proximo_aviso += 10

        # o aviso pode aparecer um instante depois do histórico: confere mais um pouco antes de
        # dar como pago
        for _ in range(4):
            time.sleep(0.5)
            aviso = self._aviso_status_pagamento()
            if aviso:
                logger.warning(f"O TMS avisou depois do Pagar: '{aviso}' → {STATUS_PAG_PENDENTE}")
                return STATUS_PAG_PENDENTE, self.aba_atual

        novo_historico = historico_depois.replace(historico_antes, "").strip()

        if "Tentativa de pagamento da parcela" in novo_historico:
            logger.info("Sucesso: Tentativa de pagamento confirmada.")
            return "Pagamento Realizado (Sucesso)", self.aba_atual
        else:
            logger.warning(f"Falha no pagamento: '{novo_historico}'")
            return "Erro: Falha na tentativa de pagamento", self.aba_atual

    def _selecionar_cartao_e_favorecido(self):
        """
        Aba de meios de pagamento: código da operação de cartão (PAG_CARTAO_OPERACAO) e tipo de
        favorecido (PAG_FAVORECIDO), ambos do .env.

        FIX: quase todo "CRASH DETECTADO" do log acontecia AQUI, logo
        depois de "Elemento carregado e visível: Select Favorecido". Ao trocar o cartão, o TMS
        redesenha o select do favorecido; o robô usava o elemento velho, o Selenium dava erro e o
        bot tratava como queda do TMS (60 s parado + login + fila do começo). Clicando à mão,
        funcionava. Agora busca os elementos de novo a cada tentativa, espera a opção do favorecido existir
        e confere o que ficou marcado. Até 3 tentativas; se nenhuma der, sobe como queda (aí sim
        entra o protocolo de recuperação de antes). Nada aqui paga: o Pagar só vem depois.
        """
        if not (CARTAO_OPERACAO and FAVORECIDO):
            raise ValueError("PAG_CARTAO_OPERACAO e PAG_FAVORECIDO precisam estar no .env")
        motivo = ""
        for tentativa in range(1, 4):
            try:
                sel_cartao = self._esperar_visivel(*S.TMS_SELECT_CARTAO, "Select Cartão")
                if Select(sel_cartao).first_selected_option.get_attribute("value") != CARTAO_OPERACAO:
                    Select(sel_cartao).select_by_value(CARTAO_OPERACAO)
                    self._forcar_eventos_jsf(sel_cartao)
                time.sleep(0.5)

                # espera o select do favorecido (re)desenhado, já com a opção P
                self.wait.until(lambda d: d.find_elements(
                    By.CSS_SELECTOR, S.TMS_OPCAO_FAVORECIDO_CSS.format(valor=FAVORECIDO)))
                sel_fav = self._esperar_visivel(*S.TMS_SELECT_FAVORECIDO, "Select Favorecido")
                Select(sel_fav).select_by_value(FAVORECIDO)
                self._forcar_eventos_jsf(sel_fav)
                time.sleep(0.5)

                # confere com elementos buscados de novo (o TMS pode ter redesenhado outra vez)
                cartao = Select(self.driver.find_element(*S.TMS_SELECT_CARTAO))
                fav = Select(self.driver.find_element(*S.TMS_SELECT_FAVORECIDO))
                cartao_ok = cartao.first_selected_option.get_attribute("value") == CARTAO_OPERACAO
                fav_ok = fav.first_selected_option.get_attribute("value") == FAVORECIDO
                if cartao_ok and fav_ok:
                    if tentativa > 1:
                        logger.info(f"Cartão e favorecido marcados na tentativa {tentativa}.")
                    return
                motivo = f"cartão ok={cartao_ok}, favorecido ok={fav_ok}"
                logger.warning(f"Cartão/Favorecido não ficaram marcados ({motivo}) — tentando de novo ({tentativa}/3)")
            except (StaleElementReferenceException, NoSuchElementException,
                    ElementNotInteractableException, TimeoutException) as e:
                motivo = type(e).__name__
                logger.warning(f"O TMS redesenhou a tela no Cartão/Favorecido ({motivo}) — tentando de novo ({tentativa}/3)")
            time.sleep(2)
        # 3 tentativas sem sucesso: aí trata como queda (palavra 'timeout' → protocolo de recuperação)
        raise Exception(f"timeout: Cartão/Favorecido não ficaram marcados após 3 tentativas ({motivo})")

    def _aviso_status_pagamento(self):
        """
        Texto do aviso vermelho do TMS "Status de pagamento 'Pendente', 'Em Processamento' ou
        Pago, por favor consulte o pagamento!" (mensagem de erro do TMS, S.TMS_MENSAGEM_ERRO), ou "" se não há.
        """
        try:
            for li in self.driver.find_elements(*S.TMS_MENSAGEM_ERRO):
                texto = (li.get_attribute("textContent") or "").strip()
                if "status de pagamento" in texto.lower():
                    return " ".join(texto.split())
        except Exception:
            pass
        return ""

    def voltar_ao_inicio(self):
        """
        Navegador vivo depois de um erro de tela: volta para o TMS e espera o menu.
        Se o TMS pedir login, faz o login (sem os 60 s e sem reabrir o Chrome).
        Devolve True se o menu de viagens apareceu.
        """
        try:
            _ = self.driver.title  # navegador morto levanta aqui
            self.driver.get(URL_TMS)
            for _ in range(20):
                if self.driver.find_elements(*S.TMS_MENU_VIAGENS_SIMPLES):
                    return True
                if self.driver.find_elements(*S.TMS_LOGIN_USUARIO_CSS):
                    self.login()
                    try:
                        WebDriverWait(self.driver, 15).until(
                            lambda d: d.find_elements(*S.TMS_MENU_VIAGENS_SIMPLES))
                        return True
                    except TimeoutException:
                        return False
                time.sleep(1)
        except Exception as e:
            logger.warning(f"Não deu para voltar ao menu do TMS ({type(e).__name__}).")
        return False

    def fechar(self):
        self.driver.quit()

# ----------------- INTEGRAÇÃO GOOGLE SHEETS -----------------
ErroPlanilha = planilha_api.ErroPlanilha
_chamar_planilha = planilha_api.chamar   # token + HTTPS conferido + timeout + resposta conferida


def buscar_pendentes():
    esperar_planilha()  # nunca lê a fila com atualização ainda a caminho
    logger.info("Verificando a fila no Sheets...")
    for tentativa in range(1, 5):
        try:
            dados = _chamar_planilha({"action": "get_pendentes"}, timeout=30)
            if not isinstance(dados, list):  # o Apps Script respondeu um aviso em vez da lista
                logger.error(f"❌ A planilha recusou a leitura da fila: {dados}. "
                             f"Se for 'nao_autorizado', o token do robô (Cofre) e o API_TOKEN do Apps Script não batem.")
                return []
            return dados
        except Exception as e:
            logger.warning(f"Falha ao ler a fila no Sheets (tentativa {tentativa}/4): {type(e).__name__}: {str(e)[:120]}")
            time.sleep(5)
    return []

# A atualização da linha vai para uma fila e é enviada em segundo plano, por UMA
# thread só (na ordem). O robô já começa a próxima NF enquanto o Sheets responde.
# Antes de LER a fila (buscar_pendentes), de INSERIR linhas (novas/rejeitadas) e no fim de cada
# passada, o robô espera todas as atualizações saírem — assim nunca relê uma linha já processada.
_fila_planilha = queue.Queue()
_trabalhador = None

def _trabalhar_planilha():
    while True:
        args = _fila_planilha.get()
        try:
            _atualizar_planilha_agora(*args)
        except Exception as e:
            logger.error(f"Erro ao atualizar a planilha (linha {args[0]}): {e}")
        finally:
            _fila_planilha.task_done()

def atualizar_planilha(row_index, status, nfe, cte, nome_aba_alvo, log_automacao=""):
    global _trabalhador
    if _trabalhador is None or not _trabalhador.is_alive():
        _trabalhador = threading.Thread(target=_trabalhar_planilha, daemon=True, name="planilha")
        _trabalhador.start()
    data_execucao_atual = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    _fila_planilha.put((row_index, status, nfe, cte, nome_aba_alvo, log_automacao, data_execucao_atual))

def esperar_planilha():
    pendentes = _fila_planilha.unfinished_tasks
    if pendentes:
        logger.info(f"Aguardando {pendentes} atualização(ões) da planilha terminarem...")
    _fila_planilha.join()

def _atualizar_planilha_agora(row_index, status, nfe, cte, nome_aba_alvo, log_automacao, data_execucao_atual):
    payload = {
        "action": "update_status",
        "row_index": row_index,
        "status": status,
        "log_automacao": log_automacao,
        "data_execucao": data_execucao_atual
    }

    for tentativa in range(1, 4):
        try:
            dados = _chamar_planilha(payload, timeout=15)
            if isinstance(dados, dict) and dados.get("status") == "success":
                logger.info(f"✅ Fila atualizada: Linha {row_index} (NF {nfe}) -> {status}")
                return
            else:
                time.sleep(5)
        except Exception:
            time.sleep(5)
    logger.error(f"❌ Não consegui atualizar a linha {row_index} (NF {nfe}) para '{status}' após 3 tentativas — "
                 f"ela continua pendente e volta na próxima leitura da fila.")

def enviar_novas_viagens_planilha(lista_novas):
    if not lista_novas:
        logger.info("Nenhuma viagem nova para inserir no Sheets.")
        return

    esperar_planilha()
    logger.info(f"Subindo {len(lista_novas)} novas viagens para o Google Sheets...")
    viagens_json = [{"embarcador": r['EMBARCADOR_MATCH_OK'], "cte": r['CTE_MATCH'], "nfe": r['NF_MATCH']} for r in lista_novas]

    try:
        _chamar_planilha({"action": "inserir_novas_viagens", "viagens": viagens_json}, timeout=60)
        logger.info("Viagens inseridas no Sheets com sucesso.")
    except Exception as e:
        logger.error(f"❌ Erro ao inserir novas viagens: {e}")

def enviar_rejeitadas_planilha(lista_rejeitadas):
    if not lista_rejeitadas:
        return

    esperar_planilha()
    logger.info(f"Enviando {len(lista_rejeitadas)} viagens não mapeadas para a Fila_Rejeitados...")
    try:
        _chamar_planilha({"action": "inserir_rejeitadas", "viagens": lista_rejeitadas}, timeout=60)
        logger.info("Rejeitadas inseridas com sucesso.")
    except Exception as e:
        logger.error(f"❌ Erro ao inserir rejeitadas: {e}")

# ----------------- "MAIS DE UMA PARCELA": SÓ UMA VEZ POR DIA -----------------
# Essas linhas dependem de outro robô pagar a parcela anterior. Antes eram conferidas em toda
# leitura da fila (início, depois do cruzamento e depois de cada queda). Agora: a linha que deu
# este resultado hoje não é conferida de novo até amanhã. Fica num arquivo local; não muda nada
# na planilha nem no Apps Script.
STATUS_UMA_VEZ_POR_DIA = "Verificar: Mais de uma parcela na tela"
ARQ_VISTAS_HOJE = os.path.join(config.PASTA_DADOS, "parcelas_vistas_hoje.json")

def _chave_tarefa(tarefa):
    return f"{str(tarefa.get('nfe', '')).strip()}_{str(tarefa.get('cte', '')).strip()}"

def _vistas_hoje():
    try:
        with open(ARQ_VISTAS_HOJE, encoding="utf-8") as f:
            dados = json.load(f)
        if dados.get("dia") == datetime.now().strftime("%Y-%m-%d"):
            return set(dados.get("chaves", []))
    except Exception:
        pass
    return set()

def _marcar_vista_hoje(tarefa):
    chaves = _vistas_hoje()
    chaves.add(_chave_tarefa(tarefa))
    try:
        trava.gravar_json(ARQ_VISTAS_HOJE, {"dia": datetime.now().strftime("%Y-%m-%d"), "chaves": sorted(chaves)})
    except Exception as e:
        logger.warning(f"Não consegui guardar a linha conferida hoje ({e}) — ela pode ser conferida de novo.")

def _sem_as_vistas_hoje(tarefas):
    vistas = _vistas_hoje()
    if not vistas or not tarefas:
        return tarefas
    ficam = [t for t in tarefas if _chave_tarefa(t) not in vistas]
    if len(ficam) < len(tarefas):
        logger.info(f"Pulando {len(tarefas) - len(ficam)} linha(s) '{STATUS_UMA_VEZ_POR_DIA}' já conferidas hoje (voltam amanhã).")
    return ficam

# ----------------- "PAGAMENTO PENDENTE": TENTA DE NOVO, COM INTERVALO -----------------
# Depois do Pagar, o TMS às vezes avisa "Status de pagamento 'Pendente', 'Em Processamento' ou
# Pago, por favor consulte o pagamento!" mesmo com a linha "Tentativa de pagamento" no histórico.
# Nesses casos NÃO foi pago: a linha vai para a planilha como "Pagamento Pendente" e volta para a
# fila. Para não insistir a cada passada (o TMS leva um tempo para liberar), a mesma viagem só é
# tentada de novo depois de REPETIR_PAG_PENDENTE_MIN minutos. Arquivo local, chave NF_CTE.
STATUS_PAG_PENDENTE = "Pagamento Pendente"
REPETIR_PAG_PENDENTE_MIN = int(os.getenv("REPETIR_PAG_PENDENTE_MIN", "60"))
ARQ_PAG_PENDENTES = os.path.join(config.PASTA_DADOS, "pagamentos_pendentes.json")

def _pag_pendentes():
    try:
        with open(ARQ_PAG_PENDENTES, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def _guardar_pag_pendentes(dados):
    try:
        trava.gravar_json(ARQ_PAG_PENDENTES, dados)
    except Exception as e:
        logger.warning(f"Não consegui guardar os pagamentos pendentes ({e}).")

def _anotar_resultado_pag(tarefa, status):
    """Pendente: guarda a hora da tentativa. Qualquer outro resultado: sai da lista."""
    dados = _pag_pendentes()
    chave = _chave_tarefa(tarefa)
    if status == STATUS_PAG_PENDENTE:
        item = dados.get(chave, {"desde": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "tentativas": 0})
        item["ultima"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        item["tentativas"] = item.get("tentativas", 0) + 1
        dados[chave] = item
    elif chave in dados:
        dados.pop(chave)
    else:
        return
    _guardar_pag_pendentes(dados)

def _sem_pag_pendentes_recentes(tarefas):
    dados = _pag_pendentes()
    if not dados or not tarefas:
        return tarefas
    limite = datetime.now().timestamp() - REPETIR_PAG_PENDENTE_MIN * 60
    def recente(t):
        item = dados.get(_chave_tarefa(t))
        if not item:
            return False
        try:
            return datetime.strptime(item["ultima"], "%Y-%m-%d %H:%M:%S").timestamp() > limite
        except Exception:
            return False
    ficam = [t for t in tarefas if not recente(t)]
    if len(ficam) < len(tarefas):
        logger.info(f"Pulando {len(tarefas) - len(ficam)} linha(s) '{STATUS_PAG_PENDENTE}' tentadas há menos de "
                    f"{REPETIR_PAG_PENDENTE_MIN} min (voltam depois).")
    return ficam

def _filtrar_fila(tarefas):
    return _sem_pag_pendentes_recentes(_sem_as_vistas_hoje(tarefas))

# ----------------- PROCESSAMENTO DA TMS (Com Resiliência Corrigida) -----------------
def processar_fila_na_tms(tarefas_iniciais):
    tarefas = _filtrar_fila(tarefas_iniciais)
    tentativas_reconexao = 0
    max_reconexao = 5

    while tarefas and tentativas_reconexao < max_reconexao:
        bot = BotPagamentoSelenium()
        try:
            try:
                bot.login()
            except Exception as e_login:
                logger.error(f"🚨 Falha no login (Site fora do ar?). Aguardando 60s... Detalhe: {str(e_login)[:50]}")
                time.sleep(60)
                raise Exception("CRASH_SITE")

            for tarefa in tarefas:
                nfe = tarefa['nfe']
                cte = tarefa['cte']
                aba = "N/A"
                bot.alerta_cte = ""

                repetiu_nf = False
                while True:
                  try:
                    status, aba = bot.processar_pagamento(tarefa)
                    if status == STATUS_UMA_VEZ_POR_DIA:
                        _marcar_vista_hoje(tarefa)
                    _anotar_resultado_pag(tarefa, status)
                    alerta = getattr(bot, 'alerta_cte', "")
                    atualizar_planilha(tarefa['row_index'], status, nfe, cte, aba, log_automacao=alerta)
                    tentativas_reconexao = 0
                    break

                  except Exception as e:
                      erro_str = str(e).lower()

                      # --- NOVO: VERIFICAÇÃO VISUAL DE TELA DE ERRO ---
                      # Se o site cair numa tela de erro clara (Bad Gateway ou bloqueio do proxy corporativo)
                      try:
                          texto_tela = bot.driver.find_element(*S.CORPO_DA_PAGINA).text.lower()
                          if "bad gateway" in texto_tela or "proxy" in texto_tela or "502" in texto_tela:
                              erro_str += " site crash proxy"
                      except Exception: pass

                      # --- DETECTOR DE QUEDA DA TMS / NAVEGADOR ---
                      palavras_crash = ["timeout", "disconnected", "unreachable", "no such window", "session", "refused", "target frame", "proxy", "bad gateway"]

                      # Se o erro for apenas o bloco genérico de Timeout do Selenium (Message: \n Stacktrace:)
                      erro_timeout_generico = "message:" in erro_str and "stacktrace:" in erro_str and "invalid element state" not in erro_str

                      if any(palavra in erro_str for palavra in palavras_crash) or erro_timeout_generico:
                          primeira_linha = (str(e).strip().splitlines() or [type(e).__name__])[0][:200]
                          logger.error(f"Erro que disparou a recuperação: {type(e).__name__}: {primeira_linha}")
                          # Navegador vivo e o Pagar ainda NÃO clicado → volta ao menu da
                          # TMS e repete ESTA NF uma vez, sem os 60 s, sem reabrir o Chrome e sem
                          # recomeçar a fila. Depois do Pagar, nunca repete (segue o protocolo antigo).
                          if not repetiu_nf and not getattr(bot, "pagar_clicado", False) and bot.voltar_ao_inicio():
                              repetiu_nf = True
                              logger.warning(f"↻ Erro de tela na NF {nfe} com o navegador vivo — voltei ao menu, tentando esta NF de novo (sem relogar).")
                              continue
                          logger.error(f"🚨 CRASH DETECTADO DURANTE A NF {nfe}. O TMS parou de responder!")
                          logger.info("Iniciando protocolo de recuperação: aguardando 60 segundos antes de retomar...")
                          time.sleep(60)
                          raise Exception("CRASH_SITE")

                      # --- ERROS COMUNS ---
                      # CORREÇÃO CRÍTICA: Removido o 'gethandleverif' daqui para não mascarar as quedas do site!
                      if "invalid element state" in erro_str:
                          mensagem_planilha = "Sem saldo para pagar"
                      else:
                          mensagem_planilha = f"Erro: {str(e)[:50]}"

                      aba_resgate = getattr(bot, 'aba_atual', "N/A")
                      alerta_resgate = getattr(bot, 'alerta_cte', "")

                      logger.error(f"Erro sistêmico na NF {nfe}: {str(e)}")
                      atualizar_planilha(tarefa['row_index'], mensagem_planilha, nfe, cte, aba_resgate, log_automacao=alerta_resgate)
                      break

                logger.info("Processo finalizado. Preparando para a próxima linha...")

            break

        except Exception as outer_e:
            if str(outer_e) == "CRASH_SITE":
                tentativas_reconexao += 1
                logger.warning(f"🔄 Reiniciando o motor do robô... (Tentativa de recuperação {tentativas_reconexao}/{max_reconexao})")

                tarefas = _filtrar_fila(buscar_pendentes())
                if not tarefas:
                    logger.info("A fila já foi esvaziada durante a queda.")
                    break
            else:
                logger.error(f"❌ Erro fatal inesperado: {outer_e}")
                break
        finally:
            esperar_planilha()
            try:
                bot.fechar()
            except Exception: pass

# ----------------- MAESTRO (ORQUESTRADOR) -----------------
def pegar_arquivo_mais_recente(extensao):
    arquivos = glob.glob(os.path.join(DIRETORIO_DOWNLOADS, f"*{extensao}"))
    if not arquivos: return None
    return max(arquivos, key=os.path.getmtime)

def limpar_downloads_antigos():
    logger.info("Realizando faxina de arquivos antigos...")
    for extensao in ["*.csv", "*.xlsx"]:
        for arquivo in glob.glob(os.path.join(DIRETORIO_DOWNLOADS, extensao)):
            try:
                os.remove(arquivo)
            except Exception: pass

def baixar_gestao_viagem():
    bot_gestao = RelatorioViagensBot()
    try:
        bot_gestao.extrair_relatorio()
    finally:
        if hasattr(bot_gestao, 'driver'): bot_gestao.driver.quit()

def baixar_portal_e_cruzar():
    bot_ok = PortalRelatorioBot()
    try:
        bot_ok.extrair_relatorio()
    finally:
        if hasattr(bot_ok, 'driver'): bot_ok.driver.quit()

    caminho_gestao = pegar_arquivo_mais_recente(".csv")
    caminho_ok = pegar_arquivo_mais_recente(".xlsx")

    if not caminho_gestao or not caminho_ok:
        logger.error("Arquivos de extração não encontrados!")
        return

    motor = MotorCruzamento(caminho_ok, caminho_gestao)
    # O MotorAgora devolve DUAS variáveis:
    df_final, df_rejeitadas = motor.executar_cruzamento()
    enviar_novas_viagens_planilha(df_final)
    enviar_rejeitadas_planilha(df_rejeitadas) # Salva o lixo na aba separada

def executar_pipeline_extracao():
    logger.info("=== INICIANDO FASE DE EXTRAÇÃO E CRUZAMENTO ===")
    limpar_downloads_antigos()

    try:
        baixar_gestao_viagem()
        baixar_portal_e_cruzar()
    except Exception as e:
        logger.error(f"Erro grave na extração/cruzamento: {e}")

def pagar_pendentes(momento):
    tarefas = buscar_pendentes()
    if tarefas:
        logger.info(f"Foram encontradas {len(tarefas)} tarefas pendentes na fila ({momento}). Processando...")
        processar_fila_na_tms(tarefas)
    else:
        logger.info(f"A fila está vazia ({momento}).")
    return tarefas

def main():
    # 1. OLHA A PLANILHA PRIMEIRO (Passivo)
    tarefas_iniciais = buscar_pendentes()

    if tarefas_iniciais:
        logger.info(f"Foram encontradas {len(tarefas_iniciais)} tarefas pendentes na fila. Limpando a fila primeiro...")
        processar_fila_na_tms(tarefas_iniciais)
    else:
        logger.info("A fila já está vazia. Nenhuma pendência antiga.")

    # 2. BUSCA NOVIDADES (Extração + Cruzamento)
    executar_pipeline_extracao()

    # 3. OLHA A PLANILHA DE NOVO (Novidades)
    tarefas_novas = buscar_pendentes()
    if tarefas_novas:
        logger.info(f"Foram inseridas {len(tarefas_novas)} novas tarefas na planilha. Iniciando os pagamentos das novidades...")
        processar_fila_na_tms(tarefas_novas)
    else:
        logger.info("=== PROCESSO TOTALMENTE CONCLUÍDO. NÃO HÁ MAIS NADA A PAGAR ===")

# ----------------- FASES (pipeline em paralelo) -----------------
# O Pipeline de Canhotos roda o validador e a FASE 1 AO MESMO TEMPO, e a FASE 2 depois que os
# dois terminam. Rodar este arquivo SEM --fase continua fazendo tudo, como sempre (main acima).
#   FASE 1: paga as pendentes da planilha + baixa o relatório de viagens (painel de BI).
#           Não usa o portal (quem está nele é o validador).
#   FASE 2: baixa o relatório do portal (já com as aprovações do validador), cruza com o
#           relatório de viagens da fase 1 e paga as novas.
IDADE_MAX_GESTAO_S = 3 * 3600  # relatório de viagens mais velho que isso é baixado de novo na fase 2

def fase_1():
    logger.info("=== FASE 1: pendentes da planilha + relatório de viagens ===")
    pagar_pendentes("fase 1")
    logger.info("Realizando faxina de arquivos antigos...")
    for extensao in ["*.csv", "*.xlsx"]:
        for arquivo in glob.glob(os.path.join(DIRETORIO_DOWNLOADS, extensao)):
            try: os.remove(arquivo)
            except Exception: pass
    try:
        baixar_gestao_viagem()
    except Exception as e:
        logger.error(f"Erro ao baixar o relatório de viagens na fase 1: {e} — a fase 2 baixa de novo.")
    logger.info("=== FASE 1 CONCLUÍDA ===")

def fase_2():
    logger.info("=== FASE 2: relatório do portal + cruzamento + pagar as novas ===")
    # só o .xlsx antigo sai — o relatório de viagens (.csv) da fase 1 é usado no cruzamento
    for arquivo in glob.glob(os.path.join(DIRETORIO_DOWNLOADS, "*.xlsx")):
        try: os.remove(arquivo)
        except Exception: pass
    try:
        csv = pegar_arquivo_mais_recente(".csv")
        if not csv or time.time() - os.path.getmtime(csv) > IDADE_MAX_GESTAO_S:
            logger.warning("relatório de viagens da fase 1 não encontrado (ou velho) — baixando agora.")
            baixar_gestao_viagem()
        else:
            logger.info(f"Usando o relatório de viagens baixado na fase 1: {os.path.basename(csv)}")
        baixar_portal_e_cruzar()
    except Exception as e:
        logger.error(f"Erro grave na extração/cruzamento: {e}")
    tarefas = pagar_pendentes("fase 2, depois do cruzamento")
    if not tarefas:
        logger.info("=== PROCESSO TOTALMENTE CONCLUÍDO. NÃO HÁ MAIS NADA A PAGAR ===")

if __name__ == "__main__":
    import argparse
    _args = argparse.ArgumentParser(description="Bot de pagamentos")
    _args.add_argument("--fase", choices=["1", "2"], help="sem isto: faz tudo, como sempre")
    _fase = _args.parse_args().fase
    config.configurar_log("bot_pagamentos.log")   # arquivo + tela, com dado pessoal mascarado
    try:
        # Um bot de pagamentos por vez: dois processos pagando a mesma fila é risco de pagamento em dobro.
        with trava.Trava(TRAVA_PAGAMENTOS, max_minutos=180):
            if _fase == "1":
                fase_1()
            elif _fase == "2":
                fase_2()
            else:
                main()
            esperar_planilha()
    except trava.OutroProcessoRodando as e:
        logger.info(f"Outro bot de pagamentos já está rodando ({e}) — saindo sem fazer nada.")
