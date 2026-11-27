"""Conferência paginada de OPs finalizadas da Central da Qualidade."""
from datetime import date
from hmac import compare_digest
from os import getenv

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

router = APIRouter()


class Ordem(BaseModel):
    origem: str = Field(min_length=1, max_length=16)
    op: int = Field(gt=0)


class Cursor(Ordem):
    data_cursor: date


class Conferencia(BaseModel):
    obra: int = Field(gt=0)
    desde: date | None = None
    ate: date
    cursor: Cursor | None = None
    ordens: list[Ordem] | None = Field(default=None, max_length=50)


def _ordens(cur, pedido, emp, rows):
    obra = pedido.obra
    if pedido.ordens is not None:
        if not pedido.ordens:
            return []
        valores = ",".join("(?,?)" for _ in pedido.ordens)
        cur.execute(
            f"""SELECT V.origem AS origem, V.op AS op, C.SITORP AS situacao,
                   CAST(C.DTRFIM AS date) AS concluida_em,
                   CASE WHEN EXISTS (SELECT 1 FROM USU_T900COP P WHERE P.USU_CODEMP=C.CODEMP
                     AND P.USU_CODORI=C.CODORI AND P.USU_NUMORP=C.NUMORP AND P.USU_NUMPRJ=?)
                     OR EXISTS (SELECT 1 FROM USU_T900LCM L WHERE L.USU_CODEMP=C.CODEMP
                     AND L.USU_CODORI=C.CODORI AND L.USU_NUMORP=C.NUMORP AND L.USU_NUMPRJ=?)
                   OR EXISTS (SELECT 1 FROM USU_T900QDO D WHERE D.USU_CODEMP=C.CODEMP
                     AND D.USU_CODORI=C.CODORI AND D.USU_NUMORP=C.NUMORP AND D.USU_NUMPRJ=?)
                   THEN 1 ELSE 0 END AS vinculada
            FROM (VALUES {valores}) V(origem,op)
            LEFT JOIN E900COP C ON C.CODEMP=? AND C.CODORI=V.origem AND C.NUMORP=V.op""",
            [obra, obra, obra, *[v for o in pedido.ordens for v in (o.origem, o.op)], emp],
        )
        return rows(cur)
    c = pedido.cursor
    filtro = ""
    params = [emp, obra, emp, obra, emp, obra, emp, pedido.ate, pedido.desde or date(1900, 1, 1), pedido.ate]
    if c:
        filtro = """AND (O.data_cursor < ? OR (O.data_cursor = ?
                  AND (C.CODORI > ? OR (C.CODORI = ? AND C.NUMORP > ?))))"""
        params.extend([c.data_cursor, c.data_cursor, c.origem, c.origem, c.op])
    cur.execute(
        f"""WITH OPS AS (
            SELECT USU_CODORI AS origem, USU_NUMORP AS op FROM USU_T900COP
              WHERE USU_CODEMP=? AND USU_NUMPRJ=?
            UNION
            SELECT USU_CODORI, USU_NUMORP FROM USU_T900LCM
              WHERE USU_CODEMP=? AND USU_NUMPRJ=?
            UNION
            SELECT USU_CODORI, USU_NUMORP FROM USU_T900QDO
              WHERE USU_CODEMP=? AND USU_NUMPRJ=?
        )
        SELECT TOP (51) C.CODORI AS origem, C.NUMORP AS op, C.SITORP AS situacao,
               CAST(C.DTRFIM AS date) AS concluida_em, O.data_cursor, 1 AS vinculada
        FROM OPS JOIN E900COP C ON C.CODEMP=? AND C.CODORI=OPS.origem AND C.NUMORP=OPS.op
        CROSS APPLY (SELECT COALESCE(CAST(C.DTRFIM AS date), CAST(? AS date)) AS data_cursor) O
        WHERE C.SITORP='F' AND O.data_cursor>=? AND O.data_cursor<=? {filtro}
        ORDER BY O.data_cursor DESC, C.CODORI, C.NUMORP""", params,
    )
    return rows(cur)


def _componentes(cur, emp, ordens, familias, rows):
    ativas = [r for r in ordens if r["vinculada"] and str(r["situacao"] or "").strip() == "F"]
    if not ativas:
        return {}
    valores = ",".join("(?,?)" for _ in ativas)
    codigos = ",".join("?" for _ in familias)
    cur.execute(
        f"""SELECT C.CODORI AS origem, C.NUMORP AS op, C.CODCMP AS codigo,
                   P.DESPRO AS descricao,
                   COALESCE(NULLIF(LTRIM(RTRIM(L.lote)),''),NULLIF(LTRIM(RTRIM(Q.lote)),'')) AS lote
        FROM E900CMO C
        JOIN (VALUES {valores}) V(origem,op) ON C.CODORI=V.origem AND C.NUMORP=V.op
        JOIN E075PRO P ON P.CODEMP=C.CODEMP AND P.CODPRO=C.CODCMP
        OUTER APPLY (SELECT MAX(NULLIF(LTRIM(RTRIM(CONVERT(varchar(100),LCM.USU_CODLOT))),'')) AS lote
          FROM USU_T900LCM LCM WHERE LCM.USU_CODEMP=C.CODEMP AND LCM.USU_CODORI=C.CODORI
          AND LCM.USU_NUMORP=C.NUMORP AND LCM.USU_CODETG=C.CODETG AND LCM.USU_SEQCMP=C.SEQCMP) L
        OUTER APPLY (SELECT MAX(NULLIF(LTRIM(RTRIM(CONVERT(varchar(100),EOQ.USU_CODLOT))),'')) AS lote
          FROM E900EOQ EOQ WHERE EOQ.CODEMP=C.CODEMP AND EOQ.CODORI=C.CODORI
          AND EOQ.NUMORP=C.NUMORP AND EOQ.CODETG=C.CODETG
          AND EOQ.CODPRO=C.CODCMP AND COALESCE(EOQ.CODDER,'')=COALESCE(C.CODDER,'')
          AND NOT EXISTS (SELECT 1 FROM E900CMO C2 WHERE C2.CODEMP=C.CODEMP AND C2.CODORI=C.CODORI
            AND C2.NUMORP=C.NUMORP AND C2.CODETG=C.CODETG AND C2.CODCMP=C.CODCMP
            AND COALESCE(C2.CODDER,'')=COALESCE(C.CODDER,'') AND C2.SEQCMP<>C.SEQCMP)) Q
        WHERE C.CODEMP=? AND P.CODFAM IN ({codigos})
        ORDER BY C.CODORI,C.NUMORP,C.CODETG,C.SEQCMP""",
        [*[v for o in ativas for v in (o["origem"], o["op"])], emp, *familias],
    )
    result = {}
    for r in rows(cur):
        key = (str(r["origem"]).strip(), r["op"])
        result.setdefault(key, []).append({k: str(r[k]).strip() if r[k] is not None else None
                                           for k in ("codigo", "descricao", "lote")})
    return result


@router.post("/api/erp/qualidade/ops-finalizadas")
def conferir_ops(pedido: Conferencia, x_erp_qualidade_token: str = Header(default="")):
    from rastreabilidade_op import _svc, _empresa_padrao, _rows

    token = getenv("ERP_QUALIDADE_TOKEN", "")
    if not token or not compare_digest(token.encode(), x_erp_qualidade_token.encode()):
        raise HTTPException(401, "Acesso à conferência do ERP não autorizado.")
    familias = sorted({c.strip() for c in getenv("ERP_QUALIDADE_FAMILIAS", "").split(",") if c.strip()})
    if not familias or len(familias) > 500:
        raise HTTPException(503, "Configure os códigos das famílias que exigem rastreabilidade.")
    emp = _empresa_padrao()
    conn = _svc("get_connection")()
    try:
        cur = conn.cursor()
        obtidas = _ordens(cur, pedido, emp, _rows)
        ordens = obtidas[:50]
        materiais = _componentes(cur, emp, ordens, familias, _rows)
    finally:
        conn.close()
    resultado = []
    for r in ordens:
        origem = str(r["origem"]).strip()
        itens = materiais.get((origem, r["op"]), [])
        faltam = sum(not i["lote"] for i in itens)
        tipo = ("sem_lote" if faltam == len(itens) else "parcial") if faltam else None
        resultado.append(dict(origem=origem, op=r["op"], tipo=tipo, concluida_em=r["concluida_em"], materiais=itens))
    proximo = None
    if len(obtidas) > 50:
        proximo = {k: resultado[-1][k] for k in ("origem", "op")}
        proximo["data_cursor"] = ordens[-1]["data_cursor"]
    return {"linhas": resultado, "proximo": proximo}
