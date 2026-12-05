"""
Relatório do portal de comprovantes: exporta em Excel os canhotos APROVADOS ontem e hoje
(é daí que vêm CT-e e embarcador de cada NF, que a tela de validação não mostra).
"""
import os
import logging
import time
from selenium.webdriver.common.keys import Keys
from selenium.common.exceptions import TimeoutException
from rpa_base import EnterpriseBot
import seletores as S
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

class PortalRelatorioBot(EnterpriseBot):
    def __init__(self):
        super().__init__()

        # Localizadores em seletores.py, seção PORTAL (fictícios na vitrine).
        self.loc_usuario = S.PORTAL_LOGIN_USUARIO
        self.loc_senha = S.PORTAL_LOGIN_SENHA
        self.loc_btn_entrar = S.PORTAL_LOGIN_ENTRAR
        self.loc_fundo_tela = S.PORTAL_FUNDO_TELA
        self.loc_menu_hamburger = S.PORTAL_MENU_LATERAL
        self.loc_aba_consulta = S.PORTAL_ABA_RELATORIOS
        self.loc_btn_exportacao = S.PORTAL_BOTAO_EXPORTACAO

        self.loc_btn_filtro = S.PORTAL_BOTAO_FILTROS
        self.loc_aba_intermediario = S.PORTAL_ABA_FILTRO_AVANCADO

        self.loc_tipo_data = S.PORTAL_TIPO_DATA
        self.loc_data_validacao = S.PORTAL_TIPO_DATA_APROVACAO

        # FIX DO PERÍODO: mira na caixa principal do seletor de período para receber o clique do "mouse"
        self.loc_periodo = S.PORTAL_PERIODO

        # --- INTERVALO DE DATAS ---
        self.loc_data_especifica = S.PORTAL_PERIODO_INTERVALO
        self.loc_input_calendario = S.PORTAL_CAMPO_INTERVALO
        self.loc_btn_aplicar = S.PORTAL_CALENDARIO_APLICAR

        self.loc_acc_nota_fiscal = S.PORTAL_ABA_DOCUMENTO_FISCAL
        self.loc_btn_status_canhoto = S.PORTAL_FILTRO_STATUS_COMPROVANTE
        self.loc_chk_aprovado = S.PORTAL_OPCAO_APROVADO
        self.loc_btn_salvar_modal = S.PORTAL_FILTRO_SALVAR
        self.loc_btn_fechar_modal = S.PORTAL_MODAL_FECHAR

        self.loc_acc_embarcador = S.PORTAL_ABA_CLIENTE
        self.loc_btn_seg_embarcador = S.PORTAL_FILTRO_SEGMENTO_CLIENTE
        # FIX DO TODOS: procura especificamente o "Todos" dentro do cabeçalho da tabela
        self.loc_btn_todos = S.PORTAL_LINK_TODOS
        self.loc_btn_seguinte = S.PORTAL_TABELA_FILTROS_PROXIMA

        self.loc_btn_filtrar = S.PORTAL_BOTAO_GERAR_RELATORIO
        self.loc_link_download = S.PORTAL_LINK_ARQUIVO

    def extrair_relatorio(self):
        logger.info("--- INICIANDO FLUXO: PORTAL DE COMPROVANTES ---")
        try:
            url = os.getenv('PORTAL_URL')
            self.acessar_site(url, "Portal Portal de comprovantes")

            # Login
            self.preencher_texto_seguro(self.loc_usuario, os.getenv('PORTAL_USUARIO'), "Usuário", ocultar_log=True)
            self.preencher_texto_seguro(self.loc_senha, os.getenv('PORTAL_SENHA'), "Senha", ocultar_log=True)
            self.clique_javascript_blindado(self.loc_btn_entrar, "Botão Entrar")

            self.esperar_elemento(self.loc_menu_hamburger, timeout=30)
            logger.info("Login efetuado. Carregando sistema...")

            try:
                body = self.esperar_elemento(self.loc_fundo_tela)
                self.driver.execute_script("arguments[0].click();", body)
                body.send_keys(Keys.ESCAPE)
            except Exception: pass

            # Navegação
            self.clique_javascript_blindado(self.loc_menu_hamburger, "Menu Lateral (Hamburguer)")
            time.sleep(1)
            self.clique_javascript_blindado(self.loc_aba_consulta, "Aba Relatórios")
            self.clique_javascript_blindado(self.loc_btn_exportacao, "Botão Exportação Excel")

            # Filtros
            # Filtros - Agora com clique humano para não bugar o menu
            self.clique_javascript_blindado(self.loc_btn_filtro, "Botão de Filtros (Abrir Menu)")
            self.clique_javascript_blindado(self.loc_aba_intermediario, "Aba Filtro avançado")

            self.clique_javascript_blindado(self.loc_tipo_data, "Dropdown Tipo de Data")
            self.clique_javascript_blindado(self.loc_data_validacao, "Opção Data de aprovação")

            # --- FIX DO PERÍODO: INTERVALO DE DATAS (ONTEM E HOJE) ---
            self.clique_padrao(self.loc_periodo, "Caixa de Seleção de Período")
            time.sleep(1)

            self.clique_padrao(self.loc_data_especifica, "Opção: Intervalo de datas")
            time.sleep(1)

            # 1. Calcula as datas dinamicamente (Ontem e Hoje)
            ontem = (datetime.now() - timedelta(days=1)).strftime("%d/%m/%Y")
            hoje = datetime.now().strftime("%d/%m/%Y")
            string_datas = f"{ontem} - {hoje}"

            # 2. Interage com o campo do calendário
            campo_data = self.esperar_elemento(self.loc_input_calendario)

            # Limpa o campo (Apaga a data de hoje que vem por padrão)
            self.driver.execute_script("arguments[0].value = '';", campo_data)
            campo_data.send_keys(Keys.CONTROL + "a")
            campo_data.send_keys(Keys.BACKSPACE)
            time.sleep(0.5)

            # Escreve a nova regra (ex: 07/10/2026 - 08/10/2026)
            campo_data.send_keys(string_datas)
            time.sleep(0.5)

            # 3. Confirma
            self.clique_javascript_blindado(self.loc_btn_aplicar, "Botão Aplicar (Calendário)")
            time.sleep(0.5)

            # --- Status Canhoto com Contorno de Bug ---
            sucesso_aprovado = False
            for tentativa in range(3):
                self.clique_javascript_blindado(self.loc_acc_nota_fiscal, "Aba Documento fiscal")
                time.sleep(0.5)
                self.clique_javascript_blindado(self.loc_btn_status_canhoto, "Botão Status Canhoto")

                try:
                    # Tenta encontrar o Aprovado com um limite curto de 5 segundos
                    elemento_aprovado = self.esperar_elemento(self.loc_chk_aprovado, timeout=5)
                    self.driver.execute_script("arguments[0].click();", elemento_aprovado)
                    logger.info("Checkbox 'Aprovado' encontrado e clicado com sucesso.")
                    sucesso_aprovado = True
                    break  # Deu certo, sai do loop de tentativas

                except TimeoutException:
                    logger.warning(f"Bug do portal: 'Aprovado' não carregou na tentativa {tentativa + 1}. Fechando e reabrindo...")
                    self.clique_javascript_blindado(self.loc_btn_fechar_modal, "Botão Fechar Modal Canhoto")
                    time.sleep(2)  # Tempo para a animação do modal sumir

            if not sucesso_aprovado:
                raise Exception("Falha Crítica: O site não carregou a opção 'Aprovado' mesmo após 3 tentativas de reabrir o modal.")

            time.sleep(1)
            self.clique_padrao(self.loc_btn_salvar_modal, "Botão Salvar Modal")
            logger.info("Aguardando animação do modal fechar...")
            time.sleep(3)

           # ==========================================
            # 4. GERAÇÃO DO ARQUIVO COM MEMÓRIA DE ESTADO
            # ==========================================
            logger.info("Aguardando modal fechar completamente...")
            time.sleep(2)

            # PASSO A: Memoriza o link antigo que está no topo da tabela antes de filtrar
            # FIX: antes lia com .text, que volta VAZIO quando o link ainda não está
            # visível (ex.: modal fechando). Com o nome antigo vazio, o primeiro arquivo da tabela
            # contava como "novo" e o robô baixava um relatório ANTIGO do histórico (já baixou
            # um bem menor, só de um cliente). Agora lê com textContent (igual ao link novo) e espera
            # até 10s a tabela trazer o nome.
            link_antigo = None
            for _ in range(10):
                try:
                    elemento_antigo = self.driver.find_element(*self.loc_link_download)
                    texto = str(elemento_antigo.get_attribute("textContent") or "").strip()
                    if texto:
                        link_antigo = texto
                        break
                except Exception:
                    pass
                time.sleep(1)
            if link_antigo:
                logger.info(f"O último arquivo gerado na tabela é o '{link_antigo}'. O robô vai aguardar um NOVO aparecer.")
            else:
                logger.info("A tabela de histórico parece estar vazia no momento.")

            # PASSO B: Dá o comando para gerar o novo relatório
            self.clique_padrao(self.loc_btn_filtrar, "Botão Final: Filtrar (Gerar Arquivo)")
            logger.info("Aguardando servidor processar os dados...")

            # PASSO C: Loop de checagem inteligente
            link_clicado = False
            tentativas_recarregamento = 0

            while not link_clicado and tentativas_recarregamento < 6:
                try:
                    # Apenas espera a tabela renderizar na tela (15s de tolerância)
                    elemento_novo = self.esperar_elemento(self.loc_link_download, timeout=15)
                    link_novo = str(elemento_novo.get_attribute("textContent")).strip()

                    if S.PORTAL_PREFIXO_ARQUIVO_RELATORIO in link_novo:

                        if link_novo != link_antigo:
                            logger.info(f"*** NOVO ARQUIVO DETECTADO! Baixando: {link_novo} ***")
                            self.clique_javascript_blindado(self.loc_link_download, "Link de Download Excel NOVO")
                            link_clicado = True

                            nome_exato = link_novo.replace('.xlsx', '').strip()
                            self.aguardar_download_completo(nome_exato)

                        else:
                            logger.info(f"O arquivo no topo ainda é o antigo. Aguardando 50 segundos para o servidor processar e tentar de novo...")
                            # ESPERA ABSOLUTA: O robô vai cruzar os braços por 50 segundos aqui
                            time.sleep(50)
                            tentativas_recarregamento += 1
                            self.driver.refresh()
                    else:
                        time.sleep(2)

                except TimeoutException:
                    logger.warning(f"A tabela está demorando. Aguardando 50 segundos antes de recarregar a página...")
                    # Se der timeout, também espera 50s antes de dar F5
                    time.sleep(50)
                    tentativas_recarregamento += 1
                    self.driver.refresh()

            if not link_clicado:
                raise Exception("Falha Crítica: O servidor não disponibilizou o arquivo novo após várias tentativas.")

        except Exception as e:
            logger.error(f"Erro no fluxo do portal: {e}")
            raise

if __name__ == "__main__":
    bot = PortalRelatorioBot()
    bot.extrair_relatorio()