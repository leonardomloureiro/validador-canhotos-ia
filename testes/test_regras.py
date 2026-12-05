"""
Testes das regras de aprovação, com casos baseados em ocorrências reais do portal.

Na vitrine, nomes, placas, NF, CT-e, CNPJ, chaves de acesso e números de ocorrência foram
trocados por valores fictícios; o que cada teste verifica é exatamente o mesmo da versão original.

Rodar (da raiz do projeto):
    python -m unittest discover -s testes -v

Não precisa de internet, navegador nem n8n: `regras.py` só recebe dados e decide.
Toda regra nova ou alterada ganha um caso aqui ANTES de ir para o robô.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import regras as r  # noqa: E402


def leitura(arquivo: str, *documentos: dict) -> dict:
    """Monta uma leitura no mesmo formato que o n8n devolve."""
    return {"arquivo_id": arquivo, "leitura": {"documentos": list(documentos)}}


def doc(tipo: str, nfs=(), ctes=(), chaves=(), motorista="", placas=()) -> dict:
    return {
        "tipo": tipo,
        "nfs": [{"numero": n, "serie": "", "trecho": f"NF {n}"} for n in nfs],
        "ctes": [{"numero": c, "trecho": f"CT-e {c}"} for c in ctes],
        "chaves": list(chaves),
        "motorista": motorista,
        "placas": list(placas),
        "legibilidade": "BOA",
    }


# Chaves fictícias, montadas com dígito verificador VÁLIDO (o original usava chaves reais dos prints).
CHAVE_A_38120 = "51261011222333000181550100000381201735192645"   # NF 38120, série 010
CHAVE_B_100 = "15261011444777000161550010000001001876543210"    # NF 100, série 001


class TestNormalizacao(unittest.TestCase):
    def test_nf_da_tela(self):
        self.assertEqual(r.nf_da_tela("10-27491"), {"bruto": "10-27491", "serie": "10", "numero": "27491"})
        self.assertEqual(r.nf_da_tela("1-114")["numero"], "114")
        self.assertEqual(r.nf_da_tela("2-301641")["serie"], "2")
        self.assertEqual(r.nf_da_tela("27491")["numero"], "27491")
        self.assertEqual(r.nf_da_tela("")["numero"], "")

    def test_numero_sem_zeros_a_esquerda(self):
        self.assertEqual(r.numero_limpo("000038120"), "38120")
        self.assertEqual(r.numero_limpo("NF-e: 6183"), "6183")
        self.assertEqual(r.numero_limpo(""), "")


class TestChave(unittest.TestCase):
    def test_chaves_de_exemplo_tem_dv_valido(self):
        chave_a = r.decompor_chave(CHAVE_A_38120)
        self.assertTrue(chave_a["dv_valido"])
        self.assertEqual((chave_a["modelo"], chave_a["serie"], chave_a["numero"]), ("55", "10", "38120"))
        self.assertEqual(chave_a["cnpj"], "11222333000181")   # = CNPJ embarcador da tela

    def test_chave_com_espacos_e_aceita(self):
        com_espacos = "5126 1011 2223 3300 0181 5501 0000 0381 2017 3519 2645"
        self.assertTrue(r.decompor_chave(com_espacos)["dv_valido"])

    def test_um_digito_trocado_invalida(self):
        errada = CHAVE_A_38120[:30] + ("9" if CHAVE_A_38120[30] != "9" else "8") + CHAVE_A_38120[31:]
        self.assertFalse(r.decompor_chave(errada)["dv_valido"])

    def test_tamanho_errado_nao_e_chave(self):
        self.assertIsNone(r.decompor_chave("98765"))


class TestMotoristaPlaca(unittest.TestCase):
    def test_placa_antiga_e_mercosul_sao_a_mesma(self):
        self.assertEqual(r.placa_canonica("ABC1234"), "ABC1C34")
        self.assertTrue(r.placas_batem("ABC-1234", ["xyz9a99", "abc1c34"]))

    def test_basta_uma_placa_do_ticket(self):
        self.assertTrue(r.placas_batem("FIC5H44", ["FIC7C14", "FIC5H35", "FIC5H44", "FIC5H43"]))
        self.assertFalse(r.placas_batem("FIC5H99", ["FIC7C14", "FIC5H35"]))

    def test_nome_abreviado_no_ticket(self):
        self.assertTrue(r.motoristas_batem("PEDRO HENRIQUE DOS REIS", "PEDRO HENRIQUE"))
        self.assertTrue(r.motoristas_batem("FABIO ANDRE FONSECA DA COSTA", "Fábio André Fonseca Costa"))

    def test_nomes_diferentes(self):
        self.assertFalse(r.motoristas_batem("PEDRO HENRIQUE", "PEDRO AUGUSTO"))
        # Uma palavra só não identifica ninguém.
        self.assertFalse(r.motoristas_batem("PEDRO HENRIQUE", "PEDRO"))


class TestChecarTela(unittest.TestCase):
    def test_tela_ok(self):
        tela = {"linhas": [{"nf": "10-38120"}], "arquivos": [{"id": "50124491"}]}
        self.assertIsNone(r.checar_tela(tela))

    def test_varias_nf_seguem_para_leitura(self):
        """Agora várias NF não barram mais na tela: decide decidir_varias_nfs."""
        tela = {"linhas": [{"nf": "1-523615"}, {"nf": "1-523614"}], "arquivos": [{"id": "1"}]}
        self.assertIsNone(r.checar_tela(tela))
        self.assertEqual(r.nfs_da_tela(tela), ["523615", "523614"])


class TestVariasNF(unittest.TestCase):
    """Decisão do dono do processo: várias NF na tela → aprova se TODAS estão nos documentos."""

    def test_711498_as_duas_nf_nos_documentos_aprova(self):
        d = r.decidir_varias_nfs(["523615", "523614"], [
            leitura("a", doc("TICKET", nfs=["000523615"])),
            leitura("b", doc("CANHOTO", nfs=["523614"]))])
        self.assertEqual((d.acao, d.regra), (r.APROVAR, "TODAS_NF_NO_DOCUMENTO"))

    def test_falta_uma_nf_vai_para_humano(self):
        d = r.decidir_varias_nfs(["523709", "523708"], [leitura("a", doc("TICKET", nfs=["523709"]))])
        self.assertEqual((d.acao, d.regra), (r.HUMANO, "VARIAS_NF_FALTA_ALGUMA"))
        self.assertIn("523708", d.motivo)

    def test_nf_pela_chave_tambem_conta(self):
        d = r.decidir_varias_nfs(["38120", "999"], [
            leitura("a", doc("NFE", chaves=[CHAVE_A_38120]), doc("CANHOTO", nfs=["999"]))])
        self.assertEqual(d.acao, r.APROVAR)

    def test_nunca_vai_para_a_tms(self):
        d = r.decidir_varias_nfs(["523709", "523708"], [leitura("a", doc(
            "TICKET", motorista="FULANO DE TAL", placas=["ABC1D23"]))])
        self.assertEqual(d.acao, r.HUMANO)

    def test_sem_arquivo_vai_para_humano(self):
        self.assertEqual(r.checar_tela({"linhas": [{"nf": "1-114"}], "arquivos": []}).regra, "SEM_ARQUIVO")


class TestRegra1NfNoDocumento(unittest.TestCase):
    def test_ocorrencia_710198_ticket_com_nf(self):
        """Ticket do Cliente Épsilon traz a NF 38120 — a da tela é 10-38120. Aprova direto."""
        d = r.decidir_documentos("38120", [leitura("50124491", doc("TICKET", nfs=["38120"],
                                 chaves=[CHAVE_A_38120], motorista="Carlos Mendes Rocha",
                                 placas=["FIC7C14"]))])
        self.assertEqual((d.acao, d.regra), (r.APROVAR, "NF_NO_DOCUMENTO"))

    def test_serie_diferente_nao_importa(self):
        """Ticket do Cliente Alfa: 'Nota Fiscal 59521, Série 0' contra '2-59521' na tela."""
        d = r.decidir_documentos(r.nf_da_tela("2-59521")["numero"],
                                 [leitura("50111263", {**doc("TICKET", motorista="PEDRO HENRIQUE",
                                          placas=["FIA6H12"]),
                                          "nfs": [{"numero": "59521", "serie": "0", "trecho": "Nota Fiscal - 59521"}]})])
        self.assertEqual(d.acao, r.APROVAR)

    def test_nf_so_pela_chave(self):
        d = r.decidir_documentos("38120", [leitura("a", doc("NFE", chaves=[CHAVE_A_38120]))])
        self.assertEqual(d.acao, r.APROVAR)
        self.assertEqual(d.evidencia["achado"]["origem"], "chave_nfe")

    def test_basta_um_documento_validar(self):
        d = r.decidir_documentos("27491", [
            leitura("a", doc("ILEGIVEL")),
            leitura("b", doc("CANHOTO", nfs=["6183"]), doc("TICKET", nfs=["27491"])),
        ])
        self.assertEqual(d.acao, r.APROVAR)
        self.assertEqual(d.evidencia["achado"]["arquivo"], "b")


class TestRegra4Humano(unittest.TestCase):
    def test_ocorrencia_710516_nf_divergente(self):
        """
        A tela diz 1-114. O canhoto e a DANFE dizem N. 100, e a chave confirma (DV válido):
        série 001, número 000000100. Vai para o HUMANO — nunca aprova "parecido".
        """
        d = r.decidir_documentos("114", [leitura("x", doc("CANHOTO", nfs=["100"]),
                                                 doc("NFE", nfs=["100"], chaves=[CHAVE_B_100]))])
        self.assertEqual((d.acao, d.regra), (r.HUMANO, "NF_DIVERGENTE"))
        self.assertIn("100", d.motivo)

    def test_chave_com_dv_errado_nao_aprova(self):
        errada = CHAVE_A_38120[:43] + ("0" if CHAVE_A_38120[43] != "0" else "1")
        d = r.decidir_documentos("38120", [leitura("a", doc("NFE", chaves=[errada]))])
        self.assertEqual(d.acao, r.HUMANO)
        self.assertEqual(d.evidencia["chaves_com_erro"], [errada])

    def test_ilegivel(self):
        d = r.decidir_documentos("114", [leitura("a", doc("ILEGIVEL"))])
        self.assertEqual((d.acao, d.regra), (r.HUMANO, "NF_NAO_ENCONTRADA"))

    def test_ticket_sem_placa_nao_vai_para_tms(self):
        d = r.decidir_documentos("114", [leitura("a", doc("TICKET", motorista="FULANO DE TAL"))])
        self.assertEqual((d.acao, d.regra), (r.HUMANO, "TICKET_INCOMPLETO"))

    def test_nada_lido(self):
        self.assertEqual(r.decidir_documentos("114", []).regra, "NADA_LIDO")


class TestNomeCortado(unittest.TestCase):
    def test_711009_ultima_palavra_cortada_no_ticket(self):
        self.assertTrue(r.motoristas_batem("ANDERSON LUIZ VALADARES", "ANDERSON LUIZ VALA"))

    def test_sobrenome_abreviado_no_ticket(self):
        self.assertTrue(r.motoristas_batem("WELLINGTON DOS ANJOS MORAIS", "Wellington dos Anjos Mo"))

    def test_corte_so_vale_depois_de_duas_palavras_inteiras(self):
        self.assertFalse(r.motoristas_batem("PEDRO VALADARES", "PEDRO VAL"))

    def test_corte_so_na_ultima_palavra(self):
        self.assertFalse(r.motoristas_batem("ANDERSON LUIZ VALADARES", "AND LUIZ VALADARES"))

    def test_nome_diferente_continua_nao_batendo(self):
        self.assertFalse(r.motoristas_batem("RICARDO JOSE M. DE FARIAS", "RICARDO JORGE MARTINS DE FREITAS"))


class TestPlacaLida(unittest.TestCase):
    def test_711081_uf_grudada_na_placa(self):
        self.assertTrue(r.placas_batem("FIC1E83", ["FIC1E83/PR", "FIB8F12/PR"]))

    def test_711085_numero_parecido_com_letra_nao_e_tolerado(self):
        """
        Tolerar "1" lido no lugar de "I" chegou a ser feito e foi DESFEITO no mesmo dia: na
        711085 o ticket era de OUTRA viagem (NF 267986, 30/10) do mesmo motorista e caminhão
        da viagem da NF da tela (267724, 22/10). Com a tolerância, o robô aprovaria errado.
        """
        self.assertFalse(r.placas_batem("FIC9I00", ["FIC9100"]))

    def test_o_no_lugar_de_zero(self):
        self.assertTrue(r.placas_batem("FIC0C12", ["FICOC12"]))

    def test_placa_diferente_continua_nao_batendo(self):
        self.assertFalse(r.placas_batem("FIE2B46", ["FIF2946"]))
        self.assertFalse(r.placas_batem("FIC8H09", ["FIC2E60"]))

    def test_711081_nome_cortado_e_placa_com_uf(self):
        previa = r.decidir_documentos("31608", [leitura("a", doc(
            "TICKET", motorista="LUCAS GABRIEL TEIXEIRA DOS SA",
            placas=["FIC1E83/PR", "FIB8F12/PR", "FID1A84/SD"]))])
        final = r.decidir_tms(previa, {"status": "OK", "linhas": [
            {"numConhec": "876637", "motorista": "LUCAS GABRIEL TEIXEIRA DOS SANTOS", "veiculo": "FIC1E83"}]})
        self.assertEqual(final.acao, r.APROVAR)


class TestTicketComOutraNF(unittest.TestCase):
    """
    Antes: ticket com outra NF ia para o humano. Depois o dono do processo voltou atrás —
    ticket com outra NF também é conferido no TMS; motorista + placa na mesma linha aprovam
    (caso 711801, que estava certo).
    """

    def test_ticket_com_outra_nf_vai_para_a_tms(self):
        d = r.decidir_documentos("75907", [leitura("a", doc(
            "TICKET", nfs=["75867"], motorista="ANDERSON LUIZ VALA", placas=["FIC3G71"]))])
        self.assertEqual(d.acao, r.TMS)

    def test_caso_711801_aprova_pela_tms(self):
        previa = r.decidir_documentos("96401", [leitura("50156426", doc(
            "TICKET", nfs=["28336"], motorista="RAFAEL NUNES CARDOSO", placas=["FIC9J24"]))])
        final = r.decidir_tms(previa, {"status": "OK", "linhas": [
            {"numConhec": "874816", "motorista": "RAFAEL NUNES CARDOSO", "veiculo": "FIC9J24",
             "dataEmissao": "06/10/2026"}]})
        self.assertEqual((final.acao, final.regra), (r.APROVAR, "MOTORISTA_PLACA_NO_TMS"))

    def test_ticket_com_outra_nf_sem_motorista_e_placa_vai_para_humano(self):
        d = r.decidir_documentos("75907", [leitura("a", doc("TICKET", nfs=["75867"]))])
        self.assertEqual((d.acao, d.regra), (r.HUMANO, "NF_DIVERGENTE"))

    def test_ticket_sem_nf_continua_indo_para_a_tms(self):
        d = r.decidir_documentos("267724", [leitura("a", doc(
            "TICKET", motorista="SERGIO LIMA", placas=["FIC9I00"]))])
        self.assertEqual(d.acao, r.TMS)

    def test_cte_com_motorista_continua_indo_para_a_tms_mesmo_com_ticket_de_outra_nf(self):
        d = r.decidir_documentos("31559", [leitura("a",
            doc("CTE", ctes=["861420"], motorista="ROGERIO DA CUNHA PRADO", placas=["FIG7J69"]),
            doc("TICKET", nfs=["99999"]))])
        self.assertEqual(d.acao, r.TMS)
        self.assertEqual(d.pares_ticket, [])


class TestPesoNaoENF(unittest.TestCase):
    def test_peso_nf_lido_como_nf_e_descartado(self):
        ticket = doc("TICKET", motorista="TIAGO HENRIQUE DA ROCHA", placas=["FIK1B87"])
        ticket["nfs"] = [{"numero": "39140", "trecho": "Peso NF 39.140"}]
        d = r.decidir_documentos("5317", [leitura("a", ticket)])
        self.assertEqual(d.acao, r.TMS)  # sem "outra NF": o ticket segue para o TMS

    def test_numero_com_virgula_decimal_e_descartado(self):
        ticket = doc("TICKET", motorista="LUCAS GABRIEL TEIXEIRA DOS SA", placas=["FIC1E83/PR"])
        ticket["nfs"] = [{"numero": "49.960,000", "trecho": "Peso Nfes 49.960,000"}]
        self.assertEqual(r.decidir_documentos("31608", [leitura("a", ticket)]).acao, r.TMS)

    def test_nf_com_ponto_de_milhar_continua_valendo(self):
        ticket = doc("TICKET")
        ticket["nfs"] = [{"numero": "38.351", "trecho": "Nota Fiscal: 38.351"}]
        self.assertEqual(r.decidir_documentos("38351", [leitura("a", ticket)]).acao, r.APROVAR)


class TestSerieGrudada(unittest.TestCase):
    """Decisão do dono do processo: número e série grudados contam separados."""

    def test_partes(self):
        self.assertEqual(r.numeros_do_campo("004/226558"), ["226558"])
        self.assertEqual(r.numeros_do_campo("000017543-010"), ["17543", "10"])
        self.assertEqual(r.numeros_do_campo("5317/1"), ["5317"])
        self.assertEqual(r.numeros_do_campo("38.351"), ["38351"])
        self.assertEqual(r.numeros_do_campo("000.014.363"), ["14363"])

    def test_710877_cte_com_nf_004_barra_226558_aprova(self):
        cte = doc("CTE", ctes=["885102"])
        cte["nfs"] = [{"numero": "004/226558", "trecho": "004/226558"}]
        d = r.decidir_documentos("226558", [leitura("50138603", cte)])
        self.assertEqual((d.acao, d.regra), (r.APROVAR, "NF_NO_DOCUMENTO"))

    def test_710855_numero_hifen_serie_aprova(self):
        t = doc("TICKET")
        t["nfs"] = [{"numero": "000017543-010", "trecho": "NF-e: 000017543-010"}]
        self.assertEqual(r.decidir_documentos("17543", [leitura("a", t)]).acao, r.APROVAR)

    def test_serie_sozinha_nao_aprova(self):
        t = doc("TICKET")
        t["nfs"] = [{"numero": "5317/1", "trecho": "NF/Série 5317/1"}]
        self.assertNotEqual(r.decidir_documentos("1", [leitura("a", t)]).acao, r.APROVAR)


class TestRegras2e3Tms(unittest.TestCase):
    LINHAS = [
        {"numConhec": "861420", "motorista": "ROGERIO DA CUNHA PRADO", "veiculo": "FIG7J69"},
        {"numConhec": "861421", "motorista": "FABIO ANDRE FONSECA DA COSTA", "veiculo": "FIH2E32"},
    ]

    def test_cte_vai_para_tms_e_bate_com_motorista_e_placa(self):
        previa = r.decidir_documentos("31559", [leitura("a", doc(
            "CTE", ctes=["861420"], motorista="ROGERIO DA CUNHA PRADO", placas=["FIG7J69"]))])
        self.assertEqual(previa.acao, r.TMS)
        final = r.decidir_tms(previa, {"status": "OK", "linhas": self.LINHAS})
        self.assertEqual((final.acao, final.regra), (r.APROVAR, "CTE_CONFERIDO_NO_TMS"))

    def test_cte_nao_bate(self):
        previa = r.decidir_documentos("31559", [leitura("a", doc(
            "CTE", ctes=["111111"], motorista="ROGERIO DA CUNHA PRADO", placas=["FIG7J69"]))])
        final = r.decidir_tms(previa, {"status": "OK", "linhas": self.LINHAS})
        self.assertEqual((final.acao, final.regra), (r.HUMANO, "TMS_NAO_BATEU"))

    def test_caso_710865_mesmo_numero_de_cte_outra_viagem(self):
        """
        O DACTE 852307 (série 3, out/2026, motorista Daniel Moreira, placa FIC2E60) bateu só no
        NÚMERO com outro CT-e 852307 do TMS (jan/2026, Maurício, FIC8H09). Não pode aprovar.
        """
        previa = r.decidir_documentos("38673", [leitura("50138256", doc(
            "CTE", ctes=["000852307"], motorista="DANIEL MOREIRA", placas=["FIC2E60"]))])
        self.assertEqual(previa.acao, r.TMS)
        tms = {"status": "OK", "linhas": [
            {"numConhec": "840319", "motorista": "PAULO RIBEIRO ALVES", "veiculo": "FIJ8C67",
             "dataEmissao": "28/01/2025"},
            {"numConhec": "852307", "motorista": "MAURICIO TAVARES DA LUZ", "veiculo": "FIC8H09",
             "dataEmissao": "30/01/2026"},
        ]}
        final = r.decidir_tms(previa, tms)
        self.assertEqual((final.acao, final.regra), (r.HUMANO, "TMS_NAO_BATEU"))
        self.assertIn("outro CT-e com o mesmo número", final.motivo)

    def test_cte_sem_motorista_e_placa_nem_vai_a_tms(self):
        d = r.decidir_documentos("31559", [leitura("a", doc("CTE", ctes=["861420"]))])
        self.assertEqual((d.acao, d.regra), (r.HUMANO, "CTE_SEM_MOTORISTA_PLACA"))

    def test_cte_com_motorista_e_placa_vindos_do_ticket_da_mesma_ocorrencia(self):
        previa = r.decidir_documentos("31559", [leitura("a", doc("CTE", ctes=["861420"]),
                                                        doc("TICKET", motorista="ROGERIO DA CUNHA PRADO",
                                                            placas=["FIG7J69"]))])
        final = r.decidir_tms(previa, {"status": "OK", "linhas": self.LINHAS})
        self.assertEqual(final.acao, r.APROVAR)

    def test_ticket_sem_nf_bate_motorista_e_placa(self):
        previa = r.decidir_documentos("27491", [leitura("a", doc(
            "TICKET", motorista="FABIO ANDRE FONSECA DA COSTA", placas=["FIH2E32"]))])
        self.assertEqual(previa.acao, r.TMS)
        final = r.decidir_tms(previa, {"status": "OK", "linhas": self.LINHAS})
        self.assertEqual((final.acao, final.regra), (r.APROVAR, "MOTORISTA_PLACA_NO_TMS"))

    def test_motorista_certo_placa_errada(self):
        previa = r.decidir_documentos("27491", [leitura("a", doc(
            "TICKET", motorista="FABIO ANDRE FONSECA DA COSTA", placas=["AAA0A00"]))])
        final = r.decidir_tms(previa, {"status": "OK", "linhas": self.LINHAS})
        self.assertEqual(final.acao, r.HUMANO)

    def test_motorista_e_placa_em_linhas_diferentes_nao_aprova(self):
        """Motorista de uma linha e placa de outra não é match: tem que ser a MESMA linha."""
        previa = r.decidir_documentos("27491", [leitura("a", doc(
            "TICKET", motorista="ROGERIO DA CUNHA PRADO", placas=["FIH2E32"]))])
        final = r.decidir_tms(previa, {"status": "OK", "linhas": self.LINHAS})
        self.assertEqual(final.acao, r.HUMANO)

    def test_consulta_vazia(self):
        previa = r.decidir_documentos("31559", [leitura("a", doc(
            "CTE", ctes=["861420"], motorista="ROGERIO DA CUNHA PRADO", placas=["FIG7J69"]))])
        final = r.decidir_tms(previa, {"status": "VAZIA", "linhas": []})
        self.assertEqual((final.acao, final.regra), (r.HUMANO, "TMS_SEM_VIAGEM"))

    def test_nf_no_ticket_dispensa_a_tms(self):
        """Ticket com a NF batendo aprova direto, sem ir no TMS (regra do dono do processo)."""
        d = r.decidir_documentos("27491", [leitura("a", doc(
            "TICKET", nfs=["27491"], motorista="FABIO ANDRE FONSECA DA COSTA", placas=["FIH2E32"]))])
        self.assertEqual(d.acao, r.APROVAR)


if __name__ == "__main__":
    unittest.main()
