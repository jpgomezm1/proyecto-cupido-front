"""Avisos viejos: bajan un poco en la búsqueda y «ya se vendió» tiene su propio tope de devoluciones."""
import datetime as dt

from src.services import busqueda
from src.services import suscripcion_service as svc


def test_factor_antiguedad():
    hoy = dt.datetime.now()
    assert busqueda._factor_antiguedad(None) == 1.0
    assert busqueda._factor_antiguedad(hoy - dt.timedelta(days=30)) == 1.0
    assert busqueda._factor_antiguedad(hoy - dt.timedelta(days=150)) == 0.95
    assert busqueda._factor_antiguedad(hoy - dt.timedelta(days=300)) == 0.9


def test_vendido_tiene_su_propio_tope():
    assert svc._es_vendido("propiedad", "ya_no_disponible")
    assert not svc._es_vendido("pedido", "ya_no_disponible")
    assert not svc._es_vendido("propiedad", "numero_equivocado")
    assert svc.limite_reembolsos_vendido_mes() > svc.limite_reembolsos_mes()
