"""
Relatório de viagens (painel de BI): login, filtro pela região de operação e exportação em CSV.
É a base que o cruzamento usa para conferir NF + CT-e + embarcador antes de pagar.
"""
import os
import logging
import time
from selenium.webdriver.common.by import By
from rpa_base import EnterpriseBot
import seletores as S


def _literal_xpath(valor: str) -> str:
    """Valor do .env dentro de XPath: recusa aspas (evita quebrar/injetar a expressão)."""
    if "'" in valor or '"' in valor:
        raise ValueError("BI_REGIAO não pode ter aspas")
    return valor

logger = logging.getLogger(__name__)

class RelatorioViagensBot(EnterpriseBot):
    def __init__(self):
        super().__init__()

        # Localizadores em seletores.py, seção RELATORIO (fictícios na vitrine).
        # --- LOGIN ---
        self.loc_usuario = S.BI_LOGIN_USUARIO
        self.loc_senha = S.BI_LOGIN_SENHA
        self.loc_btn_entrar = S.BI_LOGIN_ENTRAR

        # --- IFRAME PRINCIPAL DO PAINEL ---
        self.loc_iframe = S.BI_IFRAME_PAINEL

        # --- FILTROS: campo "Região" do painel → só a região configurada em BI_REGIAO ---
        regiao = _literal_xpath(os.getenv("BI_REGIAO", "REGIAO_ALVO"))
        # Caixa de seleção do filtro de região
        self.loc_caixa_filtro = S.BI_FILTRO_REGIAO_CAIXA

        # Mirando nas caixinhas (<input>)
        self.loc_opcao_tudo = S.BI_FILTRO_OPCAO_TODOS
        self.loc_opcao_regiao = (By.XPATH, S.BI_FILTRO_OPCAO_REGIAO_XPATH.format(regiao=regiao))

        # Botão Aplicar
        self.loc_btn_aplicar = S.BI_FILTRO_APLICAR

        # --- DOWNLOAD ---
        self.loc_btn_tvzinha = S.BI_BOTAO_EXPORTAR
        self.loc_opcao_crosstab = S.BI_MENU_EXPORTAR_TABELA
        self.loc_btn_formato_csv = S.BI_FORMATO_CSV
        self.loc_btn_baixar_final = S.BI_CONFIRMAR_EXPORTACAO

    def extrair_relatorio(self):
        logger.info("--- INICIANDO FLUXO: RELATÓRIO DE VIAGENS ---")
        try:
            # Puxando a URL específica da relatório de viagens
            url = os.getenv('BI_URL_VIAGENS')
            self.acessar_site(url, "Painel de BI (relatório de viagens)")

            # 1. LOGIN
            logger.info("Executando login...")
            self.preencher_texto_seguro(self.loc_usuario, os.getenv('BI_USUARIO'), "Usuário", ocultar_log=True)
            self.preencher_texto_seguro(self.loc_senha, os.getenv('BI_SENHA'), "Senha", ocultar_log=True)
            self.clique_padrao(self.loc_btn_entrar, "Botão Entrar")

            logger.info("Aguardando carregamento da interface externa...")
            time.sleep(8)

            # 2. MERGULHO NO PAINEL
            logger.info("Procurando o Iframe do painel de dados...")
            iframe_elemento = self.esperar_elemento(self.loc_iframe, timeout=40)
            self.driver.switch_to.frame(iframe_elemento)
            logger.info("Mergulho concluído!")
            time.sleep(12)

            # 3. INTERAÇÃO COM O FILTRO
            logger.info("Iniciando processo de filtragem...")
            self.clique_padrao(self.loc_caixa_filtro, "Caixa do filtro de região")
            time.sleep(3)

            self.clique_javascript_blindado(self.loc_opcao_tudo, "Desmarcar 'todos'")
            time.sleep(1.5)

            self.clique_javascript_blindado(self.loc_opcao_regiao, "Marcar 'REGIAO_ALVO'")
            time.sleep(1.5)

            self.clique_padrao(self.loc_btn_aplicar, "Botão Aplicar Filtro")

            logger.info("Aguardando o BI processar a filtragem de região-alvo...")
            time.sleep(15)

            # 4. PROCESSO DE DOWNLOAD
            logger.info("Iniciando exportação...")
            time.sleep(3)

            self.clique_javascript_blindado(self.loc_btn_tvzinha, "Botão de exportar do painel")
            time.sleep(3)

            self.clique_javascript_blindado(self.loc_opcao_crosstab, "Opção 'Exportar tabela'")
            time.sleep(5)

            self.clique_javascript_blindado(self.loc_btn_formato_csv, "Escolher Formato CSV")
            time.sleep(2)

            self.clique_padrao(self.loc_btn_baixar_final, "Botão Final de Baixar")

            # 5. ESPERA FINAL DO DOWNLOAD (Sua modificação de segurança)
            logger.info("Botão de baixar clicado! Pausa de 60 segundos para o servidor processar...")
            time.sleep(60)

            logger.info("Monitorando pasta para garantir que o CSV da Gestão finalizou...")
            self.aguardar_download_completo(".csv", timeout=300)

        except Exception as e:
            logger.error(f"Erro no fluxo da relatório de viagens: {e}")
            raise

if __name__ == "__main__":
    bot = RelatorioViagensBot()
    bot.extrair_relatorio()