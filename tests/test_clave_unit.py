"""«¿Olvidaste tu clave?» (clave_service): por dónde sale el código y cuándo se rechaza. Sin BD."""
from contextlib import contextmanager

import pytest

from src.services import clave_service as c
from src.services.registro_service import RegistroError


class Cur:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append((" ".join(sql.split()), params))


class DB:
    def __init__(self):
        self.cursor = Cur()

        class _C:
            def commit(self_inner):
                pass
        self.conn = _C()


@pytest.fixture
def entorno(monkeypatch):
    estado = {"usuario": None, "fila": None, "recientes": 0, "wa": [], "correos": [], "db": DB()}

    @contextmanager
    def get_db():
        yield estado["db"]

    def fetch_one(cur, sql, params=None):
        return estado["fila"] if "codigos_clave" in sql else estado["usuario"]

    monkeypatch.setattr(c, "get_db", get_db)
    monkeypatch.setattr(c, "fetch_one", fetch_one)
    monkeypatch.setattr(c, "scalar", lambda cur, sql, params=None: estado["recientes"])
    monkeypatch.setattr(c, "enviar_whatsapp", lambda tel, txt: estado["wa"].append((tel, txt)))
    monkeypatch.setattr(c.correo_service, "codigo_clave", lambda n, e, cod, m: estado["correos"].append((e, cod)))
    monkeypatch.setattr(c.correo_service, "clave_cambiada", lambda n, e: estado["correos"].append((e, "cambiada")))
    # Sin red: WhatsApp conectado y sin SMS (los canales se prueban en test_codigo_canal_unit.py).
    import src.services.whatsapp_sender as ws
    import src.services.sms_sender as sms
    monkeypatch.setattr(ws, "instancia_conectada", lambda forzar=False: True)
    monkeypatch.setattr(sms, "disponible", lambda: False)
    return estado


AGENTE = {"id": 7, "nombre": "Ana Ruiz", "email": "ana@gmail.com", "telefono": "+573001112233",
          "telefono_verificado": True}


@pytest.mark.parametrize("dato", ["", "ana", "ana@", "300 11"])
def test_dato_invalido(dato):
    with pytest.raises(RegistroError):
        c.solicitar(dato)


def test_sin_cuenta_responde_igual(entorno):
    assert c.solicitar("nadie@gmail.com")["mensaje"] == c.GENERICO
    assert not entorno["wa"] and not entorno["correos"]


def test_envia_por_whatsapp_y_correo(entorno):
    entorno["usuario"] = AGENTE
    assert c.solicitar("Ana@Gmail.com ")["mensaje"] == c.GENERICO
    (tel, txt), = entorno["wa"]
    (correo, codigo), = entorno["correos"]
    assert tel == AGENTE["telefono"] and correo == AGENTE["email"]
    assert len(codigo) == 6 and codigo in txt
    insert = [p for s, p in entorno["db"].cursor.sql if s.startswith("INSERT INTO codigos_clave")][0]
    assert codigo not in str(insert) and insert[2] == "whatsapp,correo"   # solo el hash


def test_celular_sin_verificar_no_recibe_whatsapp(entorno):
    entorno["usuario"] = {**AGENTE, "telefono_verificado": False}
    c.solicitar("ana@gmail.com")
    assert not entorno["wa"] and len(entorno["correos"]) == 1


def test_sin_canal_no_crea_codigo(entorno):
    entorno["usuario"] = {**AGENTE, "telefono_verificado": False, "email": "x@fynder.co"}
    c.solicitar("x@fynder.co")
    assert not any(s.startswith("INSERT") for s, _ in entorno["db"].cursor.sql)


def test_limite_por_hora(entorno):
    entorno["usuario"], entorno["recientes"] = AGENTE, c.MAX_ENVIOS_HORA
    with pytest.raises(RegistroError) as e:
        c.solicitar("ana@gmail.com")
    assert e.value.codigo == "limite"


def test_restablecer(entorno):
    entorno["usuario"] = AGENTE
    entorno["fila"] = {"id": 1, "intentos": 0, "canales": "whatsapp", "codigo_hash": c._hash(7, "123456")}
    assert c.restablecer("3001112233", "123 456", "claveNueva1") == {"ok": True, "email": "ana@gmail.com"}
    sqls = [s for s, _ in entorno["db"].cursor.sql]
    assert any("password_hash = crypt" in s for s in sqls)
    assert any("UPDATE chat_user_sessions SET activa = FALSE" in s for s in sqls)
    assert ("ana@gmail.com", "cambiada") in entorno["correos"]


def test_restablecer_codigo_incorrecto_suma_intento(entorno):
    entorno["usuario"] = AGENTE
    entorno["fila"] = {"id": 1, "intentos": 3, "canales": "", "codigo_hash": c._hash(7, "123456")}
    with pytest.raises(RegistroError) as e:
        c.restablecer("ana@gmail.com", "654321", "claveNueva1")
    assert e.value.codigo == "incorrecto" and "1 intentos" in e.value.mensaje
    assert not any("password_hash" in s for s, _ in entorno["db"].cursor.sql)


@pytest.mark.parametrize("codigo, clave, campo", [("12345", "claveNueva1", "codigo"), ("123456", "corta", "clave")])
def test_restablecer_valida(codigo, clave, campo):
    with pytest.raises(RegistroError) as e:
        c.restablecer("ana@gmail.com", codigo, clave)
    assert e.value.campo == campo


def test_restablecer_sin_codigo_vigente(entorno):
    entorno["usuario"] = AGENTE
    with pytest.raises(RegistroError) as e:
        c.restablecer("ana@gmail.com", "123456", "claveNueva1")
    assert e.value.codigo == "vencido"
