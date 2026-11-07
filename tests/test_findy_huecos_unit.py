"""Huecos de intención de la semana 1: preguntas que quedaban sin respuesta útil. Sin BD ni IA."""
import pytest

from src.api import conversations as conv
from src.services import busqueda


@pytest.mark.parametrize("texto", ["Alto de Palmas", "el poblado", "Sabaneta?"])
def test_solo_un_lugar_lo_toma_como_zona(texto):
    m = busqueda.guia_sin_pedido(texto)
    assert m.startswith("¿Buscas en ") and "hasta" in m


def test_mensaje_generico_trae_ejemplo_y_link():
    m = busqueda.guia_sin_pedido("hola, qué tal todo por allá con los clientes")
    assert "Por ejemplo" in m and "link" in m


def test_arriendo_antes_que_no_es_busqueda(monkeypatch):
    monkeypatch.setattr(busqueda, "interpretar", lambda t, p=None: {"es_busqueda": False, "negocio": "arriendo"})
    monkeypatch.setattr(busqueda, "_embedding_texto", lambda t: None)
    monkeypatch.setattr(busqueda, "gazetteer", lambda: None)
    assert busqueda.buscar("¿Hay apartamentos o casas en arriendo?")["tipo"] == "arriendo"


@pytest.mark.parametrize("texto, trae", [
    ("Busco para mi cliente Angela Bravo", False),
    ("para mi cliente Ana, apto en Laureles hasta 600", True),
    ("para mi clienta Sofía 3 habitaciones", True),
])
def test_trae_pedido(texto, trae):
    assert busqueda.trae_pedido(texto) is trae


@pytest.mark.parametrize("texto, nombre", [
    ("Busco para mi cliente Angela Bravo", "Angela Bravo"),
    ("busco algo para la clienta Sofía", "Sofía"),
    ("para mi cliente un apto", None),
])
def test_cliente_mencionado(texto, nombre):
    m = conv._CLIENTE_MENCIONADO.search(texto)
    assert (m.group(1) if m else None) == nombre


class _Cur:
    def __init__(self, filas):
        self.filas, self.sql = filas, []

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split()))

    def fetchone(self):
        return {"cliente_id": None}

    def fetchall(self):
        return self.filas


class _DB:
    def __init__(self, filas):
        self.cursor = _Cur(filas)

        class _C:
            def rollback(self):
                pass
        self.conn = _C()


def test_liga_al_cliente_si_es_unico():
    db = _DB([{"id": 4, "nombre": "Angela Bravo", "perfil": {"tipos": ["apartamento"]}}])
    r = conv._ligar_cliente_mencionado(db, 10, 1, "Busco para mi cliente Angela Bravo")
    assert r["id"] == 4 and any(s.startswith("UPDATE conversaciones_busqueda SET cliente_id") for s in db.cursor.sql)


def test_no_adivina_si_es_ambiguo():
    db = _DB([{"id": 4, "nombre": "Angela Bravo", "perfil": {}}, {"id": 5, "nombre": "Angela Ruiz", "perfil": {}}])
    assert conv._ligar_cliente_mencionado(db, 10, 1, "para mi cliente Angela") is None
