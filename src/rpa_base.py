"""
Base Selenium dos robôs de extração do bot de pagamentos (relatório de viagens e relatório do
portal): abre o Chrome com a pasta de downloads controlada e oferece clique/espera/preenchimento
com log.

Diferenças para a versão original (ver SEGURANCA.md):
  · sem `webdriver_manager`: o Selenium 4.6+ baixa e gerencia o chromedriver sozinho;
  · sem `load_dotenv`/`logging.basicConfig` no import: quem configura é `config` (que também
    carrega o cofre e liga a conferência de HTTPS);
  · downloads em `dados/downloads/`, nunca na pasta do código.
"""
import logging
import os
import time

from selenium import webdriver
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

import config

logger = logging.getLogger(__name__)


class EnterpriseBot:
    def __init__(self):
        logger.info("Inicializando o motor do robô (Selenium)...")

        self.diretorio_downloads = str(config.PASTA_DOWNLOADS)
        os.makedirs(self.diretorio_downloads, exist_ok=True)

        chrome_options = Options()
        chrome_options.add_argument("--start-maximized")
        chrome_options.add_argument("--disable-notifications")
        chrome_options.add_argument("--disable-gpu")
        chrome_options.page_load_strategy = 'normal'

        prefs = {
            "download.default_directory": self.diretorio_downloads,
            "download.prompt_for_download": False,
            "directory_upgrade": True,
            "safebrowsing.enabled": True
        }
        chrome_options.add_experimental_option("prefs", prefs)

        # Selenium 4.6+ gerencia o driver (Selenium Manager) — não usar ChromeDriverManager.
        self.driver = webdriver.Chrome(options=chrome_options)
        self.wait = WebDriverWait(self.driver, 20)

    def acessar_site(self, url, nome_site=""):
        logger.info(f"Navegando para o site: {nome_site}")
        if not url:
            raise ValueError(f"URL de '{nome_site}' vazia no .env")
        self.driver.get(url)

    def esperar_elemento(self, locator, timeout=20):
        try:
            wait = WebDriverWait(self.driver, timeout)
            return wait.until(EC.presence_of_element_located(locator))
        except TimeoutException:
            logger.error(f"Timeout: Elemento {locator} não renderizou em {timeout}s.")
            raise

    def clique_javascript_blindado(self, locator, nome_elemento=""):
        """Clica ignorando overlays (útil para botões fixos)"""
        try:
            elemento = self.esperar_elemento(locator)
            self.driver.execute_script("arguments[0].click();", elemento)
            logger.info(f"Clicou em: {nome_elemento}")
        except Exception as e:
            logger.error(f"Falha ao clicar em '{nome_elemento}': {e}")
            raise

    def clique_padrao(self, locator, nome_elemento=""):
        """Clique 'humano' (necessário para componentes sensíveis como Select2)"""
        try:
            elemento = self.wait.until(EC.element_to_be_clickable(locator))
            elemento.click()
            logger.info(f"Clicou em: {nome_elemento}")
        except Exception as e:
            logger.error(f"Falha ao clicar (padrão) em '{nome_elemento}': {e}")
            raise

    def preencher_texto_seguro(self, locator, texto, nome_elemento="", ocultar_log=False):
        if texto is None or str(texto) == "":
            raise ValueError(f"Valor vazio para '{nome_elemento}' (confira o .env / o cofre)")
        try:
            elemento = self.wait.until(EC.element_to_be_clickable(locator))
            for _ in range(3):
                try:
                    elemento.clear()
                    elemento.send_keys(texto)
                    break
                except StaleElementReferenceException:
                    time.sleep(1)
                    elemento = self.wait.until(EC.element_to_be_clickable(locator))

            log_txt = "***OCULTO***" if ocultar_log else texto
            logger.info(f"Preencheu '{log_txt}' no campo: {nome_elemento}")
        except Exception as e:
            logger.error(f"Erro ao preencher o campo '{nome_elemento}': {e}")
            raise

    def aguardar_download_completo(self, nome_parcial_arquivo, timeout=120):
        logger.info(f"Aguardando o download do arquivo '{nome_parcial_arquivo}'...")
        tempo_decorrido = 0
        while tempo_decorrido < timeout:
            arquivos = os.listdir(self.diretorio_downloads)
            for arquivo in arquivos:
                if nome_parcial_arquivo in arquivo and not arquivo.endswith('.crdownload'):
                    logger.info(f"Download concluído com sucesso: {arquivo}")
                    return True
            time.sleep(2)
            tempo_decorrido += 2
        raise TimeoutException("Tempo limite excedido aguardando o download.")

    def encerrar(self):
        logger.info("Encerrando o robô e fechando o navegador.")
        self.driver.quit()
