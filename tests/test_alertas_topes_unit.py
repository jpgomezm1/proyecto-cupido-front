"""Topes de alertas (semana 1): pocas y buenas, y el correo con lo mejor. Sin BD."""
from src.services import alertas_service as a
from src.services import correo_service


class Cur:
    def __init__(self):
        self.insertados = []

    def execute(self, sql, params=None):
        self.insertados.append(params)

    def fetchone(self):
        return {"id": len(self.insertados)}


def test_compradores_mejor_primero_y_tope_por_agente():
    cur = Cur()
    cands = [(70 + i, 1, 100 + i, 500 + i, []) for i in range(10)]   # 10 inmuebles distintos del agente 1
    assert a._insertar_compradores(cur, cands, {}, {}) == a.MAX_COMPRADORES_POR_DIA
    # Los mejores primero, hasta el tope del día.
    assert [p[1] for p in cur.insertados] == [109, 108, 107, 106, 105][:a.MAX_COMPRADORES_POR_DIA]


def test_tope_por_inmueble_cuenta_lo_ya_creado():
    cur = Cur()
    cands = [(90, 1, 7, 500 + i, []) for i in range(5)] + [(80, 2, 8, 600, [])]
    creadas = a._insertar_compradores(cur, cands, {7: a.MAX_COMPRADORES_POR_INMUEBLE - 1}, {})
    assert creadas == 2 and [p[1] for p in cur.insertados] == [7, 8]


def test_tope_por_agente_cuenta_el_dia():
    cur = Cur()
    assert a._insertar_compradores(cur, [(90, 1, 7, 1, [])], {}, {1: a.MAX_COMPRADORES_POR_DIA}) == 0


def _al(tipo, score=None, i=0):
    return {"id": i, "tipo": tipo, "score": score}


def test_para_correo_prioriza_y_recorta():
    alertas = [_al("comprador", 80 + i, i) for i in range(10)] + [_al("interes_cliente", None, 50),
                                                                 _al("nuevo_inmueble", 75, 60)]
    sel = a.para_correo(alertas, tope=4)
    assert [x["tipo"] for x in sel] == ["interes_cliente", "nuevo_inmueble", "comprador", "comprador"]
    assert sel[2]["score"] == 89


def test_correo_compradores_no_dice_cambios_de_precio(monkeypatch):
    enviado = {}
    monkeypatch.setattr(correo_service, "enviar", lambda email, asunto, html_, texto, etiqueta, **kw: enviado.update(asunto=asunto, html=html_))
    al = {"id": 1, "tipo": "comprador", "titulo": "Un comprador para tu Apto", "detalle": "Busca 3 alcobas",
          "propiedad": {"id": 9}, "cliente": None}
    correo_service.resumen_alertas("Ana Ruiz", "ana@gmail.com", [al, dict(al, id=2)], mas_en_app=7)
    assert "compradores para tus inmuebles" in enviado["asunto"] and "precio" not in enviado["asunto"]
    assert "7 novedades más" in enviado["html"]
