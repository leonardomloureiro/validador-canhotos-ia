"""
Portal de comprovantes — fila de validação de comprovantes de entrega.

O que se sabe do site. Na vitrine, os ids, classes e funções JavaScript do portal são
FICTÍCIOS e ficam em seletores.py (seção PORTAL); a ESTRUTURA é a do site real:

  · A lista e a tela de validação são a MESMA página. Dois blocos se alternam: a lista
    (PORTAL_LISTA_ID) e a validação (PORTAL_VALIDACAO_CSS). Por isso a URL nunca muda.
  · Cada lupa da lista é um <button onclick="<PORTAL_FUNCAO_ABRIR>(<ocorrência>)">. O número
    da ocorrência está no próprio botão, e chamar essa função direto abre a ocorrência sem
    clicar em nada.
  · A tabela da validação (PORTAL_TABELA_VALIDACAO_CSS) tem: CNPJ embarcador | Embarcador | NF-e.
    O nome completo do embarcador fica no atributo `title` do <span> (a tela corta em "...").
  · O documento vem de /img/<código> (antes era /img/<número>; o código termina com o número
    em base64), tanto foto (<img>) quanto PDF (aberto no visualizador do Chrome). O número do
    arquivo NÃO é o da ocorrência.
  · Aprovar é o botão PORTAL_BOTAO_APROVAR_CSS, com onclick="<PORTAL_FUNCAO_APROVAR>(<ocorrência>,0)".
    Depois do clique o site já pula para a próxima ocorrência sozinho.

⚠️ O robô baixa o documento SEMPRE com a sessão autenticada do navegador e confere o tipo pelo
conteúdo (assinatura de bytes), nunca pela extensão. Não depende de o link do documento ser
acessível sem login — e um ponto de atenção desse tipo, num portal de terceiro, é assunto para
o fornecedor, não para contornar no robô (ver SEGURANCA.md).
"""
from __future__ import annotations

import hashlib
import logging
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from selenium.common.exceptions import NoAlertPresentException, WebDriverException
from selenium.webdriver.common.keys import Keys

import config
import regras
import seletores as S
from navegador import ErroRobo, Navegador


class OcorrenciaOcupada(ErroRobo):
    """
    O portal avisou "Ocorrência em validação por outro usuário" (visto no 1º teste ATIVO,
    ocorrência 711497). Não é erro do robô: alguém está com ela aberta. O robô não clica e
    tenta de novo no próximo ciclo, sem contar como tentativa falha.
    """


# Qualquer aviso de erro visível na tela ("Erro! ...", toasts do site). Lido do texto que está
# NA TELA (innerText só traz o que está visível), porque o aviso some sozinho em segundos.
JS_AVISO_ERRO = r"""
const t = document.body ? document.body.innerText : '';
const L = t.split('\n').map(s => s.trim()).filter(Boolean);
const out = [];
for (let i = 0; i < L.length; i++) {
  if (/^erro!/i.test(L[i])) {
    // "Erro!" costuma vir sozinho numa linha e a frase na de baixo ("713 - Erro ao tentar ...").
    out.push(L[i].length < 8 && L[i + 1] ? L[i] + ' ' + L[i + 1] : L[i]);
  } else if (/em valida[cç][aã]o por outro usu[aá]rio/i.test(L[i]) && !(i > 0 && /^erro!$/i.test(L[i - 1]))) {
    out.push(L[i]);
  }
}
return out.join(' | ');
"""

log = logging.getLogger("portal")

# Único lugar a mexer quando o site mudar: seletores.py (seção PORTAL).
SEL = {
    "login_usuario": [S.PORTAL_LOGIN_USUARIO],
    "login_senha": [S.PORTAL_LOGIN_SENHA],
    "login_entrar": [S.PORTAL_LOGIN_ENTRAR],
    "menu_hamburger": [S.PORTAL_MENU_LATERAL_DIV, S.PORTAL_MENU_LATERAL],
    "menu_comprovantes": S.PORTAL_MENU_COMPROVANTES,
    "menu_fila": S.PORTAL_MENU_FILA,
    "lista": [S.PORTAL_LISTA],
}

# ── JavaScript de leitura ────────────────────────────────────────────────────
# Uma chamada JS lê a tela inteira de uma vez: muito mais rápido que dezenas de
# find_element, e não sofre com elemento "stale" no meio da leitura.

JS_LER_LISTA = S.js(r"""
return Array.from(document.querySelectorAll("button[onclick*='{{PORTAL_FUNCAO_ABRIR}}']")).map(b => {
  const m = (b.getAttribute('onclick') || '').match(/{{PORTAL_FUNCAO_ABRIR}}\((\d+)/);
  const tr = b.closest('tr'), tabela = b.closest('table');
  const cab = tabela ? Array.from(tabela.querySelectorAll('thead th')).map(th => th.innerText.trim().toLowerCase()) : [];
  const cel = tr ? Array.from(tr.querySelectorAll('td')).map(td => td.innerText.trim()) : [];
  const dados = {};
  cab.forEach((c, i) => { if (c) dados[c] = cel[i] || ''; });
  return {id: m ? m[1] : null, dados: dados};
}).filter(x => x.id);
""")

# Tenta mostrar todas as linhas de uma vez pela API do DataTables ("10 registros por
# página" → todos). Se a tabela for paginada no servidor e não aceitar, o robô cai para
# o botão "seguinte".
JS_MOSTRAR_TUDO = r"""
try {
  if (window.jQuery && jQuery.fn.dataTable) {
    const api = jQuery.fn.dataTable.tables({api: true});
    if (api && api.page) { api.page.len(-1).draw(false); return 'ok'; }
  }
  return 'sem datatables';
} catch (e) { return 'erro: ' + e.message; }
"""

JS_PROXIMA_PAGINA = S.js(r"""
const cands = Array.from(document.querySelectorAll("{{PORTAL_PAGINACAO_PROXIMA_CSS}}"))
  .concat(Array.from(document.querySelectorAll('a, button, li'))
    .filter(e => (e.innerText || '').trim().toLowerCase() === '{{PORTAL_TEXTO_PROXIMA}}'));
for (const e of cands) {
  const alvo = e.matches('li') ? (e.querySelector('a,button') || e) : e;
  const desab = [e, alvo, e.parentElement].some(x => x && (
      String(x.className || '').includes('disabled') || x.getAttribute('aria-disabled') === 'true' || x.disabled));
  if (desab) return false;
  if (alvo.offsetParent !== null) { alvo.click(); return true; }
}
return false;
""")

JS_LER_VALIDACAO = S.js(r"""
const card = document.querySelector('{{PORTAL_VALIDACAO_CSS}}');
if (!card) return null;
const visivelCard = getComputedStyle(card).display !== 'none' && card.offsetParent !== null;
const cab = card.querySelector('{{PORTAL_VALIDACAO_TITULO_CSS}}');
const heads = Array.from(document.querySelectorAll('{{PORTAL_TABELA_VALIDACAO_CSS}} thead th')).map(th => th.innerText.trim().toLowerCase());
const linhas = Array.from(document.querySelectorAll('{{PORTAL_TABELA_VALIDACAO_CSS}} tbody tr'))
  .filter(tr => !tr.querySelector('{{PORTAL_TABELA_VAZIA_CSS}}'))
  .map(tr => {
    const o = {};
    Array.from(tr.querySelectorAll('td')).forEach((td, i) => {
      const t = td.querySelector('[title]');
      o[heads[i] || ('col' + i)] = {texto: td.innerText.trim(), title: t ? t.getAttribute('title') : ''};
    });
    return o;
  });
const texto = card.innerText || '';
const m = texto.match(/data\s+entrega\s*[:\s]\s*(\d{2}\/\d{2}\/\d{4}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)/i);
// Só elementos VISÍVEIS fora da lista. Um PDF da ocorrência anterior esquecido num modal
// escondido não pode ser confundido com o documento desta — o agente leria o canhoto
// errado e o robô poderia aprovar a ocorrência errada.
const visivel = e => (e.offsetParent !== null || e.getClientRects().length > 0)
                     && getComputedStyle(e).visibility !== 'hidden';
const arquivos = [], vistos = new Set();
document.querySelectorAll('img, embed, iframe, object, a').forEach(e => {
  if (e.closest('#{{PORTAL_LISTA_ID}}')) return;
  const url = e.getAttribute('src') || e.getAttribute('data') || e.getAttribute('href') || '';
  // O portal trocou /img/<número> por /img/<código>; o fim do código é o número do
  // arquivo em base64 (ex.: ...NTAyMjA0MjY= = 50220426). Aceita os dois formatos.
  // só o /img/ da RAIZ do site (os logos ficam em ../../assets/img/ e não contam)
  // (o código pode ter "/" — é base64 —, então só se exige que o caminho COMECE em /img/)
  const mm = url.match(/^(?:https?:\/\/[^\/]+)?\/img\/([^?#\s"']+)$/);
  if (!mm) return;
  const tok = mm[1];
  let id = null;
  if (/^\d{5,}$/.test(tok)) id = tok;
  else {
    for (let i = 0; i < tok.length - 3 && !id; i++) {
      try { const d = atob(tok.slice(i)); if (/^\d{5,}$/.test(d)) id = d; } catch (err) {}
    }
    if (!id) id = tok.replace(/[^A-Za-z0-9]/g, '').slice(-32);
  }
  if (vistos.has(id) || !visivel(e)) return;
  vistos.add(id);
  arquivos.push({id: id, tag: e.tagName.toLowerCase(), classe: String(e.className || ''), src: url});
});
const aviso = document.querySelector('{{PORTAL_AVISO_SEM_AUTORIZACAO_CSS}}');
return {visivel: visivelCard, titulo: cab ? cab.innerText.trim() : '', linhas: linhas,
        data_entrega: m ? m[1] : '', arquivos: arquivos,
        sem_autorizacao: aviso ? aviso.innerText.trim() : ''};
""")

JS_BOTAO_APROVAR = S.js(r"""
const b = document.querySelector('{{PORTAL_BOTAO_APROVAR_CSS}}');
return b ? {onclick: b.getAttribute('onclick') || '', visivel: b.offsetParent !== null, desabilitado: !!b.disabled} : null;
""")

JS_MODAL_ABERTO = S.js(r"""
return Array.from(document.querySelectorAll('{{PORTAL_MODAL_ABERTO_CSS}}'))
  .filter(m => getComputedStyle(m).display !== 'none').map(m => m.id || m.className);
""")

# Assinaturas de arquivo (os primeiros bytes dizem o tipo, sem confiar em extensão).
ASSINATURAS = [
    (b"%PDF", "application/pdf", "pdf"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"\x89PNG", "image/png", "png"),
    (b"GIF8", "image/gif", "gif"),
]


def _tipo_do_arquivo(conteudo: bytes) -> tuple[str, str] | None:
    for assinatura, mime, ext in ASSINATURAS:
        if conteudo.startswith(assinatura):
            return mime, ext
    if conteudo[:4] == b"RIFF" and conteudo[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


class Portal:
    def __init__(self, nav: Navegador):
        self.nav = nav
        self._http = None
        # (ocorrência, assinatura da tela) da última aberta — ver `abrir`.
        self._ultima: tuple[int, str] | None = None
        # A última `listar` leu a fila inteira? Ver o fim de `listar`.
        self.lista_completa = False
        self.base = config.PORTAL_BASE

    # ── entrar ───────────────────────────────────────────────────────────────

    def entrar(self) -> None:
        """
        O mesmo caminho do bot de pagamentos (portal_relatorio.py), sempre: página de login
        (PORTAL_URL) → usuário e senha → menu hamburguer → Comprovantes →
        Fila de validação.

        Decisão do dono do processo. Ir direto pela URL da fila foi descartado: sem
        sessão, o site não mostra o login, mostra uma página de erro de credencial.
        Se o perfil do Chrome ainda estiver logado, a página de login não mostra os campos;
        aí o robô só confere que o menu está lá e segue.
        """
        d = self.nav.driver
        d.get(config.PORTAL_URL_LOGIN)
        if self.nav.existe(SEL["login_usuario"], timeout=15):
            self._login()
        else:
            log.info("   Portal de comprovantes: já estava logado")
            self.nav.buscar(SEL["menu_hamburger"], timeout=20, nome="menu (confirma que está logado)")
        self.nav.clicar(SEL["menu_hamburger"], "menu lateral")
        time.sleep(1)
        self.nav.clicar(SEL["menu_comprovantes"], "Comprovantes")
        self.nav.clicar(SEL["menu_fila"], "Fila de validação")
        self.nav.buscar(SEL["lista"], timeout=20, nome="lista de ocorrências")
        self._http = None  # cookies novos → sessão HTTP nova
        # O download usa o MESMO endereço em que o navegador está (com ou sem "www"):
        # cookie de um não vale para o outro.
        url = urlparse(d.current_url)
        self.base = f"{url.scheme}://{url.netloc}"
        log.info("✅ Portal de comprovantes: fila de validação aberta (%s)", self.base)

    def _login(self) -> None:
        if not (config.PORTAL_USUARIO and config.PORTAL_SENHA):
            raise ErroRobo("PORTAL_USUARIO (.env) ou PORTAL_SENHA (cofre) vazios", "login Portal de comprovantes")
        log.info("   Portal de comprovantes: fazendo login")
        self.nav.preencher(SEL["login_usuario"], config.PORTAL_USUARIO, "usuário", sensivel=True)
        # A senha não vai para o log: preenchimento direto, sem o `preencher` que loga o valor.
        campo = self.nav.buscar(SEL["login_senha"], visivel=True, nome="senha")
        campo.clear()
        campo.send_keys(config.PORTAL_SENHA)
        self.nav.clicar(SEL["login_entrar"], "Entrar")
        self.nav.buscar(SEL["menu_hamburger"], timeout=30, nome="menu (confirma o login)")
        # Mesmo cuidado do portal_relatorio.py: fecha popup de boas-vindas, se houver.
        try:
            corpo = self.nav.driver.find_element(*S.PORTAL_FUNDO_TELA)
            corpo.send_keys(Keys.ESCAPE)
        except WebDriverException:
            pass

    # ── listar ───────────────────────────────────────────────────────────────

    def recarregar_fila(self) -> None:
        """
        Depois de um erro do site, a página pode ficar PRESA numa ocorrência: tudo o que se pede
        para abrir em seguida continua mostrando a mesma (já visto: depois do
        "Erro! 713 - Erro ao tentar preparar consulta" na 711705, as seguintes "não abriram").
        Recarrega a página da fila; se nem assim aparecer a lista, faz o login de novo.
        """
        try:
            self.nav.driver.refresh()
            if self.nav.existe(SEL["lista"], timeout=20):
                log.info("   Portal de comprovantes: fila recarregada (a página estava presa)")
                return
        except WebDriverException:
            pass
        log.warning("   Portal de comprovantes: a fila não voltou com o recarregar — entrando de novo")
        self.entrar()

    def listar(self) -> list[dict[str, Any]]:
        """Todas as ocorrências da fila: [{id, dados: {ocorrência, data entrega, entregador, nf-e}}]."""
        resultado = self.nav.js(JS_MOSTRAR_TUDO)
        log.info("   mostrar todas as linhas: %s", resultado)
        time.sleep(1.5)

        todas: dict[str, dict[str, Any]] = {}
        for pagina in range(1, 101):
            linhas = self.nav.js(JS_LER_LISTA) or []
            novas = [l for l in linhas if l["id"] not in todas]
            for l in linhas:
                todas.setdefault(l["id"], l)
            log.info("   página %s: %s ocorrência(s), %s nova(s)", pagina, len(linhas), len(novas))
            if not novas:
                break
            primeira = linhas[0]["id"] if linhas else None
            if not self.nav.js(JS_PROXIMA_PAGINA):
                break
            try:
                self.nav.esperar_ate(
                    lambda: (self.nav.js(JS_LER_LISTA) or [{"id": primeira}])[0]["id"] != primeira,
                    timeout=10, descricao="a próxima página carregar")
            except ErroRobo:
                break

        # O rodapé diz "página 1 de 3 (23 registro)". Se o robô leu menos que isso, a
        # lista está incompleta — e o maestro NÃO pode concluir que o que faltou "saiu da
        # fila". Sem o total legível, também não conclui (na dúvida, não marca nada).
        total = self.nav.js(r"const m = (document.body.innerText || '').match(/\((\d+)\s+registro/i);"
                            r" return m ? parseInt(m[1]) : null;")
        self.lista_completa = total is not None and len(todas) >= total
        if total is not None and len(todas) < total:
            log.warning("⚠️  li %s ocorrência(s), mas o site informa %s — lista incompleta", len(todas), total)
        log.info("✅ %s ocorrência(s) na fila (o site informa %s)", len(todas), total)
        return list(todas.values())

    # ── abrir e ler uma ocorrência ──────────────────────────────────────────

    def abrir(self, ocorrencia: int) -> dict[str, Any]:
        """
        Abre a ocorrência chamando a função de abrir da página (PORTAL_FUNCAO_ABRIR) e devolve o que a tela mostra:
        {ocorrencia, titulo, data_entrega, linhas: [{cnpj, embarcador, nf}], arquivos, lido_em}
        """
        self.nav.js(f"{S.PORTAL_FUNCAO_ABRIR}(arguments[0]);", int(ocorrencia))

        def assinatura(t: dict[str, Any]) -> str:
            return repr((t["linhas"], [a["id"] for a in t["arquivos"]]))

        def da_ocorrencia(t: dict[str, Any] | None) -> bool:
            return bool(t) and t["visivel"] and str(ocorrencia) in t["titulo"] and bool(t["linhas"])

        # ⚠️ A troca de uma ocorrência para outra é feita por JavaScript na mesma página.
        # Por um instante a tela pode ter o título NOVO com a tabela ou o documento da
        # ocorrência ANTERIOR. Por isso a leitura só vale quando: (a) o título é desta
        # ocorrência, (b) há documento visível, (c) tabela + documentos são diferentes
        # dos da ocorrência aberta antes, e (d) duas leituras seguidas dão o mesmo resultado.
        def carregou() -> dict[str, Any] | None:
            t = self.nav.js(JS_LER_VALIDACAO)
            if not da_ocorrencia(t) or not t["arquivos"]:
                return None
            if self._ultima and self._ultima[0] != ocorrencia and assinatura(t) == self._ultima[1]:
                return None
            return t

        try:
            tela = self.nav.esperar_ate(carregou, timeout=config.TIMEOUT_TELA,
                                        descricao=f"a ocorrência {ocorrencia} abrir com documento")
        except ErroRobo:
            # Sem documento visível. Lê o que houver: sem arquivo, a decisão é HUMANO
            # (checar_tela), então uma tabela atrasada aqui nunca vira aprovação.
            tela = self.nav.js(JS_LER_VALIDACAO)
            if not da_ocorrencia(tela):
                titulo = (tela or {}).get('titulo', '?')
                self.recarregar_fila()  # a página pode ter ficado presa noutra ocorrência
                raise ErroRobo(f"A ocorrência {ocorrencia} não abriu (título: {titulo!r})", "abrir ocorrência")

        if tela["sem_autorizacao"]:
            raise ErroRobo(f"O site mostrou aviso de autorização: {tela['sem_autorizacao']}", "abrir ocorrência")

        # Estabilidade: duas leituras iguais seguidas (até 6s).
        fim = time.time() + 6
        while time.time() < fim:
            time.sleep(0.5)
            nova = self.nav.js(JS_LER_VALIDACAO)
            if not da_ocorrencia(nova):
                continue
            if assinatura(nova) == assinatura(tela):
                break
            tela = nova

        self._ultima = (int(ocorrencia), assinatura(tela))
        return {
            "ocorrencia": int(ocorrencia),
            "titulo": tela["titulo"],
            "data_entrega": tela["data_entrega"],
            "linhas": [self._linha(l) for l in tela["linhas"]],
            "arquivos": tela["arquivos"],
            "lido_em": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    @staticmethod
    def _linha(bruta: dict[str, Any]) -> dict[str, str]:
        """Converte a linha da tabela de validação pelo NOME da coluna, não pela posição."""
        saida = {"cnpj": "", "embarcador": "", "nf": ""}
        for cab, cel in bruta.items():
            if "cnpj" in cab:
                saida["cnpj"] = cel["texto"]
            elif cab.startswith("embarcador"):
                saida["embarcador"] = cel["title"] or cel["texto"]
            elif cab.startswith("nf"):
                saida["nf"] = cel["texto"]
        return saida

    # ── baixar ───────────────────────────────────────────────────────────────

    def baixar(self, arquivo: dict[str, Any], pasta: Path) -> dict[str, Any]:
        """Baixa o documento com a sessão do navegador e salva no dossiê com a extensão certa."""
        if self._http is None:
            self._http = self.nav.sessao_http()
        # Usa o link EXATO da tela (/img/<código>); o /img/<número> é o formato antigo.
        src = str(arquivo.get("src") or "")
        if "/img/" in src:
            url = src if src.startswith("http") else self.base + "/" + src.lstrip("/")
        else:
            url = f"{self.base}/img/{arquivo['id']}"
        try:
            r = self._http.get(url, timeout=60)
        except Exception as e:  # noqa: BLE001 — qualquer falha de rede vira erro explicável
            raise ErroRobo(f"Falha ao baixar {url}: {type(e).__name__}: {e}", "baixar arquivo") from e
        if r.status_code != 200:
            raise ErroRobo(f"{url} respondeu HTTP {r.status_code}", "baixar arquivo")
        tipo = _tipo_do_arquivo(r.content)
        if tipo is None:
            amostra = r.content[:300].lower()
            if b"<html" in amostra or b"<!doctype" in amostra:
                raise ErroRobo(f"{url} devolveu uma página HTML, não um arquivo (sessão expirada?)", "baixar arquivo")
            raise ErroRobo(f"{url} devolveu um tipo de arquivo desconhecido "
                           f"(Content-Type {r.headers.get('Content-Type')})", "baixar arquivo")
        mime, ext = tipo
        pasta.mkdir(parents=True, exist_ok=True)
        caminho = pasta / f"{arquivo['id']}.{ext}"
        caminho.write_bytes(r.content)
        return {
            **arquivo,
            "caminho": str(caminho),
            "mime": mime,
            "bytes": len(r.content),
            "sha256": hashlib.sha256(r.content).hexdigest(),
        }

    # ── aprovar ──────────────────────────────────────────────────────────────

    def aprovar(self, ocorrencia: int, nf_esperada: str, pasta_dossie: Path) -> dict[str, Any]:
        """
        Abre a ocorrência DE NOVO, confere que é a mesma NF que foi julgada, e clica em
        aprovar. Três travas antes do clique:
          1. o título da tela tem o número da ocorrência;
          2. a NF da tela é a NF que está no dossiê;
          3. o botão aprovar chama PORTAL_FUNCAO_APROVAR(<esta ocorrência>, ...).
        Como o site pula sozinho para a próxima depois de aprovar, NUNCA se clica no que
        "estiver aberto" — sempre se abre pelo número.
        """
        try:
            tela = self.abrir(ocorrencia)
        except ErroRobo as e:
            # O site às vezes NÃO abre a ocorrência pedida e mostra outra no lugar, com o aviso
            # "Ocorrência em validação por outro usuário" (711527 e 711529, 1º ciclo ATIVO).
            # Nenhum clique aconteceu; é reserva, não falha → tenta de novo depois.
            if "não abriu" in e.mensagem:
                aviso = self.nav.js(JS_AVISO_ERRO) or ""
                self.nav.evidencia(pasta_dossie, "nao_abriu_para_aprovar", html=False)
                raise OcorrenciaOcupada(f"O site não abriu a ocorrência para aprovar ({e.mensagem}"
                                        f"{'; aviso: ' + aviso if aviso else ''}). Nenhum clique.", "aprovar") from e
            raise
        nfs = [regras.nf_da_tela(l["nf"])["numero"] for l in tela["linhas"]]
        if regras.numero_limpo(nf_esperada) not in nfs:
            raise ErroRobo(f"A tela mostra NF {nfs}, o dossiê tem {nf_esperada}. Não aprovei.", "aprovar")

        # "Ocorrência em validação por outro usuário" aparece quando o PRÓPRIO robô abriu a
        # ocorrência minutos antes, na coleta (abrir = reservar). No 1º teste ATIVO (711497)
        # o aviso apareceu e a aprovação passou — confirmado no portal. Então
        # esse aviso não impede o clique: só fica registrado. Qualquer OUTRO aviso de erro impede.
        aviso = self.nav.js(JS_AVISO_ERRO) or ""
        aviso_reserva = "outro usu" in aviso.lower()
        if aviso_reserva:
            log.info("   [%s] aviso de reserva do site (%s) — segue, é a reserva da coleta", ocorrencia, aviso)
        elif aviso:
            self.nav.evidencia(pasta_dossie, "aviso_antes_de_aprovar", html=False)
            raise ErroRobo(f"O site mostrou um aviso de erro antes do clique: {aviso}. Não cliquei.", "aprovar")

        botao = self.nav.js(JS_BOTAO_APROVAR)
        if not botao or not botao["visivel"] or botao["desabilitado"]:
            raise ErroRobo(f"Botão aprovar ausente, invisível ou desabilitado: {botao}", "aprovar")
        if f"{S.PORTAL_FUNCAO_APROVAR}({ocorrencia}" not in botao["onclick"].replace(" ", ""):
            raise ErroRobo(f"O botão aprovar aponta para outra ocorrência: {botao['onclick']}", "aprovar")

        antes = self.nav.evidencia(pasta_dossie, "antes_de_aprovar", html=False)
        self.nav.js(f"document.querySelector('{S.PORTAL_BOTAO_APROVAR_CSS}').click();")
        log.info("   [%s] clique em aprovar", ocorrencia)
        time.sleep(0.8)
        # Depois do clique, só um aviso NOVO (que não seja o de reserva) desmente a aprovação.
        aviso_depois = self.nav.js(JS_AVISO_ERRO) or ""
        outros = [a for a in aviso_depois.split(" | ") if a and "outro usu" not in a.lower()]
        if outros:
            self.nav.evidencia(pasta_dossie, "aviso_depois_de_aprovar", html=False)
            self.recarregar_fila()
            raise ErroRobo(f"Cliquei, mas o site avisou: {' | '.join(outros)}. Não conto como aprovada.", "aprovar")

        alerta = ""
        try:
            a = self.nav.driver.switch_to.alert
            alerta = a.text
            log.warning("   [%s] o site abriu um alerta depois do aprovar: %r — confirmando", ocorrencia, alerta)
            a.accept()
        except NoAlertPresentException:
            pass

        def saiu() -> bool:
            t = self.nav.js(JS_LER_VALIDACAO)
            return bool(t) and (not t["visivel"] or str(ocorrencia) not in t["titulo"])

        try:
            self.nav.esperar_ate(saiu, timeout=20, descricao="o site sair da ocorrência aprovada")
        except ErroRobo as e:
            modais = self.nav.js(JS_MODAL_ABERTO) or []
            self.nav.evidencia(pasta_dossie, "aprovar_sem_efeito")
            extra = f" Modal aberto: {modais}." if modais else ""
            self.recarregar_fila()
            raise ErroRobo(f"Cliquei em aprovar e a tela não mudou.{extra}", "aprovar") from e

        depois = self.nav.js(JS_LER_VALIDACAO) or {}
        if depois.get("sem_autorizacao"):
            raise ErroRobo(f"Aviso do site depois de aprovar: {depois['sem_autorizacao']}", "aprovar")
        return {"evidencia_antes": antes, "alerta": alerta, "aviso_reserva": aviso if aviso_reserva else "",
                "titulo_depois": depois.get("titulo", ""),
                "aprovado_em": time.strftime("%Y-%m-%d %H:%M:%S")}
