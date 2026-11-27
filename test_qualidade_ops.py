import os
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

import qualidade_ops as qlt
import rastreabilidade_op as erp


class ConferenciaTest(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        servicos = patch.dict(erp._cfg, {
            "get_connection": lambda: self.connection, "fetch_rows_dict": lambda cur: [],
        })
        ambiente = patch.dict(os.environ, {"ERP_QUALIDADE_TOKEN": "test-token", "ERP_QUALIDADE_FAMILIAS": "ACO"})
        servicos.start()
        ambiente.start()
        self.addCleanup(servicos.stop)
        self.addCleanup(ambiente.stop)

    def post(self, **campos):
        pedido = qlt.Conferencia.model_validate({"obra": 667, "ate": "2026-11-27", **campos})
        return qlt.conferir_ops(pedido, x_erp_qualidade_token="test-token")

    def test_lote_com_todas_parcial_e_sem_material_rastreavel(self):
        ordens = [dict(origem="100", op=n, situacao="F", vinculada=True, concluida_em=date(2026, 11, 27), data_cursor=date(2026, 11, 27))
                  for n in range(1, 5)]
        sem_lote = {"codigo": "CH", "descricao": "Chapa", "lote": None}
        com_lote = {**sem_lote, "lote": "L001"}
        with patch.object(qlt, "_ordens", return_value=ordens), patch.object(qlt, "_componentes", return_value={
            ("100", 1): [sem_lote], ("100", 2): [sem_lote, com_lote], ("100", 3): [com_lote],
        }):
            resp = self.post()
        self.assertEqual([r["tipo"] for r in resp["linhas"]], ["sem_lote", "parcial", None, None])
        self.connection.close.assert_called_once()

    def test_cursor_conferencia_retorna_apenas_ordens_finalizadas_no_sql(self):
        cursor = MagicMock()
        pedido = qlt.Conferencia(obra=667, ate=date(2026, 11, 27),
            cursor=qlt.Cursor(origem="100", op=7, data_cursor=date(2026, 11, 26)))
        qlt._ordens(cursor, pedido, 1, lambda cur: [])
        sql, params = cursor.execute.call_args.args
        self.assertIn("C.SITORP='F'", sql)
        self.assertIn("TOP (51)", sql)
        self.assertEqual(params[-3:], ["100", "100", 7])

    def test_retorna_cursor_apos_cinquenta_ops(self):
        ordens = [dict(origem="100", op=n, situacao="F", vinculada=True, concluida_em=date(2026, 11, 27), data_cursor=date(2026, 11, 27))
                  for n in range(1, 52)]
        with patch.object(qlt, "_ordens", return_value=ordens), patch.object(qlt, "_componentes", return_value={}):
            resp = self.post()
        self.assertEqual(len(resp["linhas"]), 50)
        self.assertEqual(resp["proximo"], {"origem": "100", "op": 50, "data_cursor": date(2026, 11, 27)})

    def test_exige_token_e_configuracao_das_familias(self):
        pedido = qlt.Conferencia(obra=667, ate=date(2026, 11, 27))
        with self.assertRaises(HTTPException) as sem_token:
            qlt.conferir_ops(pedido, x_erp_qualidade_token="")
        self.assertEqual(sem_token.exception.status_code, 401)
        with patch.dict(os.environ, {"ERP_QUALIDADE_FAMILIAS": ""}):
            with self.assertRaises(HTTPException) as sem_configuracao:
                self.post()
        self.assertEqual(sem_configuracao.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
