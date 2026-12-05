"""
COFRE — os segredos dos robôs no cofre de credenciais do sistema operacional, e não em texto no .env.

Como funciona
  · O robô lê o `.env` normalmente (só configurações e usuários, nada secreto). Logo DEPOIS do
    `load_dotenv`, `carregar()` preenche `os.environ`, a partir do cofre, toda chave secreta que
    estiver VAZIA. A ordem importa: um `load_dotenv(override=True)` chamado depois apagaria o que
    veio do cofre.
  · No Windows o cofre é o Gerenciador de Credenciais (protegido pelo login do usuário); o pacote
    `keyring` também funciona com o Keychain do macOS e o Secret Service do Linux.
  · Os itens ficam com o nome de serviço `COFRE_SERVICO` (padrão "pipeline-canhotos") e o usuário
    igual ao nome da chave.

Uso (na raiz do projeto):
    python src/cofre.py definir TMS_SENHA      # grava/troca um segredo (pede sem mostrar na tela)
    python src/cofre.py listar                 # o que está no cofre (só o tamanho, nunca o valor)
    python src/cofre.py migrar                 # move do .env para o cofre o que ainda estiver lá
    python src/cofre.py token-planilha         # gera o token da API da planilha e copia (Windows)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

SERVICO = os.getenv("COFRE_SERVICO", "pipeline-canhotos")
RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO_ENV = RAIZ / ".env"

# Chaves que são segredo. Usuários, URLs de sistema e configurações continuam no .env.
SEGREDOS = [
    "TMS_SENHA",          # senha do TMS (robô validador e robô de pagamentos)
    "PORTAL_SENHA",       # senha do portal de comprovantes
    "BI_SENHA",           # senha da ferramenta de BI (relatório de viagens)
    "N8N_HEADER_VALOR",   # token do cabeçalho dos webhooks do n8n
    "SHEET_API_URL",      # URL do Apps Script (o id da implantação dá acesso à API)
    "SHEET_API_TOKEN",    # token exigido pelo Apps Script
]


def carregar() -> list[str]:
    """Preenche os.environ com o cofre para cada chave secreta vazia. Devolve as que vieram do cofre."""
    try:
        import keyring
    except ImportError:
        return []
    vieram = []
    for chave in SEGREDOS:
        if os.environ.get(chave, "").strip():
            continue  # ainda está no .env (antes da migração): vale o .env
        try:
            valor = keyring.get_password(SERVICO, chave)
        except Exception:  # noqa: BLE001 — cofre indisponível: quem precisa da chave avisa que falta
            valor = None
        if valor:
            os.environ[chave] = valor
            vieram.append(chave)
    return vieram


def exigir(*chaves: str) -> None:
    """Para o robô com mensagem clara se faltar algum segredo (nunca mostra valor)."""
    faltam = [c for c in chaves if not os.environ.get(c, "").strip()]
    if faltam:
        raise SystemExit(f"Faltam segredos: {', '.join(faltam)}. Grave com: python src/cofre.py definir <CHAVE>")


def _migrar() -> int:
    import keyring
    from dotenv import dotenv_values
    valores = dotenv_values(ARQUIVO_ENV)
    movidas = []
    for chave in SEGREDOS:
        valor = (valores.get(chave) or "").strip()
        if not valor:
            continue
        keyring.set_password(SERVICO, chave, valor)
        if keyring.get_password(SERVICO, chave) != valor:
            print(f"✖ {chave}: o cofre não devolveu o mesmo valor — o .env NÃO foi alterado.")
            return 1
        movidas.append(chave)
    if not movidas:
        print("Nada a migrar: as chaves secretas já estão vazias no .env.")
        return 0
    novas = []
    for linha in ARQUIVO_ENV.read_text(encoding="utf-8").splitlines():
        nome = linha.split("=", 1)[0].strip()
        if nome in movidas and "=" in linha and not linha.lstrip().startswith("#"):
            novas.append(f"{nome}=   # no cofre de credenciais (src/cofre.py)")
        else:
            novas.append(linha)
    ARQUIVO_ENV.write_text("\n".join(novas) + "\n", encoding="utf-8")
    print(f"✔ {len(movidas)} segredo(s) movido(s) para o cofre e apagado(s) do .env: {', '.join(movidas)}")
    return 0


def _definir(chave: str) -> int:
    import getpass
    import keyring
    if chave not in SEGREDOS:
        print(f"✖ {chave} não é uma chave secreta. Válidas: {', '.join(SEGREDOS)}")
        return 1
    valor = getpass.getpass(f"Novo valor para {chave} (não aparece na tela): ").strip()
    if not valor:
        print("Nada digitado — nada mudou.")
        return 1
    keyring.set_password(SERVICO, chave, valor)
    print(f"✔ {chave} gravada no cofre.")
    return 0


def _listar() -> int:
    import keyring
    for chave in SEGREDOS:
        v = keyring.get_password(SERVICO, chave)
        print(f"  {chave:20} {'no cofre (' + str(len(v)) + ' caracteres)' if v else '— não está no cofre'}")
    return 0


def _token_planilha() -> int:
    """Gera (uma vez) o token da API da planilha e copia para a área de transferência, sem mostrar."""
    import secrets
    import subprocess
    import keyring
    token = keyring.get_password(SERVICO, "SHEET_API_TOKEN")
    if not token:
        token = secrets.token_urlsafe(32)
        keyring.set_password(SERVICO, "SHEET_API_TOKEN", token)
        print("✔ Token novo gerado e guardado no cofre.")
    if os.name != "nt":
        print("Copie o token pelo gerenciador de credenciais do seu sistema (ele não é mostrado aqui).")
        return 0
    subprocess.run("clip", input=token.encode("utf-16-le"), check=True)
    print("✔ Token copiado para a área de transferência (Ctrl+V). Ele não foi mostrado na tela.\n"
          "  No Apps Script: Configurações do projeto → Propriedades do script → Adicionar\n"
          "  Propriedade: API_TOKEN   Valor: (Ctrl+V)")
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "migrar":
        sys.exit(_migrar())
    if cmd == "definir" and len(sys.argv) > 2:
        sys.exit(_definir(sys.argv[2]))
    if cmd == "listar":
        sys.exit(_listar())
    if cmd == "token-planilha":
        sys.exit(_token_planilha())
    print(__doc__)
