"""Validación del seguimiento de contactos (sin BD)."""
from datetime import date

from src.services.seguimiento_service import salida, validar


def test_estado_nota_recordatorio():
    assert validar(estado="visita", nota="  Le gustó, quiere ir el sábado ", recordatorio="2026-10-12") == {
        "estado": "visita", "nota": "Le gustó, quiere ir el sábado", "recordatorio": date(2026, 10, 12)}


def test_se_pueden_borrar_nota_y_recordatorio():
    assert validar(nota="", recordatorio=None) == {"nota": None, "recordatorio": None}


def test_errores():
    assert "error" in validar(estado="ganado")
    assert "error" in validar(recordatorio="12/10/2026")
    assert "error" in validar(nota="x" * 2001)
    assert "error" in validar()


def test_sin_registro_es_por_contactar():
    assert salida(None)["estado"] == "por_contactar"
    assert salida({"seg_estado": None})["estado"] == "por_contactar"


# Precio de cierre (migración 075)
def test_precio_cierre_valido():
    from src.services.seguimiento_service import validar
    assert validar(precio_cierre=650000000) == {"precio_cierre": 650000000}
    assert validar(precio_cierre="650.000.000") == {"precio_cierre": 650000000}
    assert validar(precio_cierre=None) == {"precio_cierre": None}
    assert validar(estado="cerrado", precio_cierre="") == {"estado": "cerrado", "precio_cierre": None}


def test_precio_cierre_invalido():
    from src.services.seguimiento_service import validar
    assert "error" in validar(precio_cierre="abc")
    assert "error" in validar(precio_cierre=650)            # en millones, no en pesos
    assert "error" in validar(precio_cierre=10**12)


def test_salida_trae_precio_cierre():
    from src.services.seguimiento_service import salida
    assert salida(None)["precio_cierre"] is None
    assert salida({"seg_estado": "cerrado", "seg_precio_cierre": 700000000})["precio_cierre"] == 700000000


def test_sirvio_valida_y_sale():
    """¿Te sirvió? (migración 086): solo true/false/null."""
    from src.services.seguimiento_service import salida, validar
    assert validar(sirvio=True) == {"sirvio": True}
    assert validar(sirvio=None) == {"sirvio": None}
    assert "error" in validar(sirvio="si")
    assert salida({"seg_estado": "contactado", "seg_sirvio": False})["sirvio"] is False
    assert salida(None)["sirvio"] is None
