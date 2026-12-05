"""
Testes das correções de segurança da vitrine (ver SEGURANCA.md). Sem internet, sem navegador,
sem cofre de verdade: tudo o que sairia da máquina é trocado por objeto falso.
"""
from __future__ import annotations

import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import config  # noqa: E402
import cofre  # noqa: E402
import cruzamento_dados  # noqa: E402
import leitor_ia  # noqa: E402
import mascarar  # noqa: E402
import planilha_api  # noqa: E402
import trava  # noqa: E402
from navegador import ErroRobo  # noqa: E402


class TestMascarar(unittest.TestCase):
    def test_cpf_com_e_sem_pontuacao(self):
        self.assertEqual(mascarar.texto("CPF 123.456.789-09"), "CPF ***.456.789-**")
        self.assertEqual(mascarar.texto("cpf=12345678909;"), "cpf=***.456.789-**;")

    def test_placa_antiga_e_mercosul(self):
        self.assertEqual(mascarar.texto("placa ABC1D23"), "placa A****23")
        self.assertEqual(mascarar.texto("placa ABC-1234 e XYZ9A87"), "placa A****34 e X****87")

    def test_nome_do_motorista(self):
        self.assertEqual(mascarar.texto("Motorista 'JOAO DA SILVA' e placa ABC1D23 batem"),
                         "Motorista 'J*** D*** S***' e placa A****23 batem")
        self.assertEqual(mascarar.texto("TICKET (mot. FULANO DE TAL; placas ABC1D23)"),
                         "TICKET (mot. F*** D*** T***; placas A****23)")

    def test_chave_de_44_digitos_e_nf_nao_sao_mascaradas(self):
        chave = "51261011222333000181550100000381201735192645"
        self.assertEqual(mascarar.texto(f"chave {chave} NF 38120"), f"chave {chave} NF 38120")

    def test_filtro_de_logging(self):
        registro = logging.LogRecord("x", logging.INFO, __file__, 1, "motorista '%s' placa %s",
                                     ("JOAO DA SILVA", "ABC1D23"), None)
        self.assertTrue(mascarar.FiltroDadosPessoais().filter(registro))
        self.assertEqual(registro.getMessage(), "motorista 'J*** D*** S***' placa A****23")


    def test_formatador_mascara_ate_o_traceback(self):
        try:
            raise ValueError("motorista 'JOAO DA SILVA' CPF 123.456.789-09")
        except ValueError:
            registro = logging.LogRecord("x", logging.ERROR, __file__, 1, "falhou", None, sys.exc_info())
        linha = mascarar.FormatadorMascarado("%(message)s").format(registro)
        self.assertNotIn("JOAO", linha)
        self.assertNotIn("123.456.789-09", linha)
        self.assertIn("***.456.789-**", linha)


class TestWebhookN8n(unittest.TestCase):
    def test_sem_cabecalho_nao_chama(self):
        with mock.patch.multiple(config, N8N_HEADER_VALOR=""):
            self.assertIn("cofre", config.problema_webhook("https://n8n.exemplo.invalid/webhook/x"))

    def test_http_e_recusado(self):
        with mock.patch.multiple(config, N8N_HEADER_VALOR="t"):
            self.assertIn("HTTPS", config.problema_webhook("http://n8n.exemplo.invalid/webhook/x"))
            self.assertEqual(config.problema_webhook("https://n8n.exemplo.invalid/webhook/x"), "")

    def test_leitor_nao_envia_arquivo_sem_autenticacao(self):
        with mock.patch.multiple(config, N8N_WEBHOOK_LEITOR="https://n8n.exemplo.invalid/webhook/x",
                                 N8N_HEADER_VALOR=""), \
                mock.patch.object(leitor_ia.requests, "post") as post:
            with self.assertRaises(ErroRobo):
                leitor_ia.ler_arquivo({"id": "x", "caminho": __file__, "mime": "image/jpeg"}, 1)
        post.assert_not_called()

    def test_leitor_manda_o_cabecalho(self):
        r = mock.Mock(status_code=200)
        r.json.return_value = {"ok": True, "leitura": {"documentos": []}}
        with mock.patch.multiple(config, N8N_WEBHOOK_LEITOR="https://n8n.exemplo.invalid/webhook/x",
                                 N8N_HEADER_NOME="X-Token", N8N_HEADER_VALOR="segredo-de-teste"), \
                mock.patch.object(leitor_ia.requests, "post", return_value=r) as post:
            leitor_ia.ler_arquivo({"id": "x", "caminho": __file__, "mime": "image/jpeg"}, 1)
        self.assertEqual(post.call_args.kwargs["headers"], {"X-Token": "segredo-de-teste"})
        self.assertNotIn("verify", post.call_args.kwargs)  # nunca desliga a conferência do certificado


class TestTrava(unittest.TestCase):
    def test_segundo_processo_nao_pega_a_trava(self):
        with tempfile.TemporaryDirectory() as d:
            caminho = Path(d) / "x.lock"
            with trava.Trava(caminho):
                with mock.patch.object(trava, "processo_vivo", return_value=True):
                    with self.assertRaises(trava.OutroProcessoRodando):
                        trava.Trava(caminho).__enter__()
            self.assertFalse(caminho.exists())

    def test_trava_de_processo_morto_e_removida(self):
        with tempfile.TemporaryDirectory() as d:
            caminho = Path(d) / "x.lock"
            caminho.write_text("pid=999999 desde=ontem", encoding="utf-8")
            with mock.patch.object(trava, "processo_vivo", return_value=False):
                with trava.Trava(caminho) as t:
                    self.assertIn("morreu", t.aviso)

    def test_gravar_json_atomico(self):
        with tempfile.TemporaryDirectory() as d:
            caminho = Path(d) / "estado.json"
            trava.gravar_json(caminho, {"a": 1})
            trava.gravar_json(caminho, {"a": 2})
            self.assertEqual(caminho.read_text(encoding="utf-8").replace(" ", "").replace("\n", ""), '{"a":2}')
            self.assertEqual([p.name for p in Path(d).iterdir()], ["estado.json"])  # sem .tmp esquecido


class TestPlanilhaApi(unittest.TestCase):
    def _env(self, **extra):
        base = {"SHEET_API_URL": "https://script.exemplo.invalid/exec", "SHEET_API_TOKEN": "t" * 43}
        return mock.patch.dict(os.environ, {**base, **extra})

    def test_url_sem_https_e_recusada(self):
        with self._env(SHEET_API_URL="http://script.exemplo.invalid/exec"):
            with self.assertRaises(planilha_api.ErroPlanilha):
                planilha_api.chamar({"action": "get_pendentes"})

    def test_sem_token_nao_chama(self):
        with self._env(SHEET_API_TOKEN=""), mock.patch.object(planilha_api.requests, "post") as post:
            with self.assertRaises(planilha_api.ErroPlanilha):
                planilha_api.chamar({"action": "get_pendentes"})
        post.assert_not_called()

    def test_recusa_do_apps_script_vira_erro(self):
        r = mock.Mock(status_code=200, text='{"status":"nao_autorizado"}')
        r.json.return_value = {"status": "nao_autorizado"}
        with self._env(), mock.patch.object(planilha_api.requests, "post", return_value=r) as post:
            with self.assertRaises(planilha_api.ErroPlanilha):
                planilha_api.chamar({"action": "get_pendentes"})
        self.assertIn("timeout", post.call_args.kwargs)
        self.assertEqual(post.call_args.kwargs["json"]["token"], "t" * 43)

    def test_cruzamento_para_se_nao_conseguir_ler_a_fila(self):
        """O original devolvia [] e reenviaria para a fila viagens que já estavam nela."""
        motor = cruzamento_dados.MotorCruzamento("x.xlsx", "y.csv")
        with mock.patch.object(planilha_api, "chamar", side_effect=planilha_api.ErroPlanilha("fora")):
            with self.assertRaises(planilha_api.ErroPlanilha):
                motor.buscar_viagens_ja_pagas()
        with mock.patch.object(planilha_api, "chamar", return_value={"status": "success"}):
            with self.assertRaises(planilha_api.ErroPlanilha):
                motor.buscar_viagens_ja_rejeitadas()


class TestCofre(unittest.TestCase):
    def test_preenche_so_o_que_esta_vazio(self):
        falso = types.SimpleNamespace(get_password=lambda servico, chave: f"do-cofre-{chave}")
        with mock.patch.dict(sys.modules, {"keyring": falso}), \
                mock.patch.dict(os.environ, {"TMS_SENHA": "do-env", "PORTAL_SENHA": ""}):
            vieram = cofre.carregar()
            self.assertEqual(os.environ["TMS_SENHA"], "do-env")
            self.assertEqual(os.environ["PORTAL_SENHA"], "do-cofre-PORTAL_SENHA")
        self.assertNotIn("TMS_SENHA", vieram)
        self.assertIn("PORTAL_SENHA", vieram)


class TestCodigoSemAtalhosInseguros(unittest.TestCase):
    """Varredura do código: o que foi corrigido não pode voltar."""

    # procurados no CÓDIGO (fora de comentário e de texto): docstrings podem explicar a correção
    NO_CODIGO = ("verify=False", "disable_warnings", "webdriver_manager", "ChromeDriverManager", "TLS_VERIFICAR")
    # procurados em tudo: só apareceriam dentro de argumentos do Chrome
    EM_TUDO = ("AutomationControlled", "setUserAgentOverride", "enable-automation")

    @staticmethod
    def _so_codigo(texto: str) -> str:
        import io
        import tokenize
        partes = []
        for tok in tokenize.generate_tokens(io.StringIO(texto).readline):
            if tok.type in (tokenize.NAME, tokenize.OP, tokenize.NUMBER):
                partes.append(tok.string)
        return "".join(partes)

    def test_nenhum_atalho_inseguro_no_src(self):
        for arquivo in (RAIZ / "src").glob("*.py"):
            texto = arquivo.read_text(encoding="utf-8")
            codigo = self._so_codigo(texto)
            for proibido in self.NO_CODIGO:
                self.assertNotIn(proibido, codigo, f"{proibido} em {arquivo.name}")
            for proibido in self.EM_TUDO:
                self.assertNotIn(proibido, texto, f"{proibido} em {arquivo.name}")


if __name__ == "__main__":
    unittest.main()
