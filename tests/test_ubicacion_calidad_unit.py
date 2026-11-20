"""Barrio del catálogo en las tarjetas y calidad del aviso para proyectos (feedback VIP 18/19-nov)."""
from src.services.barrios_service import etiqueta
from src.services.radar_service import datos_faltantes, es_proyecto


def test_etiqueta_barrio_y_sector():
    assert etiqueta("Los Balsos", "14 - El Poblado", "barrio") == "Los Balsos · El Poblado"
    assert etiqueta("El Poblado", "14 - El Poblado", "sector") == "El Poblado"
    assert etiqueta("Guayabal", "15 - Guayabal", "barrio") == "Guayabal"
    assert etiqueta("Loma de los Mesa", None, "barrio") == "Loma de los Mesa"
    assert etiqueta(None, "14 - El Poblado") is None


def test_es_proyecto():
    assert es_proyecto({"titulo": "Apto sobre planos en Sabaneta"})
    assert es_proyecto({"descripcion": "Se vende CESIÓN DE DERECHOS, entrega 2027"})
    assert es_proyecto({"descripcion": "Proyecto en preventa"})
    assert not es_proyecto({"titulo": "Casa moderna en Loma del Escobero", "descripcion": "Usada, 3 niveles"})


def test_proyecto_no_pide_administracion():
    base = {"tipo_propiedad": "Apartamento", "area_construida": 68, "habitaciones": 2, "banos": 2,
            "parqueaderos": 1, "estrato": 4, "administracion": None}
    assert "administración" in datos_faltantes(base)
    assert "administración" not in datos_faltantes({**base, "descripcion": "Apartamento sobre planos"})


def test_niveles_de_casa():
    from src.services.ficha_service import niveles
    assert niveles("Casa", "Casa de 3 niveles en Belén") == 3
    assert niveles("Casa Campestre", None, "distribuida en dos plantas con jardín") == 2
    assert niveles("Casa", None, "Todo en un solo nivel, ideal para adultos mayores") == 1
    assert niveles("Casa", None, "residencia de planta única") == 1
    assert niveles("Casa", None, "con una planta eléctrica y un nivel de acabados alto") is None
    assert niveles("Casa", None, "pisos en porcelanato") is None
    assert niveles("Apartamento", "Apto dúplex de 2 niveles") is None
