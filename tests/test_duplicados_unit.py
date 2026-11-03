"""El mismo inmueble de varios agentes (migración 076): agrupación por huella + ciudad + área."""
from src.services import duplicados_service as d

H0 = "0" * 64
CASI = "0" * 62 + "ff"          # 8 bits distintos de H0
OTRA = "f" * 64                  # 256 bits distintos


def f(i, h, area=86.0, ciudad="envigado", hab=3):
    return {"id": i, "dhash": h, "area": area, "ciudad": ciudad, "hab": hab}


def test_misma_foto_area_y_ciudad_es_el_mismo():
    assert d._grupos([f(5, H0), f(9, CASI), f(7, H0, area=87.5)]) == {5: 5, 7: 5, 9: 5}


def test_otra_ciudad_otra_area_u_otras_alcobas_no():
    assert d._grupos([f(1, H0), f(2, H0, ciudad="sabaneta")]) == {}
    assert d._grupos([f(1, H0), f(2, H0, area=95.0)]) == {}
    assert d._grupos([f(1, H0), f(2, H0, hab=2)]) == {}
    assert d._grupos([f(1, H0, hab=None), f(2, H0, hab=2)]) == {1: 1, 2: 1}


def test_fotos_distintas_no():
    assert d._grupos([f(1, H0), f(2, OTRA)]) == {}


def test_foto_generica_repetida_se_ignora():
    filas = [f(i, H0) for i in range(1, d.HUELLA_GENERICA + 2)]
    assert d._grupos(filas) == {}


def test_distancia():
    assert d.distancia(H0, CASI) == 8 and d.distancia(H0, OTRA) == 256


def test_busqueda_deja_una_por_inmueble(monkeypatch):
    from src.services import busqueda
    monkeypatch.setattr(d, "grupos_de", lambda ids: {1: {"grupo": 1, "n": 3, "precio_min": 450},
                                                     4: {"grupo": 1, "n": 3, "precio_min": 450},
                                                     7: {"grupo": 1, "n": 3, "precio_min": 450}})
    r = busqueda._uno_por_inmueble([{"id": 4}, {"id": 2}, {"id": 1}, {"id": 7}, {"id": 9}])
    assert [x["id"] for x in r] == [4, 2, 9]
    assert r[0]["otras_publicaciones"] == {"n": 2, "desde": 450} and "otras_publicaciones" not in r[1]
