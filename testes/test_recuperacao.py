"""
Recuperação dentro do ciclo: navegador morto → reabre, reloga e repete a ação.
Sem Chrome de verdade: o navegador é falso.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from selenium.common.exceptions import WebDriverException  # noqa: E402

import validador as v  # noqa: E402


class NavFalso:
    def __init__(self, vivo: bool):
        self.vivo = vivo
        self.driver = self

    @property
    def title(self):
        if not self.vivo:
            raise WebDriverException("no such window")
        return "ok"


def ciclo_falso(vivo: bool):
    c = object.__new__(v.Ciclo)
    c.nav_portal = NavFalso(vivo)
    c.recuperacoes = 0
    return c


class TestRecuperacao(unittest.TestCase):
    def test_navegador_morto_recupera_e_repete_a_acao(self):
        c = ciclo_falso(vivo=False)
        chamadas = []

        def acao():
            chamadas.append(1)
            if len(chamadas) == 1:
                raise WebDriverException("target window already closed")
            return "feito"

        with mock.patch.object(v.Ciclo, "_recuperar_portal") as rec:
            self.assertEqual(c._no_portal(acao, "abrir a 1"), "feito")
        rec.assert_called_once()
        self.assertEqual(len(chamadas), 2)

    def test_navegador_vivo_nao_recupera(self):
        c = ciclo_falso(vivo=True)

        def acao():
            raise WebDriverException("elemento não achado")

        with mock.patch.object(v.Ciclo, "_recuperar_portal") as rec:
            with self.assertRaises(WebDriverException):
                c._no_portal(acao, "abrir a 1")
        rec.assert_not_called()

    def test_desistir_aborta_o_ciclo_e_nao_vira_erro_da_ocorrencia(self):
        self.assertFalse(issubclass(v.CicloAbortado, v.ErroRobo))
        c = ciclo_falso(vivo=False)
        c.recuperacoes = 5
        c.reg = mock.Mock()
        with self.assertRaises(v.CicloAbortado):
            c._contar_recuperacao("teste")

    def test_internet_fora_por_mais_que_o_limite_aborta(self):
        c = ciclo_falso(vivo=False)
        with mock.patch.object(v.requests, "get", side_effect=v.requests.ConnectionError("sem rede")), \
                mock.patch.object(v.time, "sleep"), mock.patch.object(v.config, "RECUPERACAO_MAX_S", -1):
            with self.assertRaises(v.CicloAbortado):
                c._esperar_internet("")


class TestOcupadaForaDaFila(unittest.TestCase):
    """Caso 712066: ocupada que saiu da fila não fica sendo retentada à toa."""

    def _ciclo(self, fila, completa=True):
        c = ciclo_falso(vivo=True)
        c.portal = mock.Mock(lista_completa=completa)
        c.portal.listar.return_value = [{"id": str(x)} for x in fila]
        c.reg = mock.Mock()
        return c

    def test_tira_a_que_saiu_da_fila(self):
        c = self._ciclo([712076, 711890])
        self.assertEqual(c._ocupadas_ainda_na_fila([712066, 711890]), [711890])
        c.reg.evento.assert_called_once()

    def test_lista_incompleta_nao_tira_nada(self):
        c = self._ciclo([711890], completa=False)
        self.assertEqual(c._ocupadas_ainda_na_fila([712066, 711890]), [712066, 711890])

    def test_nao_conseguiu_ler_a_fila_segue_tentando(self):
        c = self._ciclo([])
        c.portal.listar.side_effect = v.ErroRobo("site fora", "ler a fila")
        self.assertEqual(c._ocupadas_ainda_na_fila([712066]), [712066])

    def test_sem_ocupada_na_fila_nao_espera(self):
        c = self._ciclo([712076])
        c.modo = "ATIVO"
        c._aprovar_uma = mock.Mock(return_value="ocupada")
        with mock.patch.object(v, "_esperar_avisando") as espera:
            c._aprovar(c.portal, [712066])
        espera.assert_not_called()


if __name__ == "__main__":
    unittest.main()
