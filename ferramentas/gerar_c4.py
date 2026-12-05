"""
Gera os diagramas C4 (Contexto e Containers) do Pipeline de Canhotos em SVG (e PNG, opcional).

Uso:  python ferramentas/gerar_c4.py docs/arquitetura           # só SVG
      python ferramentas/gerar_c4.py docs/arquitetura --png     # também PNG (Chrome headless)
"""
import math, sys, tempfile
from pathlib import Path
from html import escape

SAIDA = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/arquitetura"); SAIDA.mkdir(parents=True, exist_ok=True)
GERAR_PNG = "--png" in sys.argv

AZUL_P, AZUL_S, AZUL_C, CINZA, BANCO = "#08427b", "#1168bd", "#438dd5", "#8a8a8a", "#2e6aa8"

def caixa(x, y, w, h, titulo, tipo, desc, cor, pessoa=False, banco=False):
    s = []
    if pessoa:
        s.append(f'<circle cx="{x+w/2}" cy="{y-22}" r="26" fill="{cor}"/>')
    if banco:
        s.append(f'<path d="M{x},{y+12} a{w/2},12 0 0,0 {w},0 v{h-24} a{w/2},12 0 0,1 {-w},0 z" fill="{cor}"/>'
                 f'<ellipse cx="{x+w/2}" cy="{y+12}" rx="{w/2}" ry="12" fill="#5b8fc7"/>')
    else:
        s.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{cor}"/>')
    cy = y + (30 if banco else 26)
    s.append(f'<text x="{x+w/2}" y="{cy}" class="t">{escape(titulo)}</text>')
    s.append(f'<text x="{x+w/2}" y="{cy+19}" class="k">[{escape(tipo)}]</text>')
    for i, linha in enumerate(desc):
        s.append(f'<text x="{x+w/2}" y="{cy+42+i*17}" class="d">{escape(linha)}</text>')
    return "\n".join(s)

def seta(x1, y1, x2, y2, rotulo, dx=0, dy=0, tracej=False):
    ang = math.atan2(y2-y1, x2-x1)
    hx, hy = x2 - 12*math.cos(ang), y2 - 12*math.sin(ang)
    p1 = (hx + 6*math.sin(ang), hy - 6*math.cos(ang)); p2 = (hx - 6*math.sin(ang), hy + 6*math.cos(ang))
    mx, my = (x1+x2)/2 + dx, (y1+y2)/2 + dy
    linhas = rotulo.split("\n")
    rot = "".join(f'<text x="{mx}" y="{my + i*15 - (len(linhas)-1)*7}" class="r">{escape(l)}</text>' for i, l in enumerate(linhas))
    largura = max(len(l) for l in linhas) * 6.4 + 10
    fundo = f'<rect x="{mx-largura/2}" y="{my-12-(len(linhas)-1)*7}" width="{largura}" height="{len(linhas)*15+4}" fill="white" opacity="0.92"/>'
    traco = ' stroke-dasharray="7,5"' if tracej else ""
    return (f'<line x1="{x1}" y1="{y1}" x2="{hx}" y2="{hy}" stroke="#555" stroke-width="1.6"{traco}/>'
            f'<polygon points="{x2},{y2} {p1[0]},{p1[1]} {p2[0]},{p2[1]}" fill="#555"/>' + fundo + rot)

def svg(w, h, titulo, sub, corpo, legenda):
    estilo = """<style>
 text{font-family:Segoe UI,Arial,sans-serif;text-anchor:middle}
 .t{fill:#fff;font-size:16px;font-weight:700} .k{fill:#e8eef6;font-size:12px}
 .d{fill:#fff;font-size:12.5px} .r{fill:#333;font-size:12px}
 .h1{font-size:24px;font-weight:700;text-anchor:start;fill:#111} .h2{font-size:14px;text-anchor:start;fill:#555}
 .lg{font-size:12px;text-anchor:start;fill:#333} .fr{font-size:14px;font-weight:700;text-anchor:start;fill:#666}
</style>"""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">{estilo}'
            f'<rect width="{w}" height="{h}" fill="white"/>'
            f'<text x="30" y="42" class="h1">{escape(titulo)}</text><text x="30" y="66" class="h2">{escape(sub)}</text>'
            f'{corpo}{legenda}</svg>')

def legenda(x, y, itens):
    s = [f'<text x="{x}" y="{y}" class="fr">Legenda</text>']
    for i, (cor, nome) in enumerate(itens):
        s.append(f'<rect x="{x}" y="{y+12+i*24}" width="18" height="14" rx="3" fill="{cor}"/>'
                 f'<text x="{x+26}" y="{y+24+i*24}" class="lg">{escape(nome)}</text>')
    return "".join(s)

# ───────────────────────── NÍVEL 1 — CONTEXTO ─────────────────────────
W, H = 1500, 1000
c = []
c.append(caixa(90, 140, 240, 90, "Motorista / Transportador", "Pessoa externa",
               ["Envia a foto do canhoto,", "ticket ou CT-e no portal"], AZUL_P, pessoa=True))
c.append(caixa(630, 140, 240, 90, "Operador", "Pessoa interna",
               ["Inicia e acompanha o robô", "no PC; ajusta regras"], AZUL_P, pessoa=True))
c.append(caixa(1170, 140, 240, 90, "Analista de operações", "Pessoa interna",
               ["Resolve o que o robô devolve", "(aba Pendentes_Robo)"], AZUL_P, pessoa=True))
c.append(caixa(550, 420, 400, 130, "Pipeline de Canhotos", "Sistema de software (RPA + IA)",
               ["Valida canhotos no portal com leitura por IA,",
                "confere no TMS, aprova e paga o saldo do frete;", "registra tudo e avisa quando dá problema"], AZUL_S))
c.append(caixa(60, 400, 290, 110, "Portal de comprovantes", "Sistema externo (fornecedor SaaS)",
               ["Fila de validação de comprovantes;", "exportação de aprovados"], CINZA))
c.append(caixa(60, 640, 290, 110, "TMS", "Sistema externo (TMS)",
               ["Consulta da viagem por NF;", "lançamento e pagamento do saldo"], CINZA))
c.append(caixa(390, 800, 290, 100, "BI — relatório de viagens", "Sistema interno (BI)",
               ["Relatório de viagens (CSV)"], CINZA))
c.append(caixa(1150, 400, 300, 110, "Google Workspace", "Sistema externo (SaaS)",
               ["Planilhas (filas, log, painel),", "Apps Script, Gmail (alertas)"], CINZA))
c.append(caixa(1150, 640, 300, 110, "Google Gemini API", "Sistema externo (IA generativa)",
               ["Lê a imagem/PDF e devolve", "NF, CT-e, motorista e placas"], CINZA))
c.append(caixa(820, 800, 290, 100, "n8n (self-hosted)", "Plataforma de automação",
               ["Hospeda os webhooks", "do leitor e do registro"], CINZA))
c.append(seta(210, 230, 200, 398, "Envia comprovante\n(app/portal)"))
c.append(seta(750, 230, 750, 418, "Inicia (VS Code / .bat)\nlê logs e resumo"))
c.append(seta(1290, 230, 1300, 398, "Lê e trata pendências\n(Google Sheets)"))
c.append(seta(550, 470, 352, 460, "Lê a fila, baixa documentos,\naprova (Selenium/HTTPS)", dy=-28))
c.append(seta(560, 540, 352, 680, "Consulta NF e PAGA\n(Selenium/HTTPS)"))
c.append(seta(650, 552, 560, 798, "Baixa relatório CSV", dx=-20))
c.append(seta(950, 470, 1148, 460, "Lê/grava filas e painel\n(HTTPS: Apps Script + n8n)", dy=-28))
c.append(seta(950, 540, 960, 798, "Envia documento\n(HTTPS + token)", dx=40))
c.append(seta(1040, 800, 1200, 752, "Envia imagem/PDF\n(API key)", dx=-20, dy=10))
leg = legenda(30, 930, [(AZUL_P, "Pessoa"), (AZUL_S, "O sistema avaliado")]) + \
      legenda(260, 930, [(CINZA, "Sistema externo ao avaliado")]).replace(">Legenda<", "> <", 1)
ctx = svg(W, H, "C4 — Nível 1: Diagrama de Contexto · Pipeline de Canhotos",
          "Validação automática de canhotos (Portal de comprovantes) + pagamento de saldo de frete (TMS) — transportadora, nov/2026",
          "".join(c), leg)

# ───────────────────────── NÍVEL 2 — CONTAINERS (layout com rotas retas) ─────────────────────────
def rota(pontos, rotulo="", lx=None, ly=None, tracej=False):
    """Seta em linhas retas passando pelos pontos; rótulo com fundo branco em (lx, ly)."""
    s = []
    traco = ' stroke-dasharray="7,5"' if tracej else ""
    (xa, ya), (xb, yb) = pontos[-2], pontos[-1]
    ang = math.atan2(yb-ya, xb-xa)
    hx, hy = xb - 12*math.cos(ang), yb - 12*math.sin(ang)
    pts = pontos[:-1] + [(hx, hy)]
    s.append('<polyline points="' + " ".join(f"{x},{y}" for x, y in pts) +
             f'" fill="none" stroke="#555" stroke-width="1.6"{traco}/>')
    p1 = (hx + 6*math.sin(ang), hy - 6*math.cos(ang)); p2 = (hx - 6*math.sin(ang), hy + 6*math.cos(ang))
    s.append(f'<polygon points="{xb},{yb} {p1[0]},{p1[1]} {p2[0]},{p2[1]}" fill="#555"/>')
    if rotulo:
        linhas = rotulo.split("\n")
        largura = max(len(l) for l in linhas) * 6.3 + 12
        alt = len(linhas) * 15 + 4
        s.append(f'<rect x="{lx-largura/2}" y="{ly-12}" width="{largura}" height="{alt}" fill="white" opacity="0.95"/>')
        s += [f'<text x="{lx}" y="{ly + i*15}" class="r">{escape(l)}</text>' for i, l in enumerate(linhas)]
    return "".join(s)

W2, H2 = 1900, 1300
k = []
# fronteiras
k.append('<rect x="380" y="225" width="1180" height="855" rx="14" fill="none" stroke="#444" stroke-width="2" stroke-dasharray="10,6"/>'
         '<text x="1180" y="1066" class="fr">Pipeline de Canhotos [Sistema avaliado]</text>')
k.append('<rect x="400" y="245" width="630" height="815" rx="10" fill="#f3f6fa" stroke="#9db4cf"/>'
         '<text x="418" y="1046" class="fr" style="fill:#3b5a80">PC Windows do operador (estação de trabalho)</text>')
k.append('<rect x="1060" y="245" width="390" height="660" rx="10" fill="#f6f6f6" stroke="#c9c9c9"/>'
         '<text x="1078" y="892" class="fr" style="fill:#666">Nuvem (n8n self-hosted + Google)</text>')
# pessoas
k.append(caixa(595, 95, 230, 80, "Operador", "Pessoa", ["Inicia pelo VS Code / .bat"], AZUL_P, pessoa=True))
k.append(caixa(1470, 95, 240, 80, "Analista de operações", "Pessoa", ["Trata a aba Pendentes_Robo"], AZUL_P, pessoa=True))
# containers no PC
k.append(caixa(545, 275, 330, 95, "Orquestrador", "Python · pipeline.py",
               ["Etapas em paralelo, vigia de travamento,", "log central e linha do Painel"], AZUL_C))
k.append(caixa(420, 455, 280, 130, "Validador de canhotos", "Python · Selenium/Chrome",
               ["Lê a fila e baixa os docs;", "regras em código decidem;", "consulta o TMS e APROVA"], AZUL_C))
k.append(caixa(730, 455, 280, 130, "Bot de pagamentos", "Python · Selenium/Chrome",
               ["Baixa relatórios, cruza", "NF + CT-e + embarcador e", "PAGA o saldo no TMS"], AZUL_C))
k.append(caixa(420, 690, 180, 150, "Banco + dossiês", "SQLite + arquivos",
               ["canhotos.db, fotos/PDF", "dos canhotos", "(apaga após 90 dias)"], BANCO, banco=True))
k.append(caixa(620, 690, 180, 150, "Logs e relatórios", "Arquivos locais",
               ["central.log, conferência", ".xlsx (apaga após 90 d);", "downloads: a cada rodada"], BANCO, banco=True))
k.append(caixa(820, 690, 170, 150, "Segredos + sessões", "Cofre do SO + perfis",
               ["senhas e tokens no", "cofre de credenciais;", "cookies no Chrome"], BANCO, banco=True))
# containers na nuvem
k.append(caixa(1080, 275, 350, 115, "Workflow \"Canhoto - Leitor IA\"", "n8n self-hosted",
               ["Webhook leitor → Gemini; webhook registro", "→ Sheets e alerta. Auth: header X-Token"], AZUL_C))
k.append(caixa(1190, 520, 240, 115, "API fila de pagamentos", "Google Apps Script (web app)",
               ["get_pendentes, update_status,", "inserir novas / rejeitadas"], AZUL_C))
k.append(caixa(1080, 700, 350, 160, "Planilhas Google", "Google Sheets",
               ["CANHOTOS PENDENTES: Log_Canhotos,", "Pendentes_Robo, Painel", "Pagamentos: Fila_Pagamentos,", "Fila_Rejeitados"], BANCO, banco=True))
# externos
k.append(caixa(20, 445, 210, 115, "Portal de comprovantes", "Externo (SaaS)", ["Fila de validação e", "relatório de aprovados"], CINZA))
k.append(caixa(420, 1135, 260, 100, "TMS", "Externo (TMS do fornecedor)", ["Consulta da viagem", "e pagamento do saldo"], CINZA))
k.append(caixa(760, 1135, 260, 100, "BI — relatório de viagens", "Interno (BI)", ["Relatório de viagens (CSV)"], CINZA))
k.append(caixa(1640, 275, 240, 115, "Google Gemini API", "Externo (IA generativa)", ["Flash-Lite / Flash:", "lê imagem e PDF"], CINZA))
k.append(caixa(1640, 700, 240, 100, "Gmail", "Externo (Google)", ["Alerta de rodada", "com problema"], CINZA))
# relações
k.append(rota([(710, 175), (710, 273)], "inicia (.bat)", 710, 228))
k.append(rota([(620, 370), (560, 453)], "executa", 572, 418))
k.append(rota([(800, 370), (870, 453)], "executa", 858, 418))
k.append(rota([(420, 505), (232, 505)], "lê fila, baixa docs,\nAPROVA (Selenium)", 312, 525))
k.append(rota([(940, 455), (940, 432), (320, 432), (320, 470), (232, 470)], "exporta aprovados (Selenium)", 470, 437))
k.append(rota([(500, 585), (500, 688)], "grava / lê", 500, 640))
k.append(rota([(610, 585), (610, 1133)], "consulta NF\n(Selenium)", 610, 1000))
k.append(rota([(810, 585), (810, 1105), (660, 1105), (660, 1133)], "PAGA o saldo\n(Selenium)", 810, 1000))
k.append(rota([(1000, 585), (1000, 1133)], "baixa CSV\n(Selenium)", 1000, 940))
k.append(rota([(875, 315), (1078, 315)], "painel — HTTPS + X-Token", 975, 300))
k.append(rota([(690, 585), (690, 650), (1045, 650), (1045, 360), (1078, 360)],
              "foto/PDF p/ leitura e resumo\ndo ciclo — HTTPS + X-Token", 860, 650))
k.append(rota([(1010, 560), (1188, 560)], "fila de pagamentos\nHTTPS + token", 1100, 588))
k.append(rota([(1130, 390), (1130, 698)], "grava abas\n(credencial Google)", 1130, 460))
k.append(rota([(1310, 635), (1310, 698)], "lê / grava", 1310, 668))
k.append(rota([(1430, 330), (1638, 330)], "API key — HTTPS", 1535, 316))
k.append(rota([(1430, 375), (1600, 375), (1600, 750), (1638, 750)], "alerta", 1600, 560))
k.append(rota([(1590, 175), (1590, 210), (1490, 210), (1490, 780), (1432, 780)], "lê / trata pendências", 1490, 470))
k.append(legenda(30, 1150, [(AZUL_P, "Pessoa"), (AZUL_C, "Container do sistema"),
                            (BANCO, "Armazenamento"), (CINZA, "Sistema externo")]))
cont = svg(W2, H2, "C4 — Nível 2: Diagrama de Containers · Pipeline de Canhotos",
           "Processos, armazenamento e conexões (protocolo e autenticação nas setas). Todo HTTPS com certificado conferido · nov/2026", "".join(k), "")

for nome, conteudo in (("C4_1_Contexto", ctx), ("C4_2_Containers", cont)):
    (SAIDA / f"{nome}.svg").write_text(conteudo, encoding="utf-8")

if not GERAR_PNG:
    print("ok (SVG)")
    sys.exit(0)

# PNG via Chrome headless (perfil temporário; Selenium 4.6+ gerencia o driver)
from selenium import webdriver
o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument(f"--user-data-dir={tempfile.mkdtemp()}")
o.add_argument("--hide-scrollbars"); o.add_argument("--force-device-scale-factor=1.5")
d = webdriver.Chrome(options=o)
try:
    for nome, (w, h) in (("C4_1_Contexto", (W, H)), ("C4_2_Containers", (W2, H2))):
        d.set_window_size(w, h + 140)
        d.get((SAIDA / f"{nome}.svg").resolve().as_uri())
        d.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1.5, "mobile": False})
        d.save_screenshot(str(SAIDA / f"{nome}.png"))
        print("ok", nome)
finally:
    d.quit()
