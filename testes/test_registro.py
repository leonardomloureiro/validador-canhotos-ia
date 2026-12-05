"""
Testes do registro (banco + histórico) e da normalização da resposta do n8n.
Usam um banco temporário: não tocam no canhotos.db de verdade.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import config  # noqa: E402
import leitor_ia  # noqa: E402
import registro as rg  # noqa: E402


class TestRegistro(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = rg.Registro(Path(self.tmp.name) / "teste.db", ciclo="teste")
        self.tela = {"ocorrencia": 710198, "data_entrega": "24/10/2026 02:59",
                     "linhas": [{"cnpj": "11.222.333/0001-81", "embarcador": "CLIENTE KAPPA", "nf": "10-38120"}],
                     "arquivos": [{"id": "50124491"}]}

    def tearDown(self):
        self.reg.fechar()
        self.tmp.cleanup()

    def test_tela_cria_como_nova(self):
        self.reg.registrar_tela(self.tela, Path(self.tmp.name) / "d")
        o = self.reg.obter(710198)
        self.assertEqual((o["status"], o["nf"], o["arquivos"]), ("NOVA", "10-38120", '["50124491"]'))

    def test_marcar_sem_regra_preserva_a_anterior(self):
        self.reg.registrar_tela(self.tela, Path(self.tmp.name) / "d")
        self.reg.marcar(710198, rg.HUMANO, "NF_DIVERGENTE", "motivo x")
        self.reg.marcar(710198, rg.FORA_DA_FILA)
        o = self.reg.obter(710198)
        self.assertEqual((o["status"], o["regra"], o["motivo"]), (rg.FORA_DA_FILA, "NF_DIVERGENTE", "motivo x"))

    def test_erro_repetido_vira_humano(self):
        for _ in range(config.MAX_TENTATIVAS - 1):
            self.reg.erro(710198, "tms", "TMS fora do ar")
            self.assertEqual(self.reg.obter(710198)["status"], rg.ERRO)
        self.reg.erro(710198, "tms", "TMS fora do ar")
        o = self.reg.obter(710198)
        self.assertEqual((o["status"], o["regra"]), (rg.HUMANO, "ERRO_REPETIDO"))

    def test_relatorio_tem_historico(self):
        self.reg.registrar_tela(self.tela, Path(self.tmp.name) / "d")
        self.reg.marcar(710198, rg.SOMBRA, "NF_NO_DOCUMENTO", "[aprovaria] NF encontrada")
        texto = self.reg.relatorio(710198)
        self.assertIn("SOMBRA", texto)
        self.assertIn("[tela]", texto)

    def test_exportar_csv(self):
        self.reg.registrar_tela(self.tela, Path(self.tmp.name) / "d")
        destino = Path(self.tmp.name) / "saida.csv"
        self.assertEqual(self.reg.exportar_csv(destino), 1)
        self.assertIn("10-38120", destino.read_text(encoding="utf-8-sig"))

    def test_linha_da_planilha_tem_as_colunas_na_ordem(self):
        self.reg.registrar_tela(self.tela, Path(self.tmp.name) / "d")
        linha = rg.linha_resumo(self.reg, 710198, "SOMBRA", lido="50124491: CANHOTO (NF 38120)")
        self.assertEqual(tuple(linha), rg.COLUNAS_PLANILHA)
        self.assertEqual(linha["lido_pelo_agente"], "50124491: CANHOTO (NF 38120)")


class TestResumoDaLeitura(unittest.TestCase):
    """A coluna lido_pelo_agente da planilha: o que o agente respondeu, legível."""

    def test_varios_documentos_chave_e_arquivo_pulado(self):
        resultados = [
            {"arquivo_id": "50124491", "ok": True, "leitura": {"documentos": [
                {"tipo": "CANHOTO", "nfs": [{"numero": "38120"}], "ctes": [], "chaves": [],
                 "motorista": "", "placas": [], "legibilidade": "BOA"},
                {"tipo": "NFE", "nfs": [], "ctes": [], "motorista": "", "placas": [], "legibilidade": "PARCIAL",
                 "chaves": ["51261011222333000181550100000381201735192645",    # Cliente Épsilon, DV certo
                            "51261011222333000181550100000381201735192646"]},  # último dígito errado
                {"tipo": "TICKET", "nfs": [], "ctes": [], "chaves": [], "motorista": "JOAO DA SILVA",
                 "placas": ["FIC5H35", "FIC5H44"], "legibilidade": "BOA"},
            ]}},
            {"arquivo_id": "50124492", "ok": False, "pulado": True, "erro": "NF já encontrada"},
        ]
        texto = rg.resumir_leituras(resultados)
        self.assertIn("50124491: CANHOTO (NF 38120)", texto)
        self.assertIn("NFE (chave NF 38120; chave com erro; legibilidade PARCIAL)", texto)
        self.assertIn("TICKET (mot. JOAO DA SILVA; placas FIC5H35, FIC5H44)", texto)
        self.assertIn("50124492: não lido — NF já encontrada", texto)

    def test_erro_e_nada_lido(self):
        texto = rg.resumir_leituras([{"arquivo_id": "1", "ok": False, "erro": "n8n fora"},
                                     {"arquivo_id": "2", "ok": True, "leitura": {"documentos": []}}])
        self.assertEqual(texto, "1: ERRO — n8n fora | 2: nenhum documento")


class TestRedecidirAntesDeAprovar(unittest.TestCase):
    """Antes do clique, a decisão é refeita com as regras de agora."""

    def _dossie(self, nf_tela, ia):
        pasta = Path(tempfile.mkdtemp())
        (pasta / "tela.json").write_text(json.dumps({"linhas": [{"nf": nf_tela}]}), encoding="utf-8")
        (pasta / "ia_1.json").write_text(json.dumps(ia), encoding="utf-8")
        return pasta

    def test_continua_aprovando(self):
        p = self._dossie("1-51", {"arquivo_id": "1", "ok": True, "leitura": {"documentos": [
            {"tipo": "TICKET", "nfs": [{"numero": "51", "trecho": "NOTA FISCAL: 51-0"}]}]}})
        self.assertEqual(rg.redecidir_do_dossie(p).acao, "APROVAR")

    def test_decisao_que_depende_da_tms_sem_tms_no_dossie_nao_aprova(self):
        # Ticket com outra NF e motorista/placa vai para o TMS; sem tms.json no dossiê não há
        # como reconferir → nada de clique.
        p = self._dossie("18-75907", {"arquivo_id": "1", "ok": True, "leitura": {"documentos": [
            {"tipo": "TICKET", "nfs": [{"numero": "75867", "trecho": "75867 018"}],
             "motorista": "ANDERSON LUIZ VALA", "placas": ["FIC3G71"]}]}})
        self.assertIsNone(rg.redecidir_do_dossie(p))

    def test_decisao_que_as_regras_atuais_barram(self):
        # CT-e sem motorista e placa: decidido como "aprovar" por regra antiga, hoje → humano.
        p = self._dossie("4-226558", {"arquivo_id": "1", "ok": True, "leitura": {"documentos": [
            {"tipo": "CTE", "nfs": [], "ctes": [{"numero": "885102"}], "motorista": "", "placas": []}]}})
        self.assertEqual(rg.redecidir_do_dossie(p).acao, "HUMANO")

    def test_sem_leitura_no_dossie_nao_aprova(self):
        p = Path(tempfile.mkdtemp())
        (p / "tela.json").write_text(json.dumps({"linhas": [{"nf": "1-51"}]}), encoding="utf-8")
        self.assertIsNone(rg.redecidir_do_dossie(p))


class TestNormalizarRespostaN8n(unittest.TestCase):
    def test_formato_torto_vira_formato_certo(self):
        bruto = {"documentos": [
            {"tipo": "ticket", "placas": "FIC5H35; FIC5H44", "nfs": [{"numero": "38120"}, "lixo"]},
            {"tipo": "OUTRA COISA"},
            "não é documento",
        ]}
        n = leitor_ia._normalizar(bruto)
        self.assertEqual(len(n["documentos"]), 2)
        self.assertEqual(n["documentos"][0]["tipo"], "TICKET")
        self.assertEqual(n["documentos"][0]["placas"], ["FIC5H35", "FIC5H44"])
        self.assertEqual(n["documentos"][0]["nfs"], [{"numero": "38120"}])
        self.assertEqual(n["documentos"][1]["tipo"], "ILEGIVEL")

    def test_resposta_vazia(self):
        self.assertEqual(leitor_ia._normalizar(None), {"documentos": []})


if __name__ == "__main__":
    unittest.main()
