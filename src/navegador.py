"""
Base do Selenium, compartilhada pelo portal e pelo TMS.

Ideias trazidas dos robôs que já funcionam (robo_complementar.py, bot_pagamentos.py):
  · clique por JavaScript — não é interceptado por overlay e dispara o onclick do site;
  · espera do overlay "aguarde" do TMS antes de cada ação;
  · evidência (print + HTML) em todo erro, porque depurar RPA sem isso é adivinhação;
  · Selenium 4.6+ gerencia o driver sozinho — NÃO usar ChromeDriverManager.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import requests
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

import config
import seletores as S

log = logging.getLogger("navegador")

Localizador = tuple[str, str]


class ErroRobo(Exception):
    """Falha esperada e explicável. A mensagem vai para o dossiê e para o log."""

    def __init__(self, mensagem: str, etapa: str = ""):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.etapa = etapa


def _fechar_chrome_orfao(perfil: Path) -> None:
    """
    Fecha o Chrome que ficou aberto com o perfil do robô quando um ciclo anterior foi
    interrompido no meio (botão Parar/Reiniciar do VS Code).
    Sem isso, o Chrome novo não consegue usar o perfil e morre com "Chrome failed to start:
    crashed".

    Só mata Chrome cujo --user-data-dir é EXATAMENTE este perfil: o Chrome do dia a dia e o
    do outro site (o portal e o TMS têm perfis separados) não são tocados. A Trava do
    validador garante que nenhum outro ciclo está usando este perfil agora.
    """
    if os.name != "nt":
        return
    script = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
              "Where-Object { $_.CommandLine -and $_.CommandLine.Contains('--user-data-dir') -and $_.CommandLine.Contains($env:ALVO_PERFIL) } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $_.ProcessId }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, text=True, timeout=30,
                           env={**os.environ, "ALVO_PERFIL": str(perfil)})  # o Chrome às vezes põe aspas no caminho
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("   não consegui procurar Chrome órfão do perfil %s: %s", perfil.name, e)
        return
    pids = r.stdout.split()
    if pids:
        log.warning("⚠️  fechei %s processo(s) do Chrome que ficaram abertos com o perfil '%s' "
                    "(ciclo anterior interrompido)", len(pids), perfil.name)
        time.sleep(1.5)  # o Chrome solta o arquivo de trava do perfil


def abrir_chrome(nome_perfil: str) -> webdriver.Chrome:
    """
    Um perfil de Chrome por site (pasta `perfis/<nome>`). Guardar o perfil guarda os
    cookies: quando a sessão ainda vale, o site abre já logado e o login é pulado.

    ⚠️ Dois Chromes não podem usar o MESMO perfil ao mesmo tempo. Por isso o perfil do
    validador é separado do perfil `pagamentos` do bot de pagamentos.
    """
    perfil = config.PASTA_PERFIS / nome_perfil
    _fechar_chrome_orfao(perfil)
    opcoes = Options()
    opcoes.add_argument(f"--user-data-dir={perfil}")
    if config.HEADLESS:
        opcoes.add_argument("--headless=new")
    opcoes.add_argument("--window-size=1600,1000")
    opcoes.add_argument("--disable-notifications")
    # 'normal' — outro robô da equipe travava com outras estratégias (histórico do projeto).
    opcoes.page_load_strategy = "normal"
    driver = webdriver.Chrome(options=opcoes)
    driver.set_page_load_timeout(60)
    return driver


class Navegador:
    def __init__(self, driver: webdriver.Chrome, nome: str):
        self.driver = driver
        self.nome = nome

    # ── localizar ────────────────────────────────────────────────────────────

    def buscar(self, estrategias: list[Localizador], timeout: int | None = None,
               visivel: bool = False, obrigatorio: bool = True, nome: str = "") -> WebElement | None:
        """
        Tenta cada localizador em ordem. Se o primeiro falhar e outro funcionar, avisa no
        log: o site provavelmente mudou, e é melhor saber pelo aviso do que pela quebra.
        """
        limite = timeout if timeout is not None else config.TIMEOUT_TELA
        por_tentativa = max(2.0, limite / max(1, len(estrategias)))
        condicao = EC.visibility_of_element_located if visivel else EC.presence_of_element_located
        for i, loc in enumerate(estrategias):
            try:
                el = WebDriverWait(self.driver, por_tentativa).until(condicao(loc))
                if i > 0:
                    log.warning("⚠️  [%s] '%s' achado pela estratégia #%s %s — a #1 falhou. O site mudou?",
                                self.nome, nome or loc[1], i + 1, loc)
                return el
            except TimeoutException:
                continue
        if obrigatorio:
            raise ErroRobo(f"[{self.nome}] elemento '{nome or estrategias[0][1]}' não apareceu em {limite}s")
        return None

    def existe(self, estrategias: list[Localizador], timeout: int = 3) -> bool:
        return self.buscar(estrategias, timeout=timeout, obrigatorio=False) is not None

    def js(self, script: str, *args: Any) -> Any:
        return self.driver.execute_script(script, *args)

    def esperar_ate(self, condicao, timeout: float, intervalo: float = 0.25, descricao: str = "") -> Any:
        """Repete `condicao()` até devolver algo verdadeiro. Estoura ErroRobo no tempo."""
        fim = time.time() + timeout
        ultimo: Any = None
        while time.time() < fim:
            try:
                ultimo = condicao()
                if ultimo:
                    return ultimo
            except WebDriverException:
                pass
            time.sleep(intervalo)
        raise ErroRobo(f"[{self.nome}] tempo esgotado ({timeout}s) esperando: {descricao}")

    # ── agir ─────────────────────────────────────────────────────────────────

    def clicar(self, estrategias: list[Localizador], nome: str = "", timeout: int | None = None) -> None:
        self.esperar_overlay()
        el = self.buscar(estrategias, timeout=timeout, nome=nome)
        self.js("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", el)
        log.info("   [%s] clique em '%s'", self.nome, nome or estrategias[0][1])
        self.esperar_overlay()

    def preencher(self, estrategias: list[Localizador], valor: str, nome: str = "",
                  sensivel: bool = False) -> None:
        """
        Digita e dispara input/change/blur NO ELEMENTO. Os campos JSF do TMS só avisam o
        servidor com esses eventos; sem eles, o valor aparece na tela e o filtro roda
        com o campo vazio. "O segredo do JSF", dos outros robôs da equipe.

        `sensivel=True` (usuário de login, por exemplo) não escreve o valor no log.
        """
        self.esperar_overlay()
        el = self.buscar(estrategias, visivel=True, nome=nome)
        try:
            el.clear()
            el.send_keys(str(valor))
        except WebDriverException:
            self.js("arguments[0].value = arguments[1];", el, str(valor))
        self.js(
            "arguments[0].dispatchEvent(new Event('input',  {bubbles:true}));"
            "arguments[0].dispatchEvent(new Event('change', {bubbles:true}));"
            "arguments[0].dispatchEvent(new Event('blur',   {bubbles:true}));",
            el,
        )
        log.info("   [%s] preenchido '%s' = %s", self.nome, nome or estrategias[0][1],
                 "***" if sensivel else repr(valor))
        self.esperar_overlay()

    # ── overlay "aguarde" do TMS ─────────────────────────────────────────────

    def esperar_overlay(self, timeout: int = 60) -> None:
        """
        O TMS cobre a tela com um overlay a cada AJAX. Clicar com ele visível falha de
        forma intermitente. Só os overlays de verdade entram no seletor — um seletor
        largo (como [id$='Status']) dá falso positivo permanente e uma espera longa a cada
        clique (visto no robô de complementares). No Portal de comprovantes esses
        elementos não existem e a função volta na hora.
        """
        script = S.js("""
            return Array.from(document.querySelectorAll('{{TMS_OVERLAY_CSS}}'))
              .some(e => { const s = getComputedStyle(e);
                return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0'
                       && e.offsetParent !== null && e.offsetWidth > 0 && e.offsetHeight > 0; });
        """)
        fim = time.time() + timeout
        while time.time() < fim:
            try:
                if not self.js(script):
                    return
            except WebDriverException:
                return
            time.sleep(0.2)
        log.warning("⚠️  [%s] overlay ainda visível depois de %ss — seguindo", self.nome, timeout)

    # ── rastreabilidade ──────────────────────────────────────────────────────

    def evidencia(self, pasta: Path, nome: str, html: bool = True) -> str | None:
        """Print da tela (e o HTML, se pedido) dentro da pasta indicada — em geral o dossiê."""
        try:
            pasta.mkdir(parents=True, exist_ok=True)
            base = pasta / f"{time.strftime('%H%M%S')}_{re.sub(r'[^a-zA-Z0-9_-]', '_', nome)}"
            self.driver.save_screenshot(f"{base}.png")
            if html:
                Path(f"{base}.html").write_text(self.driver.page_source, encoding="utf-8")
            return f"{base}.png"
        except WebDriverException as e:
            log.warning("   [%s] não consegui salvar evidência '%s': %s", self.nome, nome, e)
            return None

    def sessao_http(self) -> requests.Session:
        """
        Uma sessão `requests` com os cookies do navegador logado. Baixar o arquivo por
        HTTP é muito mais rápido que clicar no visualizador, e o botão "baixar" do PDF
        nem existe para o Selenium: ele é do Chrome, não do site.
        """
        s = requests.Session()
        s.verify = True  # nunca desligado: ver tls.py
        s.headers["User-Agent"] = self.js("return navigator.userAgent;")
        for c in self.driver.get_cookies():
            s.cookies.set(c["name"], c["value"], domain=c.get("domain"), path=c.get("path", "/"))
        return s

    def fechar(self) -> None:
        try:
            self.driver.quit()
        except WebDriverException as e:
            log.warning("   [%s] falha ao fechar o navegador: %s", self.nome, e)
