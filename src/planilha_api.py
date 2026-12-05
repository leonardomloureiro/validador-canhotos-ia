"""
Cliente da API da fila de pagamentos (Google Apps Script publicado como app da Web).

Um ponto só para todas as chamadas: sempre com token, sempre HTTPS com certificado conferido
(ver tls.py), sempre com timeout, e a resposta é CONFERIDA. Na versão original cada chamada
montava o próprio `requests.post`; duas não tinham timeout nem olhavam a resposta, e as consultas
de "chaves já na fila" devolviam lista vazia em caso de erro — o que faria o cruzamento reenviar
para a fila viagens que já estavam lá. Aqui erro é erro: quem chama decide, e o cruzamento para.

A URL (com o id da implantação) e o token vêm do cofre: SHEET_API_URL e SHEET_API_TOKEN.
"""
from __future__ import annotations

import os
from typing import Any

import requests

RECUSAS = ("nao_autorizado", "script_error", "acao_desconhecida", "requisicao_invalida")


class ErroPlanilha(Exception):
    pass


def chamar(payload: dict[str, Any], timeout: float = 30) -> Any:
    url = os.getenv("SHEET_API_URL", "")
    token = os.getenv("SHEET_API_TOKEN", "")
    if not url.startswith("https://"):
        raise ErroPlanilha("SHEET_API_URL ausente no cofre ou não é HTTPS")
    if not token:
        raise ErroPlanilha("SHEET_API_TOKEN ausente no cofre")
    resposta = requests.post(url, json={**payload, "token": token}, timeout=timeout)
    if resposta.status_code != 200 or "<!DOCTYPE html>" in resposta.text or "ppConfig" in resposta.text:
        # página HTML = login do Google / implantação errada; nunca é a resposta da API
        raise ErroPlanilha(f"a planilha respondeu HTTP {resposta.status_code} / página HTML")
    try:
        dados = resposta.json()
    except ValueError as e:
        raise ErroPlanilha("a planilha não respondeu JSON") from e
    if isinstance(dados, dict) and dados.get("status") in RECUSAS:
        raise ErroPlanilha(f"a planilha recusou '{payload.get('action')}': {dados.get('status')}")
    return dados


def chamar_lista(payload: dict[str, Any], timeout: float = 30) -> list[Any]:
    """Para as ações que devolvem lista: qualquer outra coisa é erro (nunca 'lista vazia')."""
    dados = chamar(payload, timeout)
    if not isinstance(dados, list):
        raise ErroPlanilha(f"'{payload.get('action')}' devolveu {type(dados).__name__}, não lista")
    return dados
