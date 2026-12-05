"""
Rastreabilidade: o que o robô viu, leu, decidiu e fez — em cada ocorrência.

Três registros, cada um com um papel:

  1. BANCO (canhotos.db, SQLite — já vem com o Python, não instala nada)
     · tabela `ocorrencias`: uma linha por ocorrência, com o ESTADO atual. É ela que
       impede reler (e pagar o Gemini de novo) uma ocorrência que já ficou para o
       humano, e impede aprovar duas vezes.
     · tabela `eventos`: tudo o que aconteceu, em ordem, nunca apagado. É o histórico.

  2. DOSSIÊ (pasta dossies/AAAA-MM-DD/<ocorrência>/)
     tela.json, os arquivos baixados, ia_<arquivo>.json (resposta completa do agente,
     com o id da execução no n8n), tms.json + print, decisao.json, print antes de aprovar.
     É o que se abre quando alguém pergunta "por que o robô aprovou a 710198?".

  3. PLANILHA (opcional, via n8n → Google Sheets)
     Uma linha-resumo por ocorrência, para a equipe consultar sem abrir pasta nenhuma.

Estados de uma ocorrência:
  HUMANO        ficou para a assistente (motivo escrito). O robô não mexe mais nela.
  APROVAR       decidido aprovar, falta clicar (modo ATIVO).
  SOMBRA        decidido aprovar, mas o modo é SOMBRA: "aprovaria".
  APROVADA      clicado em aprovar no portal.
  ERRO          falhou (rede, site, n8n). Tenta de novo no próximo ciclo, até MAX_TENTATIVAS.
  FORA_DA_FILA  saiu da fila sem o robô aprovar — alguém resolveu à mão.
"""
from __future__ import annotations

import csv
import json
import logging
import shutil
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

import config
import regras

log = logging.getLogger("registro")

HUMANO, APROVAR, SOMBRA, APROVADA, ERRO, FORA_DA_FILA = (
    "HUMANO", "APROVAR", "SOMBRA", "APROVADA", "ERRO", "FORA_DA_FILA")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS ocorrencias (
    id            INTEGER PRIMARY KEY,   -- número da ocorrência no portal
    nf            TEXT,                  -- como a tela mostra: '10-38120'
    cnpj          TEXT,
    embarcador    TEXT,
    data_entrega  TEXT,
    arquivos      TEXT,                  -- JSON: ids /img/<n> vistos na tela
    status        TEXT NOT NULL,
    regra         TEXT,                  -- código da regra que decidiu (regras.py)
    motivo        TEXT,                  -- frase para pessoa ler
    tentativas    INTEGER NOT NULL DEFAULT 0,
    dossie        TEXT,                  -- pasta do dossiê
    primeira_vez  TEXT,
    atualizado    TEXT,
    aprovado_em   TEXT
);
CREATE TABLE IF NOT EXISTS eventos (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    ocorrencia  INTEGER,
    quando      TEXT,
    ciclo       TEXT,
    etapa       TEXT,
    resumo      TEXT,
    detalhe     TEXT                     -- JSON
);
CREATE INDEX IF NOT EXISTS ix_eventos_ocorrencia ON eventos(ocorrencia);
CREATE INDEX IF NOT EXISTS ix_ocorrencias_status ON ocorrencias(status);
"""


def agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Registro:
    def __init__(self, caminho: Path = config.BANCO, ciclo: str = ""):
        self.con = sqlite3.connect(str(caminho))
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(ESQUEMA)
        self.ciclo = ciclo

    def fechar(self) -> None:
        self.con.close()

    # ── leitura ──────────────────────────────────────────────────────────────

    def obter(self, ocorrencia: int) -> dict[str, Any] | None:
        linha = self.con.execute("SELECT * FROM ocorrencias WHERE id = ?", (ocorrencia,)).fetchone()
        return dict(linha) if linha else None

    def com_status(self, *status: str) -> list[dict[str, Any]]:
        marcas = ",".join("?" * len(status))
        return [dict(l) for l in self.con.execute(
            f"SELECT * FROM ocorrencias WHERE status IN ({marcas}) ORDER BY id", status)]

    # ── escrita ──────────────────────────────────────────────────────────────

    def evento(self, ocorrencia: int | None, etapa: str, resumo: str, detalhe: Any = None) -> None:
        self.con.execute(
            "INSERT INTO eventos (ocorrencia, quando, ciclo, etapa, resumo, detalhe) VALUES (?,?,?,?,?,?)",
            (ocorrencia, agora(), self.ciclo, etapa, resumo,
             json.dumps(detalhe, ensure_ascii=False, default=str) if detalhe is not None else None))
        self.con.commit()

    def registrar_tela(self, tela: dict[str, Any], pasta: Path) -> None:
        """Grava (ou atualiza) os dados da tela do portal. Não mexe no status."""
        linha = (tela.get("linhas") or [{}])[0]
        existente = self.obter(tela["ocorrencia"])
        valores = (linha.get("nf", ""), linha.get("cnpj", ""), linha.get("embarcador", ""),
                   tela.get("data_entrega", ""), json.dumps([a["id"] for a in tela.get("arquivos") or []]),
                   str(pasta), agora())
        if existente:
            self.con.execute(
                "UPDATE ocorrencias SET nf=?, cnpj=?, embarcador=?, data_entrega=?, arquivos=?, dossie=?, "
                "atualizado=? WHERE id=?", (*valores, tela["ocorrencia"]))
        else:
            self.con.execute(
                "INSERT INTO ocorrencias (nf, cnpj, embarcador, data_entrega, arquivos, dossie, atualizado, "
                "id, status, primeira_vez) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (*valores, tela["ocorrencia"], "NOVA", agora()))
        self.con.commit()
        self.evento(tela["ocorrencia"], "tela", f"NF {linha.get('nf', '?')}, "
                    f"{len(tela.get('arquivos') or [])} arquivo(s)", tela)

    def marcar(self, ocorrencia: int, status: str, regra: str = "", motivo: str = "",
               aprovado_em: str | None = None) -> None:
        self.con.execute(
            "UPDATE ocorrencias SET status=?, regra=COALESCE(NULLIF(?, ''), regra), "
            "motivo=COALESCE(NULLIF(?, ''), motivo), atualizado=?, "
            "aprovado_em=COALESCE(?, aprovado_em) WHERE id=?",
            (status, regra, motivo, agora(), aprovado_em, ocorrencia))
        self.con.commit()
        self.evento(ocorrencia, "status", f"{status} — {regra}: {motivo}" if regra else status)

    def erro(self, ocorrencia: int, etapa: str, mensagem: str) -> int:
        """
        Conta a falha. Abaixo de MAX_TENTATIVAS fica ERRO (tenta no próximo ciclo); ao
        chegar no limite vira HUMANO — um problema que se repete não pode girar para sempre.
        Devolve o número de tentativas.
        """
        if not self.obter(ocorrencia):
            self.con.execute("INSERT INTO ocorrencias (id, status, primeira_vez, atualizado) VALUES (?,?,?,?)",
                             (ocorrencia, ERRO, agora(), agora()))
        self.con.execute("UPDATE ocorrencias SET tentativas = tentativas + 1 WHERE id=?", (ocorrencia,))
        self.con.commit()
        tentativas = self.obter(ocorrencia)["tentativas"]
        self.evento(ocorrencia, f"erro:{etapa}", mensagem)
        if tentativas >= config.MAX_TENTATIVAS:
            self.marcar(ocorrencia, HUMANO, "ERRO_REPETIDO",
                        f"Falhou {tentativas} vezes. Último erro ({etapa}): {mensagem}")
        else:
            self.marcar(ocorrencia, ERRO, f"ERRO_{etapa.upper().replace(' ', '_')}", mensagem)
        return tentativas

    # ── consulta para pessoa ─────────────────────────────────────────────────

    def relatorio(self, ocorrencia: int) -> str:
        o = self.obter(ocorrencia)
        if not o:
            return f"Ocorrência {ocorrencia} nunca passou pelo validador."
        linhas = [
            f"OCORRÊNCIA {ocorrencia}",
            f"  status:       {o['status']}",
            f"  regra:        {o['regra'] or '-'}",
            f"  motivo:       {o['motivo'] or '-'}",
            f"  NF (tela):    {o['nf'] or '-'}    CNPJ: {o['cnpj'] or '-'}    embarcador: {o['embarcador'] or '-'}",
            f"  data entrega: {o['data_entrega'] or '-'}",
            f"  arquivos:     {o['arquivos'] or '-'}",
            f"  dossiê:       {o['dossie'] or '-'}",
            f"  primeira vez: {o['primeira_vez']}    atualizado: {o['atualizado']}    aprovado em: {o['aprovado_em'] or '-'}",
            "",
            "HISTÓRICO",
        ]
        for e in self.con.execute("SELECT quando, ciclo, etapa, resumo FROM eventos WHERE ocorrencia=? ORDER BY seq",
                                  (ocorrencia,)):
            linhas.append(f"  {e['quando']}  [{e['etapa']}]  {e['resumo']}")
        return "\n".join(linhas)

    def exportar_csv(self, destino: Path, desde: str = "") -> int:
        """Todas as ocorrências (a partir de uma data, se informada) num CSV que abre no Excel."""
        consulta = "SELECT * FROM ocorrencias"
        params: tuple = ()
        if desde:
            consulta += " WHERE primeira_vez >= ?"
            params = (desde,)
        linhas = [dict(l) for l in self.con.execute(consulta + " ORDER BY id", params)]
        with destino.open("w", newline="", encoding="utf-8-sig") as f:
            if linhas:
                w = csv.DictWriter(f, fieldnames=list(linhas[0].keys()), delimiter=";")
                w.writeheader()
                w.writerows(linhas)
        return len(linhas)


# ── dossiê ───────────────────────────────────────────────────────────────────

def pasta_dossie(ocorrencia: int, existente: str | None = None) -> Path:
    """A mesma pasta para a ocorrência a vida inteira: a data é a do PRIMEIRO ciclo que a viu."""
    if existente:
        return Path(existente)
    return config.PASTA_DOSSIES / datetime.now().strftime("%Y-%m-%d") / str(ocorrencia)


def salvar_json(pasta: Path, nome: str, conteudo: Any) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / nome
    caminho.write_text(json.dumps(conteudo, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return caminho


def limpar_dossies_antigos(dias: int = config.RETENCAO_DIAS) -> int:
    """
    Os dossiês têm foto de canhoto com nome, CPF e assinatura. Não ficam para sempre.
    Apaga as pastas de data mais velhas que `dias` (o banco e os eventos ficam).
    """
    if dias <= 0:
        return 0
    limite = (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d")
    apagadas = 0
    for pasta in config.PASTA_DOSSIES.iterdir():
        if pasta.is_dir() and len(pasta.name) == 10 and pasta.name < limite:
            shutil.rmtree(pasta, ignore_errors=True)
            apagadas += 1
    return apagadas



def limpar_arquivos_antigos(con: sqlite3.Connection | None = None, dias: int = config.RETENCAO_DIAS) -> dict[str, int]:
    """
    A mesma retenção dos dossiês para o resto que guarda dado pessoal (avaliação de
    cibersegurança): planilhas de conferência (NF, embarcador, decisões), os central_*.log já
    girados (nomes de motorista, placas) e o histórico detalhado no banco (`eventos`, que guarda
    o que o TMS e o agente leram). A tabela `ocorrencias` fica: é a contagem do Resumo do mês.
    """
    if dias <= 0:
        return {}
    corte = time.time() - dias * 86400
    n = {"conferencias": 0, "logs": 0, "eventos": 0}
    for padrao, chave, pasta in (("conferencia_*.xlsx", "conferencias", config.PASTA_DADOS),
                                 ("central_*.log", "logs", config.PASTA_LOGS)):
        for arq in pasta.glob(padrao):
            try:
                if arq.stat().st_mtime < corte:
                    arq.unlink()
                    n[chave] += 1
            except OSError:
                pass  # aberto no Excel, por exemplo: fica para a próxima
    if con is not None:
        limite = (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d %H:%M:%S")
        n["eventos"] = con.execute("DELETE FROM eventos WHERE quando < ?", (limite,)).rowcount
        con.commit()
    return n

# ── planilha (via n8n) ───────────────────────────────────────────────────────

# Colunas da aba Log_Canhotos, nesta ordem. Com a aba vazia, o n8n escreve este cabeçalho
# sozinho no primeiro envio. Mudou aqui → confira a planilha (ver N8N.md §2).
COLUNAS_PLANILHA = (
    "quando", "ciclo", "modo", "ocorrencia", "nf", "embarcador", "cnpj", "data_entrega",
    "status", "regra", "motivo", "lido_pelo_agente", "tipos_documento", "tentativas",
    "arquivos", "execucoes_n8n", "dossie",
)


def enviar_resumo(linhas: list[dict[str, Any]], pendencias: list[dict[str, Any]] | None = None,
                  rodadas: list[dict[str, Any]] | None = None) -> bool:
    """
    Um POST por ciclo (o n8n separa e grava no Sheets):
      · "linhas"     → aba Log_Canhotos (tudo o que o robô decidiu, uma linha por decisão);
      · "pendencias" → aba Pendentes_Robo (só o que ficou para a analista; uma linha por
                       ocorrência, atualizada quando ela sai da fila).
    Falhar aqui NÃO para o robô: a planilha é cópia de conveniência — a verdade está no banco.
    Devolve True se o n8n aceitou.
    """
    pendencias = pendencias or []
    rodadas = rodadas or []  # aba Painel: uma linha por rodada do pipeline (pipeline.py)
    if not config.N8N_WEBHOOK_REGISTRO or not (linhas or pendencias or rodadas):
        return False
    problema = config.problema_webhook(config.N8N_WEBHOOK_REGISTRO)
    if problema:
        log.warning("⚠️  planilha: resumo não enviado — %s", problema)
        return False
    cabecalhos = config.cabecalhos_n8n()
    try:
        r = requests.post(config.N8N_WEBHOOK_REGISTRO,
                          json={"linhas": linhas, "pendencias": pendencias, "rodadas": rodadas},
                          headers=cabecalhos, timeout=30)
    except requests.RequestException as e:
        log.warning("⚠️  planilha: não consegui enviar o resumo (%s)", type(e).__name__)
        return False
    if r.status_code != 200:
        log.warning("⚠️  planilha: n8n respondeu HTTP %s — resumo não gravado", r.status_code)
        return False
    log.info("   planilha: %s linha(s) no log, %s pendência(s)%s", len(linhas), len(pendencias),
             f", {len(rodadas)} rodada(s) no painel" if rodadas else "")
    return True


# ── Pendentes_Robo: a lista de trabalho da analista ──────────────────────────
# Uma linha por ocorrência que o robô deixou para a pessoa. Feita para quem NÃO é técnico:
# o motivo em português simples, os links dos documentos e a situação. A coluna
# "Ocorrência" é a chave: quando a ocorrência sai da fila do portal, a MESMA linha vira
# RESOLVIDA (o n8n usa "Append or Update" casando por ela).
COLUNAS_PENDENCIAS = (
    "Ocorrência", "NF", "Embarcador", "CNPJ", "Data entrega", "Por que ficou com você",
    "O que o robô leu", "Documentos", "Situação", "Entrou na lista", "Saiu da lista", "Dossiê",
)

# Regra técnica → frase para a analista.
MOTIVO_SIMPLES = {
    "NF_DIVERGENTE": "O documento é de OUTRA nota fiscal (ou o robô leu o número errado)",
    "NF_NAO_ENCONTRADA": "O robô não achou o número da nota fiscal no documento",
    "NADA_LIDO": "O robô não conseguiu ler nenhum documento (foto ilegível?)",
    "TICKET_INCOMPLETO": "Ticket sem nota fiscal e sem motorista/placa legíveis",
    "CTE_SEM_MOTORISTA_PLACA": "Só tem CT-e, sem motorista e placa para o robô conferir no TMS",
    "TMS_NAO_BATEU": "Motorista ou placa do documento não batem com a viagem no TMS",
    "TMS_SEM_VIAGEM": "A nota fiscal não aparece no TMS",
    "TMS_TELA_INESPERADA": "O TMS respondeu de um jeito que o robô não entendeu",
    "VARIAS_NF_FALTA_ALGUMA": "A ocorrência tem várias notas e falta pelo menos uma no documento",
    "SEM_ARQUIVO": "Ocorrência sem documento anexado",
    "TELA_SEM_NF": "A tela do portal não mostra nota fiscal",
    "ERRO_REPETIDO": "O robô tentou 3 vezes e não conseguiu ler (erro técnico)",
    "APROVADA_MAS_NA_FILA": "O robô aprovou, mas a ocorrência continua na fila — conferir",
}


def _links_documentos(arquivos_json: str) -> str:
    try:
        ids = json.loads(arquivos_json or "[]")
    except ValueError:
        ids = []
    return "\n".join(f"{config.PORTAL_BASE}/img/{i}" for i in ids)


def linha_pendencia(reg: Registro, ocorrencia: int, lido: str = "") -> dict[str, Any]:
    """Linha nova na aba Pendentes_Robo (situação PENDENTE)."""
    o = reg.obter(ocorrencia) or {}
    regra = o.get("regra") or ""
    simples = MOTIVO_SIMPLES.get(regra, "Ver o detalhe")
    valores = {
        "Ocorrência": ocorrencia, "NF": o.get("nf", ""), "Embarcador": o.get("embarcador", ""),
        "CNPJ": o.get("cnpj", ""), "Data entrega": o.get("data_entrega", ""),
        "Por que ficou com você": f"{simples}. Detalhe: {o.get('motivo', '')}",
        "O que o robô leu": lido, "Documentos": _links_documentos(o.get("arquivos", "")),
        "Situação": "PENDENTE", "Entrou na lista": agora(), "Saiu da lista": "",
        "Dossiê": o.get("dossie", ""),
    }
    return {c: valores[c] for c in COLUNAS_PENDENCIAS}


def linha_pendencia_resolvida(ocorrencia: int) -> dict[str, Any]:
    """Atualiza a MESMA linha quando a ocorrência sai da fila (alguém aprovou ou recusou)."""
    return {"Ocorrência": ocorrencia, "Situação": "RESOLVIDA (saiu da fila)", "Saiu da lista": agora()}


def resumir_leituras(resultados: list[dict[str, Any]]) -> str:
    """
    O que o agente respondeu, numa linha que dá para ler na planilha. Um bloco por arquivo:

        50111263: CANHOTO (NF 27491) · CTE (CT-e 5501) | 50111264: TICKET (NF 100; mot. JOAO
        DA SILVA; placas ABC1D23, XYZ9A87)

    Chave de 44 dígitos aparece já decodificada ("chave NF 38120", "chave CT-e 812") ou como
    "chave com erro" se o dígito verificador não bater. Arquivo sem leitura aparece com o
    motivo. A resposta completa continua no dossiê (ia_<arquivo>.json).
    """
    blocos = []
    for r in resultados:
        aid = f"{r.get('arquivo_id', '?')}{' (releitura)' if r.get('releitura') else ''}"
        if not r.get("ok"):
            blocos.append(f"{aid}: {'não lido' if r.get('pulado') else 'ERRO'} — {r.get('erro', '')}")
            continue
        docs = []
        for d in (r.get("leitura") or {}).get("documentos") or []:
            partes = []
            nfs = [str(n.get("numero")) for n in d.get("nfs") or [] if n.get("numero")]
            ctes = [str(c.get("numero")) for c in d.get("ctes") or [] if c.get("numero")]
            if nfs:
                partes.append("NF " + ", ".join(nfs))
            if ctes:
                partes.append("CT-e " + ", ".join(ctes))
            for chave in d.get("chaves") or []:
                p = regras.decompor_chave(chave)
                if not p or not p["dv_valido"]:
                    partes.append("chave com erro")
                else:
                    tipo_chave = {"55": "NF", "57": "CT-e"}.get(p["modelo"], f"modelo {p['modelo']}")
                    partes.append(f"chave {tipo_chave} {p['numero']}")
            if d.get("motorista"):
                partes.append("mot. " + str(d["motorista"]))
            if d.get("placas"):
                partes.append("placas " + ", ".join(map(str, d["placas"])))
            if d.get("legibilidade") and d["legibilidade"] != "BOA":
                partes.append(f"legibilidade {d['legibilidade']}")
            docs.append(f"{d.get('tipo', '?')} ({'; '.join(partes)})" if partes else str(d.get("tipo", "?")))
        blocos.append(f"{aid}: " + (" · ".join(docs) or "nenhum documento"))
    return " | ".join(blocos)[:3000]  # célula do Sheets aguenta mais, mas linha gigante não se lê


def linha_resumo(reg: Registro, ocorrencia: int, modo: str, tipos: str = "", execucoes: str = "",
                 lido: str = "") -> dict[str, Any]:
    o = reg.obter(ocorrencia) or {}
    valores = {
        "quando": agora(), "ciclo": reg.ciclo, "modo": modo, "ocorrencia": ocorrencia,
        "nf": o.get("nf", ""), "embarcador": o.get("embarcador", ""), "cnpj": o.get("cnpj", ""),
        "data_entrega": o.get("data_entrega", ""), "status": o.get("status", ""),
        "regra": o.get("regra", ""), "motivo": o.get("motivo", ""), "lido_pelo_agente": lido,
        "tipos_documento": tipos, "tentativas": o.get("tentativas", ""),
        "arquivos": o.get("arquivos", ""), "execucoes_n8n": execucoes, "dossie": o.get("dossie", ""),
    }
    return {c: valores[c] for c in COLUNAS_PLANILHA}


def redecidir_do_dossie(pasta: Path):
    """
    Refaz a decisão de uma ocorrência com as REGRAS DE AGORA, a partir do que ficou salvo no
    dossiê (tela.json, ia_*.json, tms.json). Usado logo antes do clique em aprovar: uma
    decisão tomada em modo SOMBRA, dias atrás e com regras antigas, nunca vira aprovação sem
    passar pelas regras atuais. Devolve None quando o dossiê não tem o necessário.
    """
    import leitor_ia  # aqui dentro: leitor_ia puxa o navegador, que o resto do registro não precisa
    tela_f = pasta / "tela.json"
    if not tela_f.exists():
        return None
    tela = json.loads(tela_f.read_text(encoding="utf-8"))
    nfs = regras.nfs_da_tela(tela)
    lidos = []
    for f in sorted(pasta.glob("ia_*.json")):
        r = json.loads(f.read_text(encoding="utf-8"))
        if r.get("ok"):
            r["leitura"] = leitor_ia._normalizar(r.get("leitura"))
            lidos.append(r)
    if not nfs or not lidos:
        return None
    if len(nfs) > 1:
        return regras.decidir_varias_nfs(nfs, lidos)
    d = regras.decidir_documentos(nfs[0], lidos)
    if d.acao == regras.TMS:
        tms = pasta / "tms.json"
        if not tms.exists():
            return None
        d = regras.decidir_tms(d, json.loads(tms.read_text(encoding="utf-8")))
    return d


def tempo_decorrido(inicio: float) -> str:
    return f"{time.time() - inicio:.1f}s"
