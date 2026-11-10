"""Filtros del mapa en el servidor (selección múltiple, 10-nov-2026). Sin BD."""
from src.services import mapa_service as m

APTO = {"t": "Apartamento", "p": 900e6, "h": 3, "s": 150, "g": 2, "an": 2010}
CASA = {"t": "Casa", "p": 500e6, "h": 4, "s": 220, "g": 0, "an": None}


def _f(**k):
    return m.normalizar_filtros(k)


def test_listas_se_cumplen_con_cualquiera():
    f = _f(tipos=["Apartamento", "Casa"], precios=[[400e6, 800e6], [800e6, 1500e6]])
    assert m.punto_pasa(APTO, f) and m.punto_pasa(CASA, f)
    assert not m.punto_pasa(APTO, _f(tipos=["Casa"]))


def test_habitaciones_y_parqueaderos_exactos():
    assert m.punto_pasa(CASA, _f(habs=[4]))            # 4 = 4 o más
    assert not m.punto_pasa(APTO, _f(habs=[1, 2]))
    assert m.punto_pasa(CASA, _f(parqs=[0]))           # «Sin» parqueadero
    assert not m.punto_pasa(APTO, _f(parqs=[0, 1]))


def test_rangos_de_area_y_ano():
    assert m.punto_pasa(APTO, _f(areas=[[120, 200]])) and not m.punto_pasa(CASA, _f(areas=[[120, 200]]))
    assert not m.punto_pasa(CASA, _f(anos=[[2015, None]]))      # sin año no pasa


def test_sueltos_siguen_funcionando():
    assert m.punto_pasa(APTO, _f(tipo="apartamento", precio_min=800e6, precio_max=1500e6, area_min=120, area_max=200))


def test_pedidos():
    ped = {"criterios": {"tipos": ["apartamento"], "habitaciones_min": 3, "presupuesto_max": 1.6e9}}
    assert m.pedido_pasa(ped, _f(tipos=["Apartamento"], habs=[3], precios=[[800e6, 1500e6]]))   # 15 % de holgura
    assert not m.pedido_pasa(ped, _f(tipos=["Casa"]))
    assert not m.pedido_pasa(ped, _f(habs=[2]))
    assert m.pedido_pasa({"criterios": {}}, _f(tipos=["Casa"], habs=[2], areas=[[70, 120]]))     # sin datos: cuenta


def test_normalizar_descarta_basura():
    assert m.normalizar_filtros(None) == {} and m.normalizar_filtros({"tipos": [], "precio_min": "x"}) == {}
