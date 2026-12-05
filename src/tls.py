"""
TLS — a conferência do certificado HTTPS fica SEMPRE ligada.

Atrás de um proxy corporativo que reassina o HTTPS (inspeção de tráfego), o Python não reconhece
a autoridade certificadora da empresa e as chamadas falham com "certificate verify failed". A
saída errada — e a que a versão original chegou a usar — é desligar a conferência
(`verify=False`). A saída certa é o `truststore`: ele faz o Python usar a MESMA lista de
certificados do sistema operacional (a que o navegador usa), onde a TI já instalou a autoridade
do proxy.

Não existe chave no .env para desligar a conferência. Se o `truststore` não estiver instalado, o
`requests` continua conferindo pelo pacote `certifi` (a conferência continua ligada; só pode
falhar atrás de proxy, e aí a falha é visível no log).
"""
from __future__ import annotations

import logging

log = logging.getLogger("tls")


def ligar() -> bool:
    """Injeta o repositório de certificados do sistema no módulo ssl. Devolve True se conseguiu."""
    try:
        import truststore
    except ImportError:
        log.warning("truststore não instalado: o HTTPS é conferido pelo certifi (conferência continua ligada).")
        return False
    truststore.inject_into_ssl()
    return True


USANDO_TRUSTSTORE = ligar()
