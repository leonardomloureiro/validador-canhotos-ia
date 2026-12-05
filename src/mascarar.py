"""
Mascaramento de dado pessoal no LOG (CPF, placa, nome de motorista).

O log é texto corrido, gira por tamanho e costuma ser copiado para chamados e conversas. Ele não
precisa do dado pessoal inteiro para ser útil: "motorista 'J*** S***' e placa A****23" basta para
depurar, e o dado completo continua onde precisa estar (dossiê local, com retenção).

Uso:
    mascarar.texto("CPF 123.456.789-09")        → "CPF ***.456.789-**"
    logging: handler.addFilter(mascarar.FiltroDadosPessoais())
"""
from __future__ import annotations

import logging
import re

# CPF com ou sem pontuação (11 dígitos isolados também: pode ser CPF ou telefone com DDD).
_CPF = re.compile(r"(?<![\d/])(\d{3})[.\s]?(\d{3})[.\s]?(\d{3})[-\s]?(\d{2})(?![\d/])")
# Placa antiga (ABC1234 / ABC-1234) e Mercosul (ABC1D23), em maiúsculas.
_PLACA = re.compile(r"(?<![A-Za-z0-9])([A-Z]{3})-?([0-9][A-Z0-9][0-9]{2})(?![A-Za-z0-9])")
# Nome do motorista nos formatos que o robô escreve: motorista 'X', "motorista": "X", mot. X
_NOME_ASPAS = re.compile(r"(?i)(motorista\W{0,4}?['\"])([^'\"]{2,80})(['\"])")
_NOME_MOT = re.compile(r"(mot\.\s+)([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ .]{1,80}?)(?=\s*[;)|]|$)")


def cpf(m: re.Match) -> str:
    return f"***.{m.group(2)}.{m.group(3)}-**"


def placa(m: re.Match) -> str:
    p = m.group(1) + m.group(2)
    return p[0] + "****" + p[-2:]


def nome(valor: str) -> str:
    """'JOSE DA SILVA' → 'J*** D*** S***' (só a inicial de cada palavra)."""
    return " ".join(p[0] + "***" for p in valor.split() if p)


def texto(t: str) -> str:
    if not t:
        return t
    t = _NOME_ASPAS.sub(lambda m: m.group(1) + nome(m.group(2)) + m.group(3), t)
    t = _NOME_MOT.sub(lambda m: m.group(1) + nome(m.group(2)), t)
    t = _CPF.sub(cpf, t)
    t = _PLACA.sub(placa, t)
    return t


class FiltroDadosPessoais(logging.Filter):
    """Filtro de logging: reescreve a mensagem já formatada com os dados pessoais mascarados."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            original = record.getMessage()
        except Exception:  # noqa: BLE001 — mensagem malformada: deixa o logging tratar
            return True
        mascarada = texto(original)
        if mascarada != original:
            record.msg, record.args = mascarada, None
        return True


class FormatadorMascarado(logging.Formatter):
    """Formatter que mascara a linha FINAL — inclusive o traceback de uma exceção (exc_info)."""

    def format(self, record: logging.LogRecord) -> str:
        return texto(super().format(record))
