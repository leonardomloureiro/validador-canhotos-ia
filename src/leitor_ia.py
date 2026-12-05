"""
Ponte com o n8n: manda UM arquivo para o webhook do workflow "CANHOTO - LEITOR IA" e
recebe de volta o JSON com o que o agente leu.

É o mesmo padrão que o bot_pagamentos usa com o Apps Script do Google Sheets
(`requests.post(URL_WEBAPP_SHEETS, json=...)` e lê a resposta): o Python faz uma
requisição, o n8n trabalha e responde na mesma conexão. A diferença é que aqui vai um
arquivo junto (multipart/form-data, como um formulário de upload).

O agente NÃO recebe a NF esperada — só o arquivo. Ver regras.py, "o agente lê, o código
confere".
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import requests

import config
import regras
from navegador import ErroRobo

log = logging.getLogger("leitor_ia")


def _normalizar(leitura: Any) -> dict[str, Any]:
    """
    Garante o formato que regras.py espera, mesmo se o modelo devolver algo torto
    (lista no lugar de objeto, placa como texto, campo faltando). O que chegou de verdade
    continua guardado em `resposta_bruta` no dossiê.
    """
    if not isinstance(leitura, dict):
        return {"documentos": []}
    docs = []
    for d in leitura.get("documentos") or []:
        if not isinstance(d, dict):
            continue
        placas = d.get("placas") or []
        if isinstance(placas, str):
            placas = [p for p in placas.replace(";", ",").split(",") if p.strip()]
        tipo = str(d.get("tipo") or "").upper().strip()
        docs.append({
            "tipo": tipo if tipo in regras.TIPOS else "ILEGIVEL",
            "tipo_original": d.get("tipo"),
            "pagina": d.get("pagina"),
            "nfs": [n for n in (d.get("nfs") or []) if isinstance(n, dict)],
            "ctes": [c for c in (d.get("ctes") or []) if isinstance(c, dict)],
            "chaves": [str(c) for c in (d.get("chaves") or []) if c],
            "motorista": str(d.get("motorista") or ""),
            "placas": [str(p).strip() for p in placas],
            "legibilidade": d.get("legibilidade", ""),
            "observacao": d.get("observacao", ""),
        })
    return {"documentos": docs}


def ler_arquivo(arquivo: dict[str, Any], ocorrencia: int, forte: bool = False) -> dict[str, Any]:
    """Uma leitura. Tenta 2 vezes em erro de rede ou 5xx do n8n. Erro definitivo → ErroRobo."""
    problema = config.problema_webhook(config.N8N_WEBHOOK_LEITOR)
    if problema:
        raise ErroRobo(f"leitor IA: {problema}", "leitura IA")
    cabecalhos = config.cabecalhos_n8n()
    caminho = Path(arquivo["caminho"])

    for tentativa in range(1, len(_ESPERAS_GEMINI) + 1):
        inicio = time.time()
        try:
            with caminho.open("rb") as f:
                r = requests.post(
                    config.N8N_WEBHOOK_LEITOR,
                    headers=cabecalhos,
                    data={"ocorrencia": str(ocorrencia), "arquivo_id": str(arquivo["id"]),
                          **({"modelo": "forte"} if forte else {})},
                    files={"arquivo": (caminho.name, f, arquivo["mime"])},
                    timeout=config.IA_TIMEOUT,
                )
        except (requests.Timeout, requests.ConnectionError) as e:
            if tentativa >= 2:
                raise ErroRobo(f"n8n não respondeu: {type(e).__name__}", "leitura IA") from e
            time.sleep(3)
            continue

        if r.status_code >= 500 and tentativa < len(_ESPERAS_GEMINI):
            time.sleep(_ESPERAS_GEMINI[tentativa])
            continue
        if r.status_code in (401, 403):
            raise ErroRobo("n8n recusou o token (confira N8N_HEADER_NOME/N8N_HEADER_VALOR)", "leitura IA")
        if r.status_code == 404:
            raise ErroRobo("Webhook não encontrado — o workflow está ATIVO e a URL é a de produção?", "leitura IA")
        if r.status_code != 200:
            raise ErroRobo(f"n8n respondeu HTTP {r.status_code}: {r.text[:200]}", "leitura IA")
        try:
            resposta = r.json()
        except ValueError as e:
            raise ErroRobo(f"Resposta do n8n não é JSON: {r.text[:200]}", "leitura IA") from e
        if isinstance(resposta, list):
            resposta = resposta[0] if resposta else {}
        if not resposta.get("ok"):
            erro = str(resposta.get("erro", "?"))
            # Gemini sobrecarregado (já visto: parte das leituras falhando com 503,
            # 429 e JSON cortado no meio). É passageiro: espera e tenta de novo, em vez de
            # deixar a ocorrência como ERRO até o próximo ciclo.
            if _erro_passageiro(erro) and tentativa < len(_ESPERAS_GEMINI):
                log.info("   [%s] Gemini instável (%s) — nova tentativa em %ss",
                         ocorrencia, erro[:60], _ESPERAS_GEMINI[tentativa])
                time.sleep(_ESPERAS_GEMINI[tentativa])
                continue
            # O "bruto" (o que o Gemini escreveu, cortado pelo CONFERE FORMATO) vai junto: é o
            # que explica um "a resposta do Gemini não tem JSON" sem precisar abrir o n8n.
            bruto = str(resposta.get("bruto") or "").replace("\n", " ")[:300]
            raise ErroRobo(f"O n8n devolveu erro: {erro} "
                           f"(execução n8n {resposta.get('execucao_n8n', '?')})"
                           + (f" — o Gemini escreveu: {bruto}" if bruto else ""), "leitura IA")

        # Trava contra resposta trocada: o n8n devolve o que recebeu, e tem de bater.
        for campo, esperado in (("ocorrencia", ocorrencia), ("arquivo_id", arquivo["id"])):
            if campo in resposta and str(resposta[campo]) != str(esperado):
                raise ErroRobo(f"Resposta do n8n é de outro {campo}: {resposta[campo]} (esperado {esperado})",
                               "leitura IA")

        return {
            "arquivo_id": arquivo["id"],
            "ok": True,
            "leitura": _normalizar(resposta.get("leitura")),
            "modelo": resposta.get("modelo", ""),
            "versao_prompt": resposta.get("versao_prompt", ""),
            "execucao_n8n": resposta.get("execucao_n8n", ""),
            "duracao_s": round(time.time() - inicio, 1),
            "resposta_bruta": resposta,
        }
    raise ErroRobo("n8n falhou em todas as tentativas", "leitura IA")


# Espera antes da 2ª, 3ª e 4ª tentativa quando o Gemini está sobrecarregado (segundos).
# O índice 0 não é usado. Total no pior caso: ~45 s por arquivo.
_ESPERAS_GEMINI = (0, 5, 15, 25)
_SINAIS_PASSAGEIROS = ("service unavailable", "too many requests", "overloaded", "429", "503",
                       "json inválido", "não tem json", "não devolveu texto", "try again")


def _erro_passageiro(erro: str) -> bool:
    e = erro.lower()
    return any(s in e for s in _SINAIS_PASSAGEIROS)


def ler_ocorrencia(ocorrencia: int, numero_nf: str | list[str],
                   arquivos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Lê os arquivos de UMA ocorrência, em ordem, e PARA assim que algum documento trouxer
    a NF da tela ("se um já for validado, o processo já é aprovado"). Os que ficaram sem
    ler aparecem no resultado como pulados, para o dossiê mostrar por quê.

    Roda numa thread (várias ocorrências ao mesmo tempo). Não escreve no banco: devolve
    tudo para o maestro, que é o único a gravar.
    """
    resultados: list[dict[str, Any]] = []
    for i, arquivo in enumerate(arquivos):
        try:
            resultados.append(ler_arquivo(arquivo, ocorrencia))
        except ErroRobo as e:
            log.warning("   [%s] leitura do arquivo %s falhou: %s", ocorrencia, arquivo["id"], e.mensagem)
            resultados.append({"arquivo_id": arquivo["id"], "ok": False, "erro": e.mensagem})
            continue
        lidos = [x for x in resultados if x.get("ok")]
        if regras.todas_encontradas(numero_nf, lidos):  # várias NF: para só quando achou todas
            for resto in arquivos[i + 1:]:
                resultados.append({"arquivo_id": resto["id"], "ok": False, "pulado": True,
                                   "erro": "não lido: a NF já foi encontrada em arquivo anterior"})
            return resultados
    _reler_divergentes(ocorrencia, numero_nf, arquivos, resultados)
    return resultados


def _tem_nf(leitura: dict[str, Any]) -> bool:
    return any(d.get("nfs") for d in leitura["leitura"]["documentos"])


def _tem_ticket_sem_nf(leitura: dict[str, Any]) -> bool:
    return any(d.get("tipo") == "TICKET" and not d.get("nfs") for d in leitura["leitura"]["documentos"])


def _reler_divergentes(ocorrencia: int, numero_nf: str | list[str], arquivos: list[dict[str, Any]],
                       resultados: list[dict[str, Any]]) -> None:
    """
    SEGUNDA LEITURA (decisão do dono do processo). Se o agente leu alguma NF, mas
    nenhuma é a da tela, cada arquivo que trouxe NF é lido MAIS UMA VEZ antes de a
    ocorrência ir para o humano.

    Motivo: o Flash-Lite nem sempre lê igual. A foto da 710762 (NF 47758) foi lida certo três
    vezes e, na quarta, saiu "3047758" — e a ocorrência foi para o humano à toa.

    Por que isso não cria aprovação falsa: o agente NÃO sabe qual NF a tela espera. Para a
    releitura aprovar, ele teria que inventar, sem saber, exatamente o número certo.
    Só UMA releitura por arquivo — insistir até bater seria pescar.

    Também relê o arquivo com TICKET em que o agente não achou NF nenhuma:
    ticket quase sempre traz a NF, e ticket sem NF vai para o TMS conferir motorista e
    placa — que não distinguem viagens do mesmo motorista (caso 711085). A segunda leitura
    dá a chance de achar a NF impressa antes: se for a da tela, aprova pela regra 1; se for
    outra, a ocorrência vai para o humano.

    A releitura entra na lista como mais um resultado (com "releitura": True); a primeira
    leitura fica guardada no dossiê também. Releitura que falha é ignorada: vale a primeira.
    """
    lidos = [x for x in resultados if x.get("ok")]
    if not lidos or regras.todas_encontradas(numero_nf, lidos):
        return
    por_id = {str(a["id"]): a for a in arquivos}
    for r in lidos:
        if r.get("releitura") or str(r["arquivo_id"]) not in por_id:
            continue
        if not (_tem_nf(r) or _tem_ticket_sem_nf(r)):
            continue
        try:
            nova = ler_arquivo(por_id[str(r["arquivo_id"])], ocorrencia, forte=config.RELEITURA_FORTE)
        except ErroRobo as e:
            # Antes valia a 1ª leitura. Caso 711801: a 1ª leitura NÃO viu a NF de
            # um ticket do Cliente Gama, a releitura caiu no limite do Gemini, o robô seguiu como
            # "ticket sem NF", foi ao TMS e aprovou pela viagem errada do mesmo motorista.
            # Agora a falha da releitura entra no resultado → a ocorrência fica como ERRO e é
            # lida de novo no próximo ciclo (até MAX_TENTATIVAS), em vez de decidir pela metade.
            log.warning("   [%s] releitura do arquivo %s falhou: %s — fica para o próximo ciclo",
                        ocorrencia, r["arquivo_id"], e.mensagem)
            resultados.append({"arquivo_id": r["arquivo_id"], "ok": False, "releitura": True,
                               "erro": f"releitura falhou: {e.mensagem}"})
            continue
        nova["releitura"] = True
        resultados.append(nova)
        log.info("   [%s] releitura do arquivo %s com %s (a 1ª leitura não trouxe a NF %s)",
                 ocorrencia, r["arquivo_id"], nova.get("modelo") or "?", numero_nf)
        if regras.todas_encontradas(numero_nf, [x for x in resultados if x.get("ok")]):
            return
