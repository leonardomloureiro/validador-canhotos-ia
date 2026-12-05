"""
Regras de aprovação do canhoto — a parte que DECIDE.

Este módulo não abre navegador, não chama IA, não lê arquivo. Recebe dados prontos e
devolve uma decisão. Por isso dá para testar cada regra com casos reais, sem site nenhum
(ver `testes/test_regras.py`), e por isso toda aprovação tem uma linha de código
apontável como responsável.

Princípio do projeto: O AGENTE LÊ, O CÓDIGO CONFERE. O agente de IA transcreve o que vê
no documento e NUNCA recebe a NF esperada. Quem compara é este arquivo. Foi mostrar o
valor esperado ao agente que fez o AGENTE TARIFA do bot de complementares "confirmar"
um valor que não estava na imagem.

Regras do dono do processo, na ordem em que o código aplica:

  1. A NF da tela do portal aparece em algum documento (NF-e, canhoto, ticket)
     → APROVAR. Só o NÚMERO precisa bater; a série não.
  2. Senão, há CT-e lido → TMS: filtra pela NF da tela; existe linha com o mesmo CT-e
     → APROVAR.
  3. Senão, há TICKET com motorista e placa → TMS: mesma busca; existe linha com o
     motorista E uma das placas → APROVAR.
  4. Qualquer outra coisa → HUMANO, com o motivo escrito. O robô NUNCA recusa.

Detalhes de cada regra e exemplos em REGRAS.md.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

# Ações possíveis de uma decisão.
APROVAR = "APROVAR"
TMS = "TMS"          # precisa conferir no TMS antes de decidir
HUMANO = "HUMANO"

# Tipos de documento que o agente devolve (ver agentes/leitor-canhoto.md).
TIPOS = ("NFE", "CANHOTO", "CTE", "TICKET", "ILEGIVEL")


@dataclass
class Decisao:
    acao: str                                   # APROVAR | TMS | HUMANO
    regra: str                                  # código curto da regra que decidiu
    motivo: str                                 # frase para pessoa ler
    evidencia: dict[str, Any] = field(default_factory=dict)
    # Preenchido quando acao == TMS: o que procurar na tabela do TMS.
    ctes: list[str] = field(default_factory=list)
    pares_ticket: list[dict[str, Any]] = field(default_factory=list)
    # Motorista + placa de QUALQUER documento da ocorrência: a trava da regra do CT-e.
    pares_cte: list[dict[str, Any]] = field(default_factory=list)

    def como_dict(self) -> dict[str, Any]:
        return {
            "acao": self.acao, "regra": self.regra, "motivo": self.motivo,
            "evidencia": self.evidencia, "ctes": self.ctes, "pares_ticket": self.pares_ticket,
            "pares_cte": self.pares_cte,
        }


# ═════════════════════════════════════════════════════════════════════════════
# 1. NORMALIZAÇÃO
# ═════════════════════════════════════════════════════════════════════════════

def so_digitos(texto: Any) -> str:
    return re.sub(r"\D", "", str(texto or ""))


def numero_limpo(texto: Any) -> str:
    """'000038120' e '38120' são o mesmo número. Vazio continua vazio."""
    d = so_digitos(texto)
    return d.lstrip("0") or ("0" if d else "")


def nf_da_tela(texto: Any) -> dict[str, str]:
    """
    A tela do portal mostra a NF como 'série-número': '10-27491', '1-114',
    '2-301641'. Sem hífen, o texto inteiro é o número.

    A série é guardada só para o dossiê. Regra do dono do processo: SÓ O NÚMERO precisa bater.
    Caso real que motivou: ticket do Cliente Alfa com 'Série 0' para a NF '2-59521' da tela.
    """
    bruto = str(texto or "").strip()
    if "-" in bruto:
        serie, numero = bruto.rsplit("-", 1)
    else:
        serie, numero = "", bruto
    return {"bruto": bruto, "serie": numero_limpo(serie), "numero": numero_limpo(numero)}


def sem_acento(texto: Any) -> str:
    s = str(texto or "")
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


# ═════════════════════════════════════════════════════════════════════════════
# 2. CHAVE DE ACESSO (44 dígitos)
# ═════════════════════════════════════════════════════════════════════════════
# Layout: UF(2) AAMM(4) CNPJ(14) MODELO(2) SÉRIE(3) NÚMERO(9) TPEMIS(1) CÓDIGO(8) DV(1)
# Modelo 55 = NF-e, 57 = CT-e.
#
# O dígito verificador é a ÚNICA conferência matematicamente certa de que a IA leu os
# 44 números sem errar nenhum. Chave com DV errado não aprova nada — só vai para o
# dossiê como "chave lida com erro".

def dv_chave(primeiros_43: str) -> int:
    soma, peso = 0, 2
    for d in reversed(primeiros_43):
        soma += int(d) * peso
        peso = 2 if peso == 9 else peso + 1
    resto = 11 - soma % 11
    return 0 if resto >= 10 else resto


def decompor_chave(texto: Any) -> dict[str, Any] | None:
    """Devolve as partes da chave, ou None se não tiver 44 dígitos."""
    c = so_digitos(texto)
    if len(c) != 44:
        return None
    return {
        "chave": c,
        "uf": c[0:2], "aamm": c[2:6], "cnpj": c[6:20], "modelo": c[20:22],
        "serie": numero_limpo(c[22:25]), "numero": numero_limpo(c[25:34]),
        "dv_valido": dv_chave(c[:43]) == int(c[43]),
    }


# ═════════════════════════════════════════════════════════════════════════════
# 3. MOTORISTA E PLACA
# ═════════════════════════════════════════════════════════════════════════════

# Placa antiga (ABC1234) e Mercosul (ABC1C34) são a MESMA placa: na conversão, o 5º
# caractere troca o dígito pela letra de mesma posição (0→A, 1→B ... 9→J). O TMS e o
# ticket nem sempre usam o mesmo formato, então os dois lados viram Mercosul antes de
# comparar.
_DIGITO_PARA_LETRA = {str(i): chr(ord("A") + i) for i in range(10)}


def _limpa_placa(texto: Any) -> str:
    """
    Tira o que não é placa: separadores, a UF que alguns tickets grudam ("FIC1E83/PR",
    ocorrência 711081) e as letras O/I lidas no lugar de 0/1 nas posições que são sempre
    número ("FICOC12" = FIC0C12).
    """
    p = re.sub(r"[^A-Z0-9]", "", sem_acento(texto).upper())
    m = re.search(r"[A-Z]{3}[0-9OI][A-Z0-9][0-9OI]{2}", p)
    if not m:
        return p
    letras = list(m.group(0))
    for i in (3, 5, 6):
        letras[i] = {"O": "0", "I": "1"}.get(letras[i], letras[i])
    return "".join(letras)


def placa_canonica(texto: Any) -> str:
    p = _limpa_placa(texto)
    if re.fullmatch(r"[A-Z]{3}[0-9]{4}", p):
        p = p[:4] + _DIGITO_PARA_LETRA[p[4]] + p[5:]
    return p


def placas_batem(placa_tms: Any, placas_documento: list[Any]) -> bool:
    """
    A placa da linha do TMS está entre as placas do documento?

    O ticket costuma trazer várias (cavalo + carretas); a coluna Veículo do TMS mostra
    uma. Regra do dono do processo: basta UMA das placas do documento bater.
    """
    alvo = placa_canonica(placa_tms)
    if len(alvo) != 7:
        return False
    return alvo in {placa_canonica(p) for p in placas_documento if p}


def _palavras_nome(texto: Any) -> list[str]:
    return [p for p in re.split(r"[^A-Z]+", sem_acento(texto).upper()) if p]


# Preposições não identificam ninguém: "JOAO DA SILVA" e "JOAO SILVA" são a mesma pessoa
# escrita por dois sistemas.
_LIGACOES = {"DA", "DE", "DO", "DAS", "DOS", "E"}


def motoristas_batem(nome_tms: Any, nome_documento: Any) -> bool:
    """
    O nome do motorista no TMS é o mesmo do documento?

    Tickets abreviam e cortam nomes ('PEDRO HENRIQUE' no ticket, 'PEDRO HENRIQUE DOS
    SANTOS' no TMS). A regra aceita quando TODAS as palavras do nome mais curto aparecem
    no mais longo, na mesma ordem, com no mínimo duas palavras.

    A ÚLTIMA palavra do nome curto pode estar CORTADA pela impressora do ticket ('ROBERVAL
    ANTENOR QUIN' = 'ANDERSON LUIZ VALADARES', ocorrência 711009; 'WELLINGTON DOS ANJOS MO' na
    Cliente Épsilon), desde que antes dela já tenham batido duas palavras inteiras.

    Não é frouxo de propósito: a regra 3 só aprova com motorista E placa batendo, na
    mesma linha do TMS, depois de filtrar pela NF. A placa é quem identifica o veículo;
    o nome confirma.
    """
    a = [p for p in _palavras_nome(nome_tms) if p not in _LIGACOES]
    b = [p for p in _palavras_nome(nome_documento) if p not in _LIGACOES]
    if not a or not b:
        return False
    if a == b:
        return True
    # Com o mesmo número de palavras, qualquer um dos dois pode ser o "cortado".
    return _contido(a, b) or _contido(b, a)


def _contido(curto: list[str], longo: list[str]) -> bool:
    """Todas as palavras de `curto` aparecem em `longo`, na ordem (a última pode estar cortada)."""
    if len(curto) < 2 or len(curto) > len(longo):
        return False
    i = 0
    for palavra in longo:
        if i >= len(curto):
            break
        alvo = curto[i]
        cortada = (i == len(curto) - 1 and i >= 2 and len(alvo) >= 2 and palavra.startswith(alvo))
        if palavra == alvo or cortada:
            i += 1
    return i == len(curto)


# ═════════════════════════════════════════════════════════════════════════════
# 4. LEITURA DO AGENTE → FATOS
# ═════════════════════════════════════════════════════════════════════════════

def documentos_de(leituras: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Achata as leituras (uma por arquivo) numa lista de documentos, cada um marcado com o
    arquivo de onde veio. Um arquivo pode ter vários documentos — o PDF do Cliente Beta tinha
    o canhoto da NF-e e dois canhotos do CT-e da Transportadora Beta.
    """
    docs: list[dict[str, Any]] = []
    for leitura in leituras:
        for i, doc in enumerate((leitura.get("leitura") or {}).get("documentos") or []):
            if isinstance(doc, dict):
                docs.append({**doc, "_arquivo": leitura.get("arquivo_id"), "_indice": i})
    return docs


# O agente às vezes devolve como NF o PESO ou o VALOR da nota ("Peso NF 39.140" na 710782,
# "Peso Nfes 49.960,000" na 711081), mesmo com o prompt proibindo. O código descarta: o
# trecho fala de peso/valor/quantidade, ou o número tem vírgula decimal (NF não tem).
_TRECHO_NAO_E_NF = re.compile(r"\b(PESO|VALOR|VLR|QTD|QUANTIDADE|TOTAL)\b")


def _parece_nf(nf: dict[str, Any]) -> bool:
    trecho = sem_acento(str(nf.get("trecho") or "")).upper()
    numero = str(nf.get("numero") or "")
    return not (_TRECHO_NAO_E_NF.search(trecho) or "," in numero)


def numeros_do_campo(texto: Any) -> list[str]:
    """
    O número lido pode vir com a SÉRIE grudada: "004/226558" (710877), "000017543-010"
    (710855), "5317/1" (710782). Juntar tudo dava "4226558", que nunca bate. Decisão do
    dono do processo: contar cada parte separada. Barra e hífen separam partes;
    o ponto é separador de milhar ("38.351", "000.014.363") e não separa. Parte com um
    dígito só (a série "4", "1") é ignorada.
    """
    bruto = str(texto or "")
    if not re.search(r"[/\-]", bruto):
        n = numero_limpo(bruto)
        return [n] if n else []
    partes = [numero_limpo(p) for p in re.split(r"[/\-]", bruto)]
    return [p for p in partes if len(p) >= 2]


def _nfs_do_documento(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Números de NF que o documento traz: os lidos direto e os de chave de NF-e válida."""
    achadas = []
    for nf in doc.get("nfs") or []:
        if not _parece_nf(nf or {}):
            continue
        for numero in numeros_do_campo((nf or {}).get("numero")):
            achadas.append({"numero": numero, "origem": "numero_lido",
                            "trecho": (nf or {}).get("trecho", "")})
    for chave in doc.get("chaves") or []:
        partes = decompor_chave(chave)
        if partes and partes["modelo"] == "55" and partes["dv_valido"]:
            achadas.append({"numero": partes["numero"], "origem": "chave_nfe",
                            "trecho": partes["chave"]})
    return achadas


def _ctes_do_documento(doc: dict[str, Any]) -> list[dict[str, Any]]:
    achados = []
    for cte in doc.get("ctes") or []:
        numero = numero_limpo((cte or {}).get("numero"))
        if numero:
            achados.append({"numero": numero, "origem": "numero_lido",
                            "trecho": (cte or {}).get("trecho", "")})
    for chave in doc.get("chaves") or []:
        partes = decompor_chave(chave)
        if partes and partes["modelo"] == "57" and partes["dv_valido"]:
            achados.append({"numero": partes["numero"], "origem": "chave_cte",
                            "trecho": partes["chave"]})
    return achados


def chaves_com_erro(docs: list[dict[str, Any]]) -> list[str]:
    """Chaves de 44 dígitos com DV errado — a IA trocou algum número. Vai para o dossiê."""
    ruins = []
    for doc in docs:
        for chave in doc.get("chaves") or []:
            partes = decompor_chave(chave)
            if partes and not partes["dv_valido"]:
                ruins.append(partes["chave"])
    return ruins


def nf_encontrada(numero_tela: str, leituras: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    Procura a NF da tela nos documentos lidos. Devolve onde achou, ou None.

    Vale para QUALQUER tipo de documento. O objetivo do processo é "achar o número da
    NF-e no documento"; o dono do processo confirmou que ticket com a NF batendo aprova direto.
    CT-e normalmente não traz a NF — se trouxer, a regra vale igual.
    """
    alvo = numero_limpo(numero_tela)
    if not alvo:
        return None
    for doc in documentos_de(leituras):
        for nf in _nfs_do_documento(doc):
            if nf["numero"] == alvo:
                return {"arquivo": doc["_arquivo"], "tipo": doc.get("tipo"), **nf}
    return None


# ═════════════════════════════════════════════════════════════════════════════
# 5. DECISÕES
# ═════════════════════════════════════════════════════════════════════════════

def checar_tela(tela: dict[str, Any]) -> Decisao | None:
    """
    Antes de gastar Gemini: a ocorrência tem exatamente uma NF e pelo menos um arquivo?
    Devolve HUMANO se não tiver, ou None se está tudo certo para seguir.
    """
    nfs = [l for l in tela.get("linhas") or [] if numero_limpo(l.get("nf"))]
    if not nfs:
        return Decisao(HUMANO, "TELA_SEM_NF", "A tela do portal não mostra NF-e para esta ocorrência.")
    # Várias NF na tela: segue, e decide em decidir_varias_nfs (regra 1b).
    if not tela.get("arquivos"):
        return Decisao(HUMANO, "SEM_ARQUIVO",
                       "Nenhum documento visível na tela da ocorrência (nem foto nem PDF).")
    return None


def nfs_da_tela(tela: dict[str, Any]) -> list[str]:
    """Números das NF da tela (uma ou várias), sem repetir, na ordem da tela."""
    vistos: list[str] = []
    for linha in tela.get("linhas") or []:
        n = nf_da_tela(linha.get("nf"))["numero"]
        if n and n not in vistos:
            vistos.append(n)
    return vistos


def todas_encontradas(nfs_tela: str | list[str], leituras: list[dict[str, Any]]) -> bool:
    """Todas as NF da tela aparecem nos documentos? (Aceita uma NF ou a lista.)"""
    alvo = [nfs_tela] if isinstance(nfs_tela, str) else list(nfs_tela)
    return bool(alvo) and all(nf_encontrada(n, leituras) for n in alvo)


def decidir_varias_nfs(nfs_tela: list[str], leituras: list[dict[str, Any]]) -> Decisao:
    """
    Ocorrência com 2 ou mais NF na tela do portal (decisão do dono do processo):
    APROVA só se TODAS as NF aparecem nos documentos — cada uma pela regra 1 (número lido ou
    chave com dígito verificador válido). Faltou uma → humano. Não há caminho pelo TMS.
    Casos que motivaram: 711498 (NF 523615 e 523614) e 711504 (523709 e 523708), do Cliente Delta.
    """
    docs = documentos_de(leituras)
    evid = {"nfs_tela": nfs_tela,
            "documentos": [{"arquivo": d["_arquivo"], "tipo": d.get("tipo"),
                            "nfs": [n["numero"] for n in _nfs_do_documento(d)]} for d in docs],
            "chaves_com_erro": chaves_com_erro(docs)}
    if not docs:
        return Decisao(HUMANO, "NADA_LIDO", "O agente não reconheceu nenhum documento nos arquivos.", evid)
    achados = {n: nf_encontrada(n, leituras) for n in nfs_tela}
    faltam = [n for n, a in achados.items() if not a]
    if not faltam:
        onde = "; ".join(f"NF {n} no {a['tipo']} (arquivo {a['arquivo']})" for n, a in achados.items())
        return Decisao(APROVAR, "TODAS_NF_NO_DOCUMENTO",
                       f"As {len(nfs_tela)} NF da ocorrência estão nos documentos: {onde}.",
                       {**evid, "achados": achados})
    lidas = sorted({n for item in evid["documentos"] for n in item["nfs"]})
    return Decisao(HUMANO, "VARIAS_NF_FALTA_ALGUMA",
                   f"A ocorrência tem {len(nfs_tela)} NF ({', '.join(nfs_tela)}); "
                   f"não achei nos documentos: {', '.join(faltam)}. "
                   f"NF lidas: {', '.join(lidas) or 'nenhuma'}.", evid)


def decidir_documentos(numero_tela: str, leituras: list[dict[str, Any]]) -> Decisao:
    """
    Regras 1 a 4, só com o que o agente leu. Pode devolver TMS, que significa "a decisão
    depende da tabela do TMS" — aí entra `decidir_tms`.
    """
    docs = documentos_de(leituras)
    evid_base = {
        "nf_tela": numero_tela,
        "documentos": [
            {"arquivo": d["_arquivo"], "tipo": d.get("tipo"),
             "nfs": [n["numero"] for n in _nfs_do_documento(d)],
             "ctes": [c["numero"] for c in _ctes_do_documento(d)],
             "motorista": d.get("motorista", ""), "placas": d.get("placas") or []}
            for d in docs
        ],
        "chaves_com_erro": chaves_com_erro(docs),
    }

    if not docs:
        return Decisao(HUMANO, "NADA_LIDO", "O agente não reconheceu nenhum documento nos arquivos.", evid_base)

    # Regra 1 — a NF da tela está em algum documento.
    achou = nf_encontrada(numero_tela, leituras)
    if achou:
        return Decisao(APROVAR, "NF_NO_DOCUMENTO",
                       f"NF {numero_tela} encontrada no documento {achou['tipo']} "
                       f"(arquivo {achou['arquivo']}, {achou['origem']}).",
                       {**evid_base, "achado": achou})

    # Regra 2 — CT-e lido: confere no TMS.
    ctes = sorted({c["numero"] for d in docs for c in _ctes_do_documento(d)})

    # Motorista + placa lidos em cada documento (qualquer tipo).
    todos_pares = []
    for d in docs:
        motorista = str(d.get("motorista") or "").strip()
        placas = [p for p in (d.get("placas") or []) if placa_canonica(p)]
        repetido = any(p["motorista"] == motorista and p["placas"] == placas for p in todos_pares)
        if motorista and placas and not repetido:  # o mesmo ticket lido duas vezes conta uma
            todos_pares.append({"motorista": motorista, "placas": placas, "arquivo": d["_arquivo"],
                                "tipo": d.get("tipo")})

    # Regra 3 — ticket com motorista e placa: confere no TMS pela NF da tela, mesmo que o
    # ticket mostre OUTRA NF. Histórico: antes o dono do processo mandava ticket com outra NF
    # para o humano (caso 711085); depois voltou atrás — na 711801 (ticket Cliente Gama
    # com NF 28336, tela 96401, motorista e placa batendo no TMS) a aprovação ESTAVA CERTA
    # ("apesar da NF ser diferente no documento, ao jogar no TMS e passar motorista e placa,
    # está certo"). A equipe também aprovou a 711085.
    ticket_com_outra_nf = any(d.get("tipo") == "TICKET" and _nfs_do_documento(d) for d in docs)
    pares = [p for p in todos_pares if p["tipo"] == "TICKET"]

    # Regra 2 — CT-e só aprova com motorista E placa batendo na mesma linha do TMS
    # (decisão do dono do processo, caso 710865: o número do CT-e se repete entre
    # filiais/séries da transportadora). Sem motorista + placa no documento, não adianta ir ao TMS.
    ctes_conferiveis = ctes if todos_pares else []

    if ctes_conferiveis or pares:
        partes = []
        if ctes_conferiveis:
            partes.append(f"CT-e lido(s): {', '.join(ctes)}, com motorista e placa")
        if pares:
            partes.append("ticket com motorista e placa")
        return Decisao(TMS, "CONFERIR_NO_TMS",
                       f"NF {numero_tela} não está nos documentos; conferir no TMS ({'; '.join(partes)}).",
                       evid_base, ctes=ctes_conferiveis, pares_ticket=pares,
                       pares_cte=todos_pares if ctes_conferiveis else [])

    if ctes:
        motivo = (f"A NF {numero_tela} não está nos documentos. CT-e lido(s): {', '.join(ctes)}, mas o "
                  f"documento não mostra motorista e placa — sem eles o CT-e não pode ser conferido "
                  f"no TMS (o número do CT-e se repete entre filiais).")
        if evid_base["chaves_com_erro"]:
            motivo += " Havia chave de 44 dígitos lida com erro (dígito verificador não confere)."
        return Decisao(HUMANO, "CTE_SEM_MOTORISTA_PLACA", motivo, evid_base)

    # Regra 4 — nada a conferir: humano, com o motivo mais útil possível.
    lidas = sorted({n for item in evid_base["documentos"] for n in item["nfs"]})
    tipos = sorted({str(item["tipo"]) for item in evid_base["documentos"]})
    if lidas:
        motivo = (f"A NF da tela é {numero_tela}, mas o documento traz outra(s): {', '.join(lidas)}. "
                  f"Documento(s): {', '.join(tipos)}.")
        if ticket_com_outra_nf:
            motivo += " O ticket não mostra motorista e placa legíveis para conferir no TMS."
        regra = "NF_DIVERGENTE"
    elif any(item["tipo"] == "TICKET" for item in evid_base["documentos"]):
        motivo = "Ticket sem a NF e sem motorista + placa legíveis para conferir no TMS."
        regra = "TICKET_INCOMPLETO"
    else:
        motivo = f"Nenhum número de NF ou CT-e legível. Documento(s): {', '.join(tipos)}."
        regra = "NF_NAO_ENCONTRADA"
    if evid_base["chaves_com_erro"]:
        motivo += " Havia chave de 44 dígitos lida com erro (dígito verificador não confere)."
    return Decisao(HUMANO, regra, motivo, evid_base)


def decidir_tms(previa: Decisao, resultado_tms: dict[str, Any]) -> Decisao:
    """Regras 2 e 3 com a tabela do TMS na mão."""
    evid = {**previa.evidencia, "tms_status": resultado_tms.get("status"),
            "tms_linhas": resultado_tms.get("linhas") or []}
    status = resultado_tms.get("status")

    if status == "VAZIA":
        return Decisao(HUMANO, "TMS_SEM_VIAGEM",
                       f"A NF {previa.evidencia.get('nf_tela')} não aparece no TMS no período pesquisado.", evid)
    if status != "OK":
        return Decisao(HUMANO, "TMS_TELA_INESPERADA",
                       f"O TMS respondeu de um jeito não previsto ({status}).", evid)

    linhas = resultado_tms.get("linhas") or []
    cte_so_numero = []  # CT-e com o número certo, mas motorista/placa de outra viagem
    for linha in linhas:
        if not (previa.ctes and numero_limpo(linha.get("numConhec")) in previa.ctes):
            continue
        for par in previa.pares_cte:
            if motoristas_batem(linha.get("motorista"), par["motorista"]) and                     placas_batem(linha.get("veiculo"), par["placas"]):
                return Decisao(APROVAR, "CTE_CONFERIDO_NO_TMS",
                               f"CT-e {numero_limpo(linha.get('numConhec'))}, motorista "
                               f"'{linha.get('motorista')}' e placa {linha.get('veiculo')} batem no TMS, "
                               f"na NF {previa.evidencia.get('nf_tela')}.",
                               {**evid, "linha_que_bateu": linha, "par_do_documento": par})
        cte_so_numero.append(linha)

    for par in previa.pares_ticket:
        for linha in linhas:
            if motoristas_batem(linha.get("motorista"), par["motorista"]) and \
                    placas_batem(linha.get("veiculo"), par["placas"]):
                return Decisao(APROVAR, "MOTORISTA_PLACA_NO_TMS",
                               f"Motorista '{linha.get('motorista')}' e placa {linha.get('veiculo')} batem "
                               f"com o ticket, na NF {previa.evidencia.get('nf_tela')}.",
                               {**evid, "linha_que_bateu": linha, "par_do_ticket": par})

    resumo = "; ".join(
        f"CT-e {l.get('numConhec', '?')} / {l.get('motorista', '?')} / {l.get('veiculo', '?')}"
        for l in linhas[:5]
    )
    procurado = []
    if previa.ctes:
        procurado.append(f"CT-e {', '.join(previa.ctes)}")
    for par in previa.pares_ticket:
        procurado.append(f"motorista '{par['motorista']}' com placa {', '.join(par['placas'])}")
    aviso = ""
    if cte_so_numero:
        l = cte_so_numero[0]
        aviso = (f" Atenção: o CT-e {numero_limpo(l.get('numConhec'))} aparece no TMS, mas com motorista "
                 f"'{l.get('motorista')}' e placa {l.get('veiculo')} (emissão {l.get('dataEmissao') or '?'}) "
                 f"— é outro CT-e com o mesmo número, ou o documento é de outra viagem.")
    for par in previa.pares_cte:
        procurado.append(f"motorista '{par['motorista']}' com placa {', '.join(par['placas'])} (do {par['tipo']})")
    return Decisao(HUMANO, "TMS_NAO_BATEU",
                   f"Procurei {' ou '.join(procurado)} e nenhuma linha do TMS bateu. Linhas: {resumo or 'nenhuma'}."
                   + aviso, evid)
