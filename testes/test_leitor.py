"""
Testes da segunda leitura (leitor_ia._reler_divergentes). O n8n é trocado por uma função
falsa: nenhum teste chama a internet.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import leitor_ia  # noqa: E402
import regras  # noqa: E402
from navegador import ErroRobo  # noqa: E402


def leitura(arquivo_id: str, *numeros: str) -> dict:
    return {"arquivo_id": arquivo_id, "ok": True, "leitura": {"documentos": [
        {"tipo": "NFE", "nfs": [{"numero": n} for n in numeros], "ctes": [], "chaves": [],
         "motorista": "", "placas": []}]}}


def nf_falsa(respostas):
    """Devolve, a cada chamada, a próxima resposta da lista (ou levanta, se for exceção)."""
    fila = list(respostas)

    def _ler(arquivo, ocorrencia, forte=False):
        r = fila.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    return _ler


# Webhook falso (nenhum teste chama a internet: requests.post é trocado). Na vitrine o leitor exige
# HTTPS e o cabeçalho de autenticação, então os testes informam os dois.
N8N_FALSO = {"N8N_WEBHOOK_LEITOR": "https://n8n.exemplo.invalid/webhook/canhoto-leitor",
             "N8N_HEADER_VALOR": "token-de-teste"}

ARQ = [{"id": "50134702", "caminho": "x.jpg", "mime": "image/jpeg"}]


class TestReleitura(unittest.TestCase):
    def test_caso_710762_segunda_leitura_acha_a_nf(self):
        # 1ª leitura: "3047758" (erro do agente). 2ª: "000047758" (certo).
        falsa = nf_falsa([leitura("50134702", "0003047758"), leitura("50134702", "000047758")])
        with mock.patch.object(leitor_ia, "ler_arquivo", side_effect=falsa) as m:
            res = leitor_ia.ler_ocorrencia(710762, "47758", ARQ)
        self.assertEqual(m.call_count, 2)
        self.assertTrue(res[1]["releitura"])
        self.assertEqual(regras.decidir_documentos("47758", [r for r in res if r["ok"]]).acao, regras.APROVAR)
        # 1ª leitura no modelo normal, a releitura pede o modelo forte (Flash)
        self.assertFalse(m.call_args_list[0].kwargs.get("forte", False))
        self.assertTrue(m.call_args_list[1].kwargs.get("forte"))

    def test_releitura_manda_modelo_forte_para_o_n8n(self):
        r = mock.Mock(status_code=200)
        r.json.return_value = {"ok": True, "leitura": {"documentos": []}}
        with mock.patch.object(leitor_ia.requests, "post", return_value=r) as post, \
                mock.patch.multiple(leitor_ia.config, **N8N_FALSO):
            leitor_ia.ler_arquivo({"id": "x", "caminho": __file__, "mime": "image/jpeg"}, 1, forte=True)
            self.assertEqual(post.call_args.kwargs["data"].get("modelo"), "forte")
            leitor_ia.ler_arquivo({"id": "x", "caminho": __file__, "mime": "image/jpeg"}, 1)
            self.assertNotIn("modelo", post.call_args.kwargs["data"])

    def test_le_so_uma_vez_a_mais(self):
        falsa = nf_falsa([leitura("50134702", "100"), leitura("50134702", "100")])
        with mock.patch.object(leitor_ia, "ler_arquivo", side_effect=falsa) as m:
            res = leitor_ia.ler_ocorrencia(710516, "114", ARQ)
        self.assertEqual(m.call_count, 2)  # nada de terceira tentativa
        self.assertEqual(regras.decidir_documentos("114", [r for r in res if r["ok"]]).acao, regras.HUMANO)

    def test_nao_rele_quando_ja_achou(self):
        falsa = nf_falsa([leitura("50134702", "47758")])
        with mock.patch.object(leitor_ia, "ler_arquivo", side_effect=falsa) as m:
            leitor_ia.ler_ocorrencia(710762, "47758", ARQ)
        self.assertEqual(m.call_count, 1)

    def test_nao_rele_documento_sem_nf(self):
        sem_nf = {"arquivo_id": "1", "ok": True, "leitura": {"documentos": [
            {"tipo": "CTE", "nfs": [], "ctes": [{"numero": "885876"}], "chaves": [], "motorista": "", "placas": []}]}}
        with mock.patch.object(leitor_ia, "ler_arquivo", side_effect=nf_falsa([sem_nf])) as m:
            leitor_ia.ler_ocorrencia(1, "47758", [{"id": "1", "caminho": "x", "mime": "image/jpeg"}])
        self.assertEqual(m.call_count, 1)

    def test_rele_ticket_sem_nf(self):
        sem_nf = {"arquivo_id": "50142593", "ok": True, "leitura": {"documentos": [
            {"tipo": "TICKET", "nfs": [], "ctes": [], "chaves": [], "motorista": "SERGIO LIMA", "placas": ["FIC9I00"]}]}}
        com_nf = leitura("50142593", "267986")
        with mock.patch.object(leitor_ia, "ler_arquivo", side_effect=nf_falsa([sem_nf, com_nf])) as m:
            res = leitor_ia.ler_ocorrencia(711085, "267724", [{"id": "50142593", "caminho": "x", "mime": "application/pdf"}])
        self.assertEqual(m.call_count, 2)
        # a releitura achou a NF 267986 (outra); agora o ticket com motorista e placa
        # continua indo para o TMS mesmo assim (regra 3, caso 711801)
        com_tipo_ticket = [dict(x) for x in res if x["ok"]]
        com_tipo_ticket[1]["leitura"]["documentos"][0]["tipo"] = "TICKET"
        self.assertEqual(regras.decidir_documentos("267724", com_tipo_ticket).acao, regras.TMS)

    def test_releitura_que_falha_entra_como_falha(self):
        """
        Agora a releitura que falha NÃO é mais ignorada (caso 711801): ela entra no
        resultado como falha, e o validador deixa a ocorrência como ERRO para ler de novo.
        """
        falsa = nf_falsa([leitura("50134702", "100"), ErroRobo("n8n fora", "leitura IA")])
        with mock.patch.object(leitor_ia, "ler_arquivo", side_effect=falsa):
            res = leitor_ia.ler_ocorrencia(710516, "114", ARQ)
        self.assertEqual(len(res), 2)
        self.assertTrue(res[0]["ok"])
        self.assertFalse(res[1]["ok"])
        self.assertTrue(res[1]["releitura"])  # salva como ia_<id>_releitura.json, sem apagar a 1ª

    def test_caso_711801_ticket_sem_nf_e_releitura_falhou_nao_vai_para_a_tms(self):
        """O ticket do Cliente Gama tinha a NF 28336; a 1ª leitura não viu e a releitura caiu no 429."""
        sem_nf = {"arquivo_id": "50156426", "ok": True, "leitura": {"documentos": [
            {"tipo": "TICKET", "nfs": [], "ctes": [], "chaves": [], "motorista": "RAFAEL NUNES",
             "placas": ["FIC9J24"]}]}}
        falsa = nf_falsa([sem_nf, ErroRobo("The service is receiving too many requests", "leitura IA")])
        with mock.patch.object(leitor_ia, "ler_arquivo", side_effect=falsa):
            res = leitor_ia.ler_ocorrencia(711801, "96401", [{"id": "50156426", "caminho": "x", "mime": "application/pdf"}])
        falhas = [r for r in res if not r.get("ok") and not r.get("pulado")]
        self.assertEqual(len(falhas), 1)  # → o validador marca ERRO e relê no próximo ciclo


class TestGeminiInstavel(unittest.TestCase):
    """Gemini sobrecarregado (503, 429, JSON cortado). Tenta de novo antes de desistir."""

    def _resposta(self, corpo):
        r = mock.Mock(status_code=200)
        r.json.return_value = corpo
        return r

    def test_tenta_de_novo_quando_o_gemini_esta_sobrecarregado(self):
        respostas = [
            self._resposta({"ok": False, "erro": "Service unavailable - try again later"}),
            self._resposta({"ok": False, "erro": "JSON inválido: Expected ',' or ']'"}),
            self._resposta({"ok": True, "ocorrencia": "1", "arquivo_id": "x",
                            "leitura": {"documentos": [{"tipo": "TICKET", "nfs": [{"numero": "51"}]}]}}),
        ]
        arq = Path(__file__)  # qualquer arquivo existente serve: o envio é falso
        with mock.patch.object(leitor_ia.requests, "post", side_effect=respostas) as post,                 mock.patch.object(leitor_ia.time, "sleep"),                 mock.patch.multiple(leitor_ia.config, **N8N_FALSO):
            r = leitor_ia.ler_arquivo({"id": "x", "caminho": str(arq), "mime": "image/jpeg"}, 1)
        self.assertEqual(post.call_count, 3)
        self.assertTrue(r["ok"])

    def test_erro_que_nao_e_passageiro_nao_insiste(self):
        respostas = [self._resposta({"ok": False, "erro": "o JSON não tem a lista \"documentos\""})]
        with mock.patch.object(leitor_ia.requests, "post", side_effect=respostas) as post,                 mock.patch.object(leitor_ia.time, "sleep"),                 mock.patch.multiple(leitor_ia.config, **N8N_FALSO):
            with self.assertRaises(ErroRobo):
                leitor_ia.ler_arquivo({"id": "x", "caminho": str(Path(__file__)), "mime": "image/jpeg"}, 1)
        self.assertEqual(post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
