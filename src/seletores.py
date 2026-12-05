"""
Seletores fictícios — a vitrine não aponta para nenhum sistema real; para usar, troque pelos da sua tela.

Único lugar com TODOS os localizadores e textos de tela usados pelos robôs: ids, classes, XPaths,
CSS, data-attributes, rótulos de menu/aba e nomes de funções JavaScript da página. Os valores
abaixo são genéricos e coerentes entre si (prefixos `tms-`, `portal-` e `bi-`); a ESTRUTURA do
fluxo (o que se procura, em que ordem, com que reserva) é a do robô real.

Três sistemas:
  · TMS        — sistema de transporte: consulta da viagem pela NF e pagamento do saldo;
  · PORTAL     — portal de comprovantes de entrega: fila de validação e relatório de aprovados;
  · RELATORIO  — painel de BI com o relatório de viagens (exportado em CSV).

Formato:
  · localizador único  → tupla `(By.X, "valor")`;
  · com reservas       → lista de tuplas, tentadas em ordem (ver `Navegador.buscar`);
  · valor solto        → string (CSS usado dentro de JavaScript, texto de tela, nome de função).

Os trechos de JavaScript dos módulos usam os seletores daqui por marcador `{{NOME}}`, preenchido
por `js()` — assim nenhum seletor fica escrito fora deste arquivo.
"""
from __future__ import annotations

import re

from selenium.webdriver.common.by import By

X, CSS, ID = By.XPATH, By.CSS_SELECTOR, By.ID


def js(modelo: str) -> str:
    """Troca cada `{{NOME}}` do JavaScript pelo valor da constante NOME deste módulo."""
    def valor(m: re.Match) -> str:
        nome = m.group(1)
        if nome not in globals():
            raise KeyError(f"seletor desconhecido no JavaScript: {nome}")
        return str(globals()[nome])
    return re.sub(r"\{\{([A-Z0-9_]+)\}\}", valor, modelo)


# Corpo da página (genérico, vale para os três sistemas).
CORPO_DA_PAGINA = (By.TAG_NAME, "body")


# ══════════════════════════════════════════════════════════════════════════════
# TMS
# ══════════════════════════════════════════════════════════════════════════════

# ── textos de tela ──
TMS_TEXTO_MENU_VIAGENS = "Operação"
TMS_TEXTO_SUBMENU_CONSULTA = "Consulta de Viagens"
TMS_TEXTO_ABA_FINANCEIRO = "Financeiro"          # aba que só existe com UMA viagem aberta
TMS_TEXTO_ABA_MEIOS_PAGAMENTO = "Meios de Pagamento"

# ── login ──
TMS_LOGIN_USUARIO_ID = (ID, "tms-login-usuario")
TMS_LOGIN_USUARIO_CSS = (CSS, "input[id$='-login-usuario']")
TMS_LOGIN_SENHA_ID = (ID, "tms-login-senha")
TMS_LOGIN_SENHA_CSS = (CSS, "input[id$='-login-senha']")
TMS_LOGIN_SENHA_TIPO = (X, "//input[@type='password']")
TMS_LOGIN_ENTRAR_ID = (ID, "tms-login-entrar")
TMS_LOGIN_ENTRAR_CSS = (CSS, "button[data-acao='entrar']")

TMS_LOGIN_USUARIO = [TMS_LOGIN_USUARIO_ID, TMS_LOGIN_USUARIO_CSS]
TMS_LOGIN_SENHA = [TMS_LOGIN_SENHA_ID, TMS_LOGIN_SENHA_CSS, TMS_LOGIN_SENHA_TIPO]
TMS_LOGIN_ENTRAR = [TMS_LOGIN_ENTRAR_ID, TMS_LOGIN_ENTRAR_CSS]

# ── menu ──
TMS_MENU_VIAGENS_CLASSE = (X, f"//div[contains(@class,'tms-menu-rotulo') and normalize-space()='{TMS_TEXTO_MENU_VIAGENS}']")
TMS_MENU_VIAGENS_TEXTO = (X, f"//div[normalize-space(text())='{TMS_TEXTO_MENU_VIAGENS}']")
TMS_MENU_VIAGENS_SIMPLES = (X, f"//div[text()='{TMS_TEXTO_MENU_VIAGENS}']")
TMS_MENU_VIAGENS = [TMS_MENU_VIAGENS_CLASSE, TMS_MENU_VIAGENS_TEXTO]

TMS_SUBMENU_CONSULTA_CLASSE = (X, f"//span[contains(@class,'tms-menu-item') and normalize-space()='{TMS_TEXTO_SUBMENU_CONSULTA}']")
TMS_SUBMENU_CONSULTA_TEXTO = (X, f"//span[normalize-space(text())='{TMS_TEXTO_SUBMENU_CONSULTA}']")
TMS_SUBMENU_CONSULTA_SIMPLES = (X, f"//span[text()='{TMS_TEXTO_SUBMENU_CONSULTA}']")
TMS_SUBMENU_CONSULTA = [TMS_SUBMENU_CONSULTA_CLASSE, TMS_SUBMENU_CONSULTA_TEXTO]

# ── filtro da consulta de viagens ──
TMS_FILTRO_NF_ID = (ID, "tms-filtro-numero-nf")
TMS_FILTRO_NF_CSS = (CSS, "input[id$='filtro-numero-nf']")
TMS_FILTRO_NF = [TMS_FILTRO_NF_ID, TMS_FILTRO_NF_CSS]

TMS_FILTRO_DATA_INI = [(ID, "tms-filtro-data-inicial-campo"),
                       (X, "//input[contains(@id,'filtro-data-inicial') and contains(@id,'campo')]")]
TMS_FILTRO_DATA_POPUP_CSS = (CSS, "img[id$='filtro-data-inicial-calendario']")
TMS_FILTRO_DATA_POPUP = [(ID, "tms-filtro-data-inicial-calendario"), TMS_FILTRO_DATA_POPUP_CSS]

TMS_FILTRAR_CSS = (CSS, "button[data-acao='filtrar']")
TMS_FILTRAR = [(ID, "tms-filtro-botao-filtrar"), TMS_FILTRAR_CSS]

# ── calendário ──
TMS_CAL_ANO_ANTERIOR = [(X, "//div[contains(@class,'tms-cal-navegar') and contains(@onclick,'anoAnterior')]"),
                        (X, "//div[contains(@class,'tms-cal-navegar') and normalize-space()='<<']")]
TMS_CAL_VOLTAR = (X, "//div[text()='<<']")
TMS_CAL_DIA = (CSS, "td.tms-cal-dia")
TMS_CAL_DIA_CLICAVEL_CSS = "td.tms-cal-celula.tms-cal-dia"
TMS_CAL_HOJE = (X, "//div[contains(@class, 'tms-cal-navegar') and (contains(text(), 'Today') or contains(text(), 'Hoje'))]")

# ── tabela de viagens (resultado do filtro) ──
# Células com id "tms-viagens:<linha>:<coluna>"; a coluna é lida pelo FIM do id.
TMS_TABELA_ID = "tms-viagens-corpo"
TMS_TABELA_CSS = "tbody[id$='viagens-corpo']"
TMS_TABELA = (CSS, TMS_TABELA_CSS)
TMS_TABELA_LINHAS_CSS = f"{TMS_TABELA_CSS} tr"
TMS_PAGINADOR_CSS = "[id$='viagens'] .tms-paginador, .tms-paginador"
TMS_LINHA_XPATH = "//tbody[contains(@id, 'viagens-corpo')]//tr[{indice}]"
TMS_LINK_LINHA_XPATH = TMS_LINHA_XPATH + "//a"
TMS_CELULA_REMETENTE = (CSS, "td[id$=':remetente']")
TMS_CELULA_DESTINATARIO = (CSS, "td[id$=':destinatario']")
TMS_CELULA_FRETE = (CSS, "td[id$=':frete']")
TMS_LINHA_DA_CELULA = (X, "./..")

# ── mensagens e overlay ──
TMS_MENSAGEM_ERRO_CSS = "li.tms-mensagem-erro"
TMS_MENSAGEM_ERRO = (CSS, TMS_MENSAGEM_ERRO_CSS)
TMS_OVERLAY_CSS = "#tms-aguarde, #tms-aguarde-ajax, .tms-carregando"

# ── viagem aberta ──
TMS_ABA_FINANCEIRO = (X, f"//span[text()='{TMS_TEXTO_ABA_FINANCEIRO}']")
TMS_CAMPO_CTE = (CSS, "input[id$='viagem-numero-cte']")
TMS_CAMPOS_TEXTO = (CSS, "input[type='text']")
TMS_SELECT_SITUACAO = (ID, "tms-viagem-situacao")

# ── pagamento do saldo ──
TMS_BOTAO_SOLICITAR_PAGAMENTO = (CSS, "button[data-acao='abrir-pagamento']")
TMS_CAMPO_PROPRIETARIO = (CSS, "input[id$='proprietario-campo']")
TMS_CAMPO_FORNECEDOR_SALDO = (CSS, "input[id$='fornecedor-saldo-campo']")
TMS_LISTA_AUTOCOMPLETAR = (CSS, ".tms-autocompletar-lista")
TMS_CAL_VENCIMENTO_SALDO = (CSS, "img[id$='vencimento-saldo-calendario']")
TMS_BOTAO_GRAVAR = (CSS, "button[data-acao='gravar']")
TMS_CAMPO_FORNECEDOR_ADIANT = (CSS, "input[id$='fornecedor-adiantamento-campo']")
TMS_CAMPO_DATA_ADIANT = (CSS, "input[id$='vencimento-adiantamento-campo']")
TMS_ABA_MEIOS_PAGAMENTO = (X, f"//span[text()='{TMS_TEXTO_ABA_MEIOS_PAGAMENTO}']")
TMS_SELECT_CARTAO_CSS = "select[id$='cartao-operacao']"
TMS_SELECT_CARTAO = (CSS, TMS_SELECT_CARTAO_CSS)
TMS_SELECT_FAVORECIDO_CSS = "select[id$='cartao-favorecido']"
TMS_SELECT_FAVORECIDO = (CSS, TMS_SELECT_FAVORECIDO_CSS)
TMS_OPCAO_FAVORECIDO_CSS = TMS_SELECT_FAVORECIDO_CSS + " option[value='{valor}']"
TMS_BOTAO_ABRIR_PARCELAS = (CSS, "button[data-acao='abrir-parcelas']")
TMS_LINHAS_PARCELAS = (CSS, "tbody[id$='parcelas-corpo'] tr")
TMS_CAMPO_LOG_PAGAMENTO = (CSS, "textarea[id$='pagamento-log']")
TMS_BOTAO_PAGAR = (CSS, "button[data-acao='pagar']")

# ══════════════════════════════════════════════════════════════════════════════
# PORTAL de comprovantes
# ══════════════════════════════════════════════════════════════════════════════

# ── login e menu (usados pela fila de validação e pelo relatório) ──
PORTAL_LOGIN_USUARIO = (ID, "portal-usuario")
PORTAL_LOGIN_SENHA = (ID, "portal-senha")
PORTAL_LOGIN_ENTRAR = (ID, "portal-entrar")
PORTAL_FUNDO_TELA = CORPO_DA_PAGINA
PORTAL_MENU_LATERAL_DIV = (CSS, "div.portal-menu-lateral")
PORTAL_MENU_LATERAL = (CSS, ".portal-menu-lateral")
PORTAL_MENU_COMPROVANTES = [(X, "//span[contains(@class,'portal-menu-texto') and normalize-space()='Comprovantes']"),
                            (X, "//*[normalize-space()='Comprovantes']")]
PORTAL_MENU_FILA = [(CSS, "a[href='portal-fila']"),
                    (X, "//a[normalize-space()='Fila de validação']")]

# ── fila de validação (lista e validação são blocos da MESMA página) ──
PORTAL_LISTA_ID = "portal-lista"
PORTAL_LISTA = (ID, PORTAL_LISTA_ID)
PORTAL_VALIDACAO_CSS = "#portal-validacao"
PORTAL_VALIDACAO_TITULO_CSS = ".portal-cartao-titulo"
PORTAL_TABELA_VALIDACAO_CSS = "#portal-tabela-validacao"
PORTAL_TABELA_VAZIA_CSS = ".portal-tabela-vazia"
PORTAL_AVISO_SEM_AUTORIZACAO_CSS = "#portal-aviso-sem-autorizacao"
PORTAL_BOTAO_APROVAR_CSS = "#portal-botao-aprovar"
PORTAL_MODAL_ABERTO_CSS = ".portal-modal.aberto, .portal-modal.visivel"
PORTAL_PAGINACAO_PROXIMA_CSS = ".portal-paginacao .proxima, .portal-botao-pagina.proxima, [id$='-proxima']"
PORTAL_TEXTO_PROXIMA = "seguinte"
# Funções JavaScript da própria página: abrir(<ocorrência>) e aprovar(<ocorrência>, ...).
PORTAL_FUNCAO_ABRIR = "portalAbrirItem"
PORTAL_FUNCAO_APROVAR = "portalAprovarItem"

# ── relatório de aprovados (exportação em Excel) ──
PORTAL_ABA_RELATORIOS = (X, "//a[contains(@class, 'portal-menu-link') and contains(normalize-space(), 'Relatórios')]")
PORTAL_BOTAO_EXPORTACAO = (X, "//a[contains(@href, 'portal-exportacao')]")
PORTAL_BOTAO_FILTROS = (X, "//a[contains(@class, 'portal-abrir-filtros')]")
PORTAL_ABA_FILTRO_AVANCADO = (X, "//a[@href='#portal-filtro-avancado']")
PORTAL_TIPO_DATA = (X, "//div[contains(@class, 'portal-seletor-tipo-data')]")
PORTAL_TIPO_DATA_APROVACAO = (X, "//li[@data-value='data-aprovacao']")
PORTAL_PERIODO = (X, "//*[@id='portal-periodo-container']/parent::*")
PORTAL_PERIODO_INTERVALO = (X, "//li[contains(text(), 'Intervalo de datas')]")
PORTAL_CAMPO_INTERVALO = (ID, "portal-intervalo-datas")
PORTAL_CALENDARIO_APLICAR = (X, "//button[contains(@class, 'portal-calendario-aplicar')]")
PORTAL_ABA_DOCUMENTO_FISCAL = (X, "//span[text()='Documento fiscal']")
PORTAL_FILTRO_STATUS_COMPROVANTE = (ID, "portal-filtro-status-comprovante")
PORTAL_OPCAO_APROVADO = (X, "//td[text()='Aprovado']")   # o status de negócio, como a tela escreve
PORTAL_FILTRO_SALVAR = (X, "//button[@id='portal-filtro-salvar']")
PORTAL_MODAL_FECHAR = (X, "//div[contains(@class, 'portal-modal-fechar')]")
PORTAL_ABA_CLIENTE = (X, "//span[text()='Cliente']")
PORTAL_FILTRO_SEGMENTO_CLIENTE = (ID, "portal-filtro-segmento-cliente")
PORTAL_LINK_TODOS = (X, "//a[contains(text(), 'Todos') and contains(@class, 'portal-tabela-link')]")
PORTAL_TABELA_FILTROS_PROXIMA = (ID, "portal-tabela-filtros-proxima")
PORTAL_BOTAO_GERAR_RELATORIO = (X, "//div[@id='portal-filtro-avancado']//a[contains(@class, 'portal-botao-filtrar')]")
PORTAL_PREFIXO_ARQUIVO_RELATORIO = "relatorio_comprovantes"
PORTAL_LINK_ARQUIVO = (X, "(//a[contains(@class, 'portal-link-arquivo') and "
                          f"contains(text(), '{PORTAL_PREFIXO_ARQUIVO_RELATORIO}')])[1]")

# ══════════════════════════════════════════════════════════════════════════════
# RELATORIO de viagens (painel de BI)
# ══════════════════════════════════════════════════════════════════════════════

BI_LOGIN_USUARIO = (X, "//input[@name='bi-usuario']")
BI_LOGIN_SENHA = (X, "//input[@name='bi-senha']")
BI_LOGIN_ENTRAR = (X, "//button[@type='submit' and @id='bi-entrar']")
BI_IFRAME_PAINEL = (X, "//iframe[@title='Painel de indicadores']")
BI_FILTRO_REGIAO_CAIXA = (X, "//div[@data-filtro='regiao']//div[contains(@class, 'bi-filtro-caixa')]")
BI_FILTRO_OPCAO_TODOS = (X, "//div[@data-filtro='regiao']//div[contains(@class, 'bi-filtro-opcao') "
                            "and @data-valor='__todos__']//input")
# {regiao} vem do .env (BI_REGIAO), já sem aspas (ver relatorio_viagens._literal_xpath).
BI_FILTRO_OPCAO_REGIAO_XPATH = ("//div[@data-filtro='regiao']//div[contains(@class, 'bi-filtro-opcao') "
                                "and @data-valor='{regiao}']//input")
BI_FILTRO_APLICAR = (X, "//button[contains(@class, 'bi-filtro-aplicar')]")
BI_BOTAO_EXPORTAR = (X, "//button[@id='bi-botao-exportar']")
BI_MENU_EXPORTAR_TABELA = (X, "//div[@data-teste='bi-menu-exportar-tabela']")
BI_FORMATO_CSV = (X, "//label[@data-teste='bi-formato-csv']")
BI_CONFIRMAR_EXPORTACAO = (X, "//button[@data-teste='bi-confirmar-exportacao']")
