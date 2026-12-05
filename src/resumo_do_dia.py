"""
Resumo do dia (e do mês): quanto do processo o robô automatizou e quanto tempo isso poupou.

Uso:
    python resumo_do_dia.py                 # hoje
    python resumo_do_dia.py --dia AAAA-MM-DD
    python resumo_do_dia.py --mes           # mês atual, dia a dia, + projeção do mês inteiro
                                            # (como se o robô rodasse desde o dia 1, todos os dias)

O UNIVERSO são as viagens que passaram pela fila do portal e o robô viu (canhotos.db,
pela data em que ele viu a ocorrência pela primeira vez). Cada uma cai num grupo:

  ✅ TUDO PELO ROBÔ ........ o robô aprovou o canhoto E pagou no TMS, ou o pagamento voltou com
                             sem saldo / sem parcela / sem adiantamento / mais de uma parcela
                             (nesses a pessoa não faz nada — dono do processo)
                                                                        poupou MIN_POR_VIAGEM, pessoa 0
  🟡 APROVOU, PAGAMENTO
     PRECISOU DE PESSOA .... o pagamento voltou com consulta vazia, embarcador que não bateu,
                             CT-e divergente ou outro erro              poupou MIN_VALIDACAO, pessoa MIN_PAGAMENTO
  ⏳ APROVOU, SEM TENTATIVA
     DE PAGAMENTO .......... aprovado, o robô não tentou pagar: ainda na fila, OU o cruzamento
                             não achou no relatório de viagens (Fila_Rejeitados — o log não traz
                             a NF das rejeitadas)                       poupou MIN_VALIDACAO, pessoa 0 (*)
  👤 FOI PARA A PESSOA ..... o agente não bateu os documentos (humano,
                             erro repetido, aguardando)                 poupou 0, pessoa MIN_POR_VIAGEM
  👥 EQUIPE RESOLVEU ANTES . sumiu da fila sem o robô aprovar           a validação foi da pessoa;
                             o pagamento conta se o robô pagou          poupou MIN_PAGAMENTO ou 0

  (*) se o pagamento ainda vai ser feito pelo robô ou não, só se sabe depois.

TAXAS DE AUTOMAÇÃO
  por processos = viagens ✅ (ninguém precisou tocar) ÷ viagens vistas
  por tempo     = minutos poupados ÷ (viagens vistas × MIN_POR_VIAGEM)

Os minutos vêm do .env: MIN_POR_VIAGEM e MIN_VALIDACAO; pagar (MIN_PAGAMENTO) = a diferença.

De onde vêm os pagamentos: logs/central.log ("Fila atualizada ... -> <resultado>" e
"Sucesso: Tentativa de pagamento confirmada"). A ligação aprovação × pagamento é pelo NÚMERO
da NF: estimativa boa para contagem, não serve para auditar uma viagem específica.
"""
from __future__ import annotations

import argparse
import calendar
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

PASTA = Path(__file__).resolve().parent
RAIZ = PASTA.parent
try:
    from dotenv import load_dotenv
    load_dotenv(RAIZ / ".env")
except Exception:  # noqa: BLE001 — sem dotenv: valem os padrões
    pass
DADOS = Path(os.getenv("PASTA_DADOS") or RAIZ / "dados")
LOGS = Path(os.getenv("PASTA_LOGS") or DADOS / "logs")
BANCO = DADOS / "canhotos.db"
LOG = LOGS / "central.log"


def _env(nome: str, padrao: float) -> float:
    try:
        return float(os.getenv(nome, padrao))
    except ValueError:
        return padrao


MIN_POR_VIAGEM = _env("MIN_POR_VIAGEM", 5)
MIN_VALIDACAO = _env("MIN_VALIDACAO", 2)
MIN_PAGAMENTO = max(MIN_POR_VIAGEM - MIN_VALIDACAO, 0)
VIAGENS_POR_MES = _env("VIAGENS_POR_MES", 1000)  # valor de EXEMPLO; volume de referência da projeção do mês (ajuste no .env)
SUCESSO = "Pagamento Realizado (Sucesso)"

# Resultados do bot_pagamentos em que NÃO há nada para a pessoa fazer (dono do processo):
# a viagem não tem pagamento a fazer, ou a outra parcela é paga por outro robô.
SEM_ACAO_DA_PESSOA = {"sem saldo", "sem parcela", "sem adiantamento", "mais de uma parcela"}

# nomes curtos dos resultados do bot_pagamentos
_CURTO = [("Mais de uma parcela", "mais de uma parcela"), ("Não foi encontrada parcela", "sem parcela"),
          ("Sem Adiantamento", "sem adiantamento"), ("Sem saldo", "sem saldo"),
          ("Consulta vazia", "consulta vazia"), ("Divergência Embarcador", "embarcador não bateu")]


def _curto(status: str) -> str:
    for chave, nome in _CURTO:
        if chave.lower() in status.lower():
            return nome
    return "outro erro"


def _nf(numero) -> str:
    return str(numero).split("-")[-1].strip().lstrip("0")


def ler_pagamentos() -> dict[str, str]:
    """NF → último resultado do bot_pagamentos (texto da planilha)."""
    resultado: dict[str, str] = {}
    nf_atual = None
    if not LOG.exists():
        return resultado
    with open(LOG, encoding="utf-8", errors="replace") as f:
        for linha in f:
            partes = linha.split(" | ", 3)
            if len(partes) < 4 or not partes[2].strip().startswith("PAGAMENTOS"):
                continue
            texto = partes[3]
            m = re.search(r"INICIANDO NF: (\S+)", texto)
            if m:
                nf_atual = _nf(m.group(1))
                continue
            if "Sucesso: Tentativa de pagamento confirmada" in texto and nf_atual:
                resultado[nf_atual] = SUCESSO
                continue
            m = re.search(r"Fila atualizada: Linha \d+(?: \(NF (\S+)\))? -> (.*)$", texto)
            if m:
                nf = _nf(m.group(1)) if m.group(1) else nf_atual  # logs antigos: a NF é a do INICIANDO
                if nf and resultado.get(nf) != SUCESSO:  # pago uma vez = pago
                    resultado[nf] = m.group(2).strip()
    return resultado


def ler_ocorrencias() -> list[dict]:
    con = sqlite3.connect(f"file:{BANCO}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    linhas = [dict(r) for r in con.execute(
        "select id, nf, status, primeira_vez, aprovado_em from ocorrencias where primeira_vez is not null")]
    con.close()
    return linhas


def numeros(ocorrencias: list[dict], pagamentos: dict[str, str]) -> dict:
    g = Counter()
    motivos = Counter()      # pagamento que precisou de pessoa
    motivos_ok = Counter()   # pagamento que voltou sem nada para a pessoa fazer
    for o in ocorrencias:
        nf = _nf(o["nf"])
        pag = pagamentos.get(nf)
        if o["status"] == "APROVADA":
            if pag == SUCESSO:
                g["tudo"] += 1
                g["tudo_pago"] += 1
            elif pag and pag.startswith("Pagamento Pendente"):
                g["pag_fila"] += 1  # o TMS ainda está processando; o robô tenta de novo
            elif pag and _curto(pag) in SEM_ACAO_DA_PESSOA:
                g["tudo"] += 1
                g["tudo_sem_pagar"] += 1
                motivos_ok[_curto(pag)] += 1
            elif pag:
                g["pag_pessoa"] += 1
                motivos[_curto(pag)] += 1
            else:
                g["pag_fila"] += 1
        elif o["status"] == "FORA_DA_FILA":
            g["equipe_pagou_robo" if pag == SUCESSO else "equipe"] += 1
        else:
            g["pessoa"] += 1
    n = sum(v for k, v in g.items() if k not in ("tudo_pago", "tudo_sem_pagar"))
    poupado = (g["tudo"] * MIN_POR_VIAGEM + (g["pag_pessoa"] + g["pag_fila"]) * MIN_VALIDACAO
               + g["equipe_pagou_robo"] * MIN_PAGAMENTO)
    gasto = (g["pag_pessoa"] * MIN_PAGAMENTO + g["pessoa"] * MIN_POR_VIAGEM
             + g["equipe"] * MIN_POR_VIAGEM + g["equipe_pagou_robo"] * MIN_VALIDACAO)
    total = n * MIN_POR_VIAGEM
    return {"n": n, "g": g, "motivos": motivos, "motivos_ok": motivos_ok, "poupado": poupado, "gasto": gasto, "total": total,
            "taxa_proc": g["tudo"] / n if n else 0, "taxa_tempo": poupado / total if total else 0,
            "taxa_valid": (g["tudo"] + g["pag_pessoa"] + g["pag_fila"]) / n if n else 0}


def _h(minutos: float) -> str:
    h, m = divmod(int(round(minutos)), 60)
    return f"{h}h{m:02d}" if h else f"{m} min"


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def texto_dia(dia: str, ocorrencias, pagamentos, parcial: bool) -> str:
    x = numeros([o for o in ocorrencias if o["primeira_vez"].startswith(dia)], pagamentos)
    g, mot = x["g"], x["motivos"]
    quando = f" (até {datetime.now():%H:%M})" if parcial else ""
    det = ", ".join(f"{v} {k}" for k, v in mot.most_common())
    det_ok = ", ".join(f"{v} {k}" for k, v in x["motivos_ok"].most_common())
    v, p = f"{MIN_VALIDACAO:g}", f"{MIN_PAGAMENTO:g}"
    linhas = [
        f"RESUMO DO DIA {datetime.strptime(dia, '%Y-%m-%d'):%d/%m/%Y}{quando}",
        "=" * 66,
        f"Viagens que passaram pela fila do portal (vistas pelo robô): {x['n']}",
        "",
        f"  ✅ Tudo pelo robô ................................... {g['tudo']:4}   poupou {MIN_POR_VIAGEM:g} min cada",
        f"       ({g['tudo_pago']} pagas" + (f"; {g['tudo_sem_pagar']} sem pagamento a fazer: {det_ok}" if det_ok else "") + ")",
        f"  🟡 Aprovou; o pagamento precisou de pessoa ......... {g['pag_pessoa']:4}   poupou {v} min (validação)",
        *( [f"       ({det})"] if det else [] ),
        f"  ⏳ Aprovou; o robô ainda não tentou pagar .......... {g['pag_fila']:4}   poupou {v} min (até agora)",
        "       (ou ainda na fila, ou o cruzamento não achou no relatório de viagens → Fila_Rejeitados)",
        f"  👤 Foi para a pessoa (agente não bateu) ............ {g['pessoa']:4}   processo todo com a pessoa",
        f"  👥 Equipe resolveu antes do robô .................. {g['equipe'] + g['equipe_pagou_robo']:4}"
        f"   (o robô pagou {g['equipe_pagou_robo']} delas: {p} min cada)",
        "",
        "TAXA DE AUTOMAÇÃO",
        f"  por processos ... {_pct(x['taxa_proc']):>4}  das viagens ninguém precisou tocar"
        f"   ({g['tudo']} de {x['n']})",
        f"  por tempo ....... {_pct(x['taxa_tempo']):>4}  do tempo do processo foi feito pelo robô"
        f"   ({_h(x['poupado'])} de {_h(x['total'])})",
        f"  (validação: o robô validou {_pct(x['taxa_valid'])} das viagens)",
        "",
        f"TEMPO POUPADO NO DIA: {_h(x['poupado'])}   ·   ainda feito por pessoas: {_h(x['gasto'])}",
    ]
    return "\n".join(linhas)


def texto_mes(hoje: date, ocorrencias, pagamentos) -> str:
    prefixo = f"{hoje:%Y-%m}"
    aprovou_algum = {o["aprovado_em"][:10] for o in ocorrencias if o["aprovado_em"]}
    dias = sorted({o["primeira_vez"][:10] for o in ocorrencias
                   if o["primeira_vez"].startswith(prefixo) and o["primeira_vez"][:10] in aprovou_algum})
    linhas = [f"RESUMO DO MÊS {hoje:%m/%Y}", "=" * 66,
              "dia    viagens  tudo robô  taxa proc.  taxa tempo  poupado   pessoas"]
    do_mes = []
    for d in dias:
        dia_oc = [o for o in ocorrencias if o["primeira_vez"].startswith(d)]
        do_mes += dia_oc
        x = numeros(dia_oc, pagamentos)
        linhas.append(f"{d[8:]}/{d[5:7]}  {x['n']:7} {x['g']['tudo']:10} {_pct(x['taxa_proc']):>11} "
                      f"{_pct(x['taxa_tempo']):>11} {_h(x['poupado']):>8} {_h(x['gasto']):>9}")
    t = numeros(do_mes, pagamentos)
    linhas += ["-" * 66,
               f"TOTAL  {t['n']:7} {t['g']['tudo']:10} {_pct(t['taxa_proc']):>11} {_pct(t['taxa_tempo']):>11} "
               f"{_h(t['poupado']):>8} {_h(t['gasto']):>9}"]
    if dias:
        n_dias = calendar.monthrange(hoje.year, hoje.month)[1]
        k = len(dias)
        media = {c: t[c] / k for c in ("poupado", "gasto", "total")}
        media_n, media_tudo = t["n"] / k, t["g"]["tudo"] / k
        potencial = VIAGENS_POR_MES * MIN_POR_VIAGEM * t["taxa_tempo"]
        linhas += [
            "",
            f"MÊS INTEIRO — como se o robô rodasse desde 01/{hoje:%m}, todos os {n_dias} dias",
            f"  (média dos {k} dia(s) que ele já rodou: {media_n:.0f} viagens/dia, {media_tudo:.0f} tudo pelo robô,"
            f" {_h(media['poupado'])} poupadas/dia)",
            f"  Viagens no mês ............... {media_n * n_dias:6.0f}",
            f"  Tudo pelo robô ............... {media_tudo * n_dias:6.0f}   ({_pct(t['taxa_proc'])} por processos)",
            f"  Tempo do processo à mão ...... {_h(media['total'] * n_dias):>8}",
            f"  TEMPO POUPADO ................ {_h(media['poupado'] * n_dias):>8}   ({_pct(t['taxa_tempo'])} por tempo"
            f" ≈ {media['poupado'] * n_dias / 480:.0f} dias de trabalho de 8 h)",
            f"  Ainda feito por pessoas ...... {_h(media['gasto'] * n_dias):>8}",
            "",
            f"  Conferência pelo volume informado (~{VIAGENS_POR_MES:.0f} viagens/mês × {MIN_POR_VIAGEM:g} min × "
            f"{_pct(t['taxa_tempo'])}): {_h(potencial)} poupadas",
        ]
    linhas.append("\n⚠️ A média ainda vem dos dias de implantação (o robô não rodou o dia inteiro): tende a subir.")
    return "\n".join(linhas)


def main() -> int:
    ap = argparse.ArgumentParser(description="Resumo do dia / do mês do pipeline de canhotos")
    ap.add_argument("--dia", help="AAAA-MM-DD (padrão: hoje)")
    ap.add_argument("--mes", action="store_true", help="resumo do mês, dia a dia, com projeção")
    a = ap.parse_args()

    ocorrencias, pagamentos = ler_ocorrencias(), ler_pagamentos()
    hoje = date.today()
    if a.mes:
        texto = texto_mes(hoje, ocorrencias, pagamentos)
        destino = LOGS / f"resumo_mes_{hoje:%Y-%m}.txt"
    else:
        dia = a.dia or hoje.isoformat()
        texto = texto_dia(dia, ocorrencias, pagamentos, parcial=(dia == hoje.isoformat()))
        destino = LOGS / f"resumo_dia_{dia}.txt"
    texto += (f"\n\nMinutos por viagem: processo completo {MIN_POR_VIAGEM:g} = validar {MIN_VALIDACAO:g}"
              f" + pagar {MIN_PAGAMENTO:g} (MIN_POR_VIAGEM / MIN_VALIDACAO no .env)")
    print(texto)
    destino.write_text(texto, encoding="utf-8")
    print(f"\n(salvo em {destino})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
