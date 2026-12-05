"""
Configuração do validador de canhotos (e do pipeline).

Tudo que muda de uma máquina para outra (usuários, URLs, modo de operação) vem do arquivo
`.env` na RAIZ do projeto; o modelo está em `.env.exemplo`. Segredos (senhas, tokens, a URL do
Apps Script) NÃO ficam no `.env`: vêm do cofre de credenciais do sistema (ver `cofre.py`).

As pastas de dados (dossiês, logs, perfis do Chrome, banco) ficam em `dados/`, ancoradas em
`Path(__file__)`. Assim não importa de qual pasta o robô é chamado — o Agendador de Tarefas do
Windows, por exemplo, roda a partir de C:\\Windows\\System32 se ninguém disser o contrário, e um
caminho relativo espalharia os arquivos pelo disco. `dados/` está no `.gitignore`.
"""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv

PASTA = Path(__file__).resolve().parent          # src/
RAIZ = PASTA.parent
load_dotenv(RAIZ / ".env")
# Segredos: do cofre, DEPOIS do load_dotenv (um load_dotenv(override=True) depois apagaria o cofre).
import cofre  # noqa: E402
cofre.carregar()
# HTTPS sempre conferido (certificados do sistema via truststore). Não há chave para desligar.
import tls  # noqa: E402,F401
import mascarar  # noqa: E402


def _txt(nome: str, padrao: str = "") -> str:
    return (os.getenv(nome) or padrao).strip()


def _int(nome: str, padrao: int) -> int:
    try:
        return int(_txt(nome, str(padrao)))
    except ValueError:
        return padrao


def _bool(nome: str, padrao: bool) -> bool:
    return _txt(nome, "1" if padrao else "0").lower() in ("1", "true", "sim", "s", "yes")


# ── Modo de operação ─────────────────────────────────────────────────────────
# SOMBRA: faz tudo — coleta, leitura, TMS, decisão — MENOS clicar em "aprovar".
#         Registra "aprovaria" no dossiê. É o modo para medir o robô contra a assistente.
# ATIVO:  aprova de verdade no portal.
MODO = _txt("MODO", "SOMBRA").upper()
if MODO not in ("SOMBRA", "ATIVO"):
    MODO = "SOMBRA"

# ── Portal de comprovantes ───────────────────────────────────────────────────
PORTAL_URL_LOGIN = _txt("PORTAL_URL")
PORTAL_USUARIO = _txt("PORTAL_USUARIO")
PORTAL_SENHA = _txt("PORTAL_SENHA")             # cofre
# A base sai da URL de login, a não ser que o .env diga outra.
PORTAL_BASE = (_txt("PORTAL_BASE") or PORTAL_URL_LOGIN.split("/login")[0]).rstrip("/")
PORTAL_CAMINHO_FILA = _txt("PORTAL_CAMINHO_FILA", "portal-fila")
PORTAL_URL_FILA = f"{PORTAL_BASE}/{PORTAL_CAMINHO_FILA}"

# ── TMS ──────────────────────────────────────────────────────────────────────
TMS_URL = _txt("TMS_URL")
TMS_USUARIO = _txt("TMS_USUARIO")
TMS_SENHA = _txt("TMS_SENHA")                   # cofre
# A busca por NF no TMS começa em 01/01 de (ano atual - N). Viagem mais antiga que
# isso volta "Consulta vazia" e a ocorrência vai para o humano.
TMS_ANOS_PARA_VOLTAR = _int("TMS_ANOS_PARA_VOLTAR", 1)

# ── n8n ──────────────────────────────────────────────────────────────────────
# Webhook do workflow "CANHOTO - LEITOR IA". Ver docs/N8N.md.
N8N_WEBHOOK_LEITOR = _txt("N8N_WEBHOOK_LEITOR")
# Webhook do workflow "CANHOTO - REGISTRO" (grava o resumo no Google Sheets).
# Vazio = não envia; o dossiê local e o banco continuam valendo.
N8N_WEBHOOK_REGISTRO = _txt("N8N_WEBHOOK_REGISTRO")
# Header Auth dos dois webhooks: o nome vai no .env, o VALOR vem do cofre. A URL do webhook não é
# segredo — quem não tem o cabeçalho recebe 403 do n8n.
N8N_HEADER_NOME = _txt("N8N_HEADER_NOME", "X-Token")
N8N_HEADER_VALOR = _txt("N8N_HEADER_VALOR")     # cofre


def problema_webhook(url: str) -> str:
    """
    Por que este webhook NÃO pode ser chamado ("" = pode). Regras da vitrine:
      · sem o valor do cabeçalho de autenticação, não chama (o original mandava sem cabeçalho);
      · só HTTPS (HTTP só para localhost, em teste local) — o arquivo enviado tem dado pessoal.
    """
    if not url:
        return "URL do webhook vazia no .env"
    if not N8N_HEADER_VALOR:
        return "N8N_HEADER_VALOR não está no cofre (python src/cofre.py definir N8N_HEADER_VALOR)"
    local = url.startswith(("http://localhost", "http://127.0.0.1"))
    if not (url.startswith("https://") or local):
        return "o webhook precisa ser HTTPS"
    return ""


def cabecalhos_n8n() -> dict[str, str]:
    return {N8N_HEADER_NOME: N8N_HEADER_VALOR}

# ── Desempenho e limites ─────────────────────────────────────────────────────
IA_PARALELO = max(1, _int("IA_PARALELO", 4))          # leituras simultâneas no n8n
# Segunda leitura com o modelo mais forte (decisão do dono do processo). O Python manda
# modelo=forte ao n8n; o nó do Gemini escolhe o modelo por expressão (docs/N8N.md §3).
# Se o n8n ainda não tiver a expressão, o campo é ignorado e a releitura usa o mesmo modelo.
RELEITURA_FORTE = _bool("RELEITURA_FORTE", True)
# Máximo de cliques em "aprovar" por ciclo no modo ATIVO (0 = sem limite). Nos primeiros dias
# de ATIVO, um número baixo limita o estrago se algo sair do esperado. O que passar do limite
# continua decidido e é aprovado no próximo ciclo.
LIMITE_APROVACOES_POR_CICLO = _int("LIMITE_APROVACOES_POR_CICLO", 0)
# Ocorrência "ocupada" (reserva de outro usuário) na hora de aprovar: quantas rodadas de nova
# tentativa no MESMO ciclo, e a espera antes de cada uma (cresce: 1x, 2x, 3x...). O que sobrar
# vai para o próximo ciclo.
OCUPADA_RODADAS = _int("OCUPADA_RODADAS", 5)
OCUPADA_ESPERA_S = _int("OCUPADA_ESPERA_S", 60)
IA_TIMEOUT = _int("IA_TIMEOUT", 120)                   # segundos por leitura
MAX_TENTATIVAS = max(1, _int("MAX_TENTATIVAS", 3))     # erros antes de mandar para o humano
LIMITE_POR_CICLO = _int("LIMITE_POR_CICLO", 0)         # 0 = sem limite
RETENCAO_DIAS = _int("RETENCAO_DIAS", 90)              # dossiês mais velhos são apagados
TRAVA_MAX_MINUTOS = _int("TRAVA_MAX_MINUTOS", 60)      # trava mais velha que isso é órfã

# ── Navegador ────────────────────────────────────────────────────────────────
HEADLESS = _bool("HEADLESS", False)
TIMEOUT_TELA = _int("TIMEOUT_TELA", 20)

# ── Pastas ───────────────────────────────────────────────────────────────────
PASTA_DADOS = Path(_txt("PASTA_DADOS") or RAIZ / "dados")
PASTA_DOSSIES = Path(_txt("PASTA_DOSSIES") or PASTA_DADOS / "dossies")
PASTA_LOGS = Path(_txt("PASTA_LOGS") or PASTA_DADOS / "logs")
PASTA_PERFIS = PASTA_DADOS / "perfis"
PASTA_DOWNLOADS = PASTA_DADOS / "downloads"          # relatórios baixados pelo bot de pagamentos
BANCO = PASTA_DADOS / "canhotos.db"
TRAVA = PASTA_DADOS / "validador.lock"

# ── Pipeline (validador → bot_pagamentos → conferência). Ver pipeline.py ──────
# PIPELINE_PAGAR=0: o pipeline NÃO roda o bot_pagamentos (só valida e confere).
# É a chave geral do pagamento: só vire para 1 quando decidir ligar o pagamento.
PIPELINE_PAGAR = _bool("PIPELINE_PAGAR", False)
# PIPELINE_PARALELO=1: o validador e a FASE 1 do bot_pagamentos (pagar as pendentes + baixar o
# relatório de viagens) rodam AO MESMO TEMPO; a FASE 2 (relatório do portal, cruzamento, pagar
# as novas) vem depois. 0 = tudo em fila.
PIPELINE_PARALELO = _bool("PIPELINE_PARALELO", False)
# Vigia do pipeline: etapa que fica tanto tempo SEM ESCREVER NADA é dada como travada, é
# encerrada (com o Chrome dela) e recomeça — até PIPELINE_REINICIOS vezes por rodada.
PIPELINE_INATIVIDADE_S = _int("PIPELINE_INATIVIDADE_S", 300)
PIPELINE_REINICIOS = _int("PIPELINE_REINICIOS", 2)
# O bot_pagamentos tem os PRÓPRIOS tempos e a própria recuperação, e o download do relatório de
# viagens fica calado por vários minutos. Para ele, o vigia só pega travamento de verdade:
# 15 min sem escrever nada. 0 = sem vigia nessa etapa.
PIPELINE_INATIVIDADE_PAGAMENTOS_S = _int("PIPELINE_INATIVIDADE_PAGAMENTOS_S", 900)
# Recuperação dentro do ciclo: se o navegador morrer ou a internet cair, espera a internet
# voltar por até este tempo, reabre o Chrome, refaz o login e continua.
RECUPERACAO_MAX_S = _int("RECUPERACAO_MAX_S", 300)

for _p in (PASTA_DOSSIES, PASTA_LOGS, PASTA_PERFIS, PASTA_DOWNLOADS):
    _p.mkdir(parents=True, exist_ok=True)


def configurar_log(nome_arquivo: str = "validador.log") -> None:
    """
    Log em arquivo (girando a cada 5 MB, guarda 10) e na tela, com dado pessoal MASCARADO
    (CPF, placa, nome do motorista — ver mascarar.py) nos dois.

    ⚠️ Configurado de propósito por FUNÇÃO chamada no início do `main`, e não com
    `logging.basicConfig` solto no topo de um módulo: um `basicConfig` chamado ao importar outro
    módulo faz o segundo virar nada (foi o que deixou um log de produção com 0 bytes por semanas).
    Aqui os handlers são instalados à força no logger raiz.
    """
    # O console do Windows não é UTF-8 por padrão; sem isto, acento e ✅ viram erro de log.
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    raiz = logging.getLogger()
    raiz.setLevel(logging.INFO)
    for h in list(raiz.handlers):
        raiz.removeHandler(h)

    formato = mascarar.FormatadorMascarado("%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                                           datefmt="%Y-%m-%d %H:%M:%S")
    arquivo = RotatingFileHandler(PASTA_LOGS / nome_arquivo, maxBytes=5_000_000,
                                  backupCount=10, encoding="utf-8")
    tela = logging.StreamHandler(sys.stdout)
    for h in (arquivo, tela):
        h.setFormatter(formato)
        h.addFilter(mascarar.FiltroDadosPessoais())
        raiz.addHandler(h)

    # Selenium e urllib3 falam demais em INFO.
    for barulhento in ("selenium", "urllib3"):
        logging.getLogger(barulhento).setLevel(logging.WARNING)
