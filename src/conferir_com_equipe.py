"""
Planilha de CONFERÊNCIA: o que o robô decidiu × o que a equipe fez, uma linha por ocorrência.

Feita para não depender da análise de ninguém: cada linha traz a decisão do robô, o que o
agente leu e, quando existe, a linha do relatório do portal que prova a aprovação da
equipe. A analista preenche as colunas em amarelo e o resultado fica conferido.

Uso (dentro da pasta do validador):
    python conferir_com_equipe.py "C:\\caminho\\relatorio_comprovantes_....xlsx"
    python conferir_com_equipe.py "C:\\...\\relatorio_comprovantes_....xlsx" --dia AAAA-MM-DD

Gera dados/conferencia_<dia>.xlsx.

O QUE É FATO E O QUE NÃO É:
  · "Aprovada no relatório = SIM" é fato: a NF (número + série) está no relatório de canhotos
    APROVADOS que o próprio Portal de comprovantes exporta. A coluna "CNPJ no relatório" está ali para
    conferir que é a mesma nota (o CNPJ da tela do portal às vezes é o do emitente e o do
    relatório é o do embarcador — por isso o cruzamento é por número + série).
  · "Aprovada no relatório = NÃO" NÃO quer dizer recusada. Pode estar na fila, ter sido aprovada
    depois de o relatório ser baixado, ou ter sido recusada. Só a analista sabe — por isso a
    coluna "Conferência da analista".
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import warnings
from datetime import datetime
from pathlib import Path

# o relatório do portal tem datas inválidas que o openpyxl reclama. Só ESSE aviso é calado (o
# original calava todos os avisos do Python, inclusive os de segurança).
warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")

import openpyxl  # noqa: E402
from openpyxl.styles import Alignment, Font, PatternFill  # noqa: E402

import config  # noqa: E402
import leitor_ia  # noqa: E402
import registro as rg  # noqa: E402
import regras  # noqa: E402


def ler_relatorio(caminho: Path) -> dict[tuple[str, str], dict]:
    wb = openpyxl.load_workbook(caminho, read_only=True)
    linhas = list(wb["documento"].iter_rows(values_only=True))
    ix = {nome: i for i, nome in enumerate(linhas[0])}
    aprovadas = {}
    for r in linhas[1:]:
        chave = (regras.numero_limpo(r[ix["Número"]]), regras.numero_limpo(r[ix["Série"]]))
        aprovadas[chave] = {
            "canhoto": r[ix["Canhoto"]], "quando": str(r[ix["Data Hora Canhoto"]] or ""),
            "cnpj": str(r[ix["CNPJ Embarcador"]] or ""), "embarcador": str(r[ix["Embarcador"]] or ""),
        }
    return aprovadas


def decisao_atual(pasta: Path, numero_nf: str | list[str]) -> tuple[regras.Decisao, list[dict]]:
    """Refaz a decisão com as regras de AGORA, a partir do que ficou salvo no dossiê."""
    resultados = []
    for f in sorted(pasta.glob("ia_*.json")):
        r = json.loads(f.read_text(encoding="utf-8"))
        if r.get("ok"):
            r["leitura"] = leitor_ia._normalizar(r["leitura"])
        resultados.append(r)
    lidos = [r for r in resultados if r.get("ok")]
    if isinstance(numero_nf, list):
        return regras.decidir_varias_nfs(numero_nf, lidos), resultados
    d = regras.decidir_documentos(numero_nf, lidos)
    tms = pasta / "tms.json"
    if d.acao == regras.TMS and tms.exists():
        d = regras.decidir_tms(d, json.loads(tms.read_text(encoding="utf-8")))
    return d, resultados


def main() -> int:
    ap = argparse.ArgumentParser(description="Planilha de conferência robô × equipe")
    ap.add_argument("relatorio", help="xlsx 'relatorio_comprovantes_..._completo' baixado do portal")
    ap.add_argument("--dia", default="", help="AAAA-MM-DD (padrão: todos os dias com dossiê)")
    args = ap.parse_args()

    aprovadas = ler_relatorio(Path(args.relatorio))
    pastas = sorted(Path(p) for p in glob.glob(str(config.PASTA_DOSSIES / (args.dia or "*") / "*")))

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "conferencia"
    cab = ["Ocorrência", "NF na tela", "CNPJ na tela", "Decisão do robô", "Regra", "Motivo",
           "O que o agente leu", "Prompt", "Aprovada no relatório", "Quando aprovou",
           "CNPJ no relatório", "Embarcador no relatório",
           "Conferência da analista (APROVADO / RECUSADO / PENDENTE)", "Observação da analista"]
    ws.append(cab)
    total = 0
    for pasta in pastas:
        tela_f = pasta / "tela.json"
        if not tela_f.exists():
            continue
        tela = json.loads(tela_f.read_text(encoding="utf-8"))
        if not tela.get("linhas"):
            continue
        linha = tela["linhas"][0]
        nf = regras.nf_da_tela(linha.get("nf"))
        nfs = regras.nfs_da_tela(tela)
        d, resultados = decisao_atual(pasta, nfs[0] if len(nfs) == 1 else nfs)
        if not any(r.get("ok") for r in resultados) and d.regra == "NADA_LIDO":
            continue  # só coletada (teste de coleta), nunca lida
        rel = aprovadas.get((nf["numero"], regras.numero_limpo(nf["serie"])))
        versoes = sorted({str(r.get("versao_prompt")) for r in resultados if r.get("versao_prompt")})
        ws.append([
            int(pasta.name), linha.get("nf"), linha.get("cnpj"),
            "APROVARIA" if d.acao == regras.APROVAR else "HUMANO", d.regra, d.motivo,
            rg.resumir_leituras(resultados), ", ".join(versoes),
            "SIM" if rel else "NÃO (não quer dizer recusada)",
            rel["quando"] if rel else "", rel["cnpj"] if rel else "", rel["embarcador"] if rel else "",
            "", "",
        ])
        total += 1

    amarelo = PatternFill("solid", fgColor="FFF2CC")
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(wrap_text=True, vertical="top")
    for linha in ws.iter_rows(min_row=2):
        for c in linha:
            c.alignment = Alignment(wrap_text=True, vertical="top")
        linha[12].fill = amarelo
        linha[13].fill = amarelo
    for col, largura in zip("ABCDEFGHIJKLMN", (11, 11, 20, 12, 22, 50, 60, 8, 14, 18, 17, 25, 22, 30)):
        ws.column_dimensions[col].width = largura
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions

    leia = wb.create_sheet("LEIA")
    for t in (__doc__ or "").strip().splitlines():
        leia.append([t])
    leia.column_dimensions["A"].width = 110

    saida = config.PASTA_DADOS / f"conferencia_{args.dia or 'todos'}.xlsx"
    try:
        wb.save(saida)
    except PermissionError:  # a planilha do dia está aberta no Excel: salva uma cópia com a hora
        saida = saida.with_name(f"{saida.stem}_{datetime.now():%H%M}.xlsx")
        wb.save(saida)
    print(f"{total} ocorrência(s) → {saida}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
