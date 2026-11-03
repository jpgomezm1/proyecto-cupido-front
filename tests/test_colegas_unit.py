"""Lista negra de colegas (migración 074): el filtro SQL y quién está buscando, sin BD."""
from src.services import colegas_service as col


def test_sin_usuario_no_filtra(monkeypatch):
    monkeypatch.setattr(col, "bloqueados", lambda uid: ["3001112233"] if uid else [])
    assert col.filtro_sql(("p.telefono",)) == (None, [])


def test_filtro_con_usuario_del_worker(monkeypatch):
    monkeypatch.setattr(col, "bloqueados", lambda uid: ["3001112233", "3104445566"] if uid == 7 else [])
    with col.como(7):
        sql, params = col.filtro_sql(("p.agente_captador_telefono", "p.telefono"))
    assert sql.count("<> ALL(%s)") == 2 and params == [["3001112233", "3104445566"]] * 2
    assert col.filtro_sql(("p.telefono",)) == (None, [])   # fuera del bloque ya no aplica


def test_usuario_explicito_gana(monkeypatch):
    monkeypatch.setattr(col, "bloqueados", lambda uid: ["3001112233"] if uid == 9 else [])
    sql, params = col.filtro_sql(("p.agente_telefono",), 9)
    assert sql and params == [["3001112233"]]


def test_busqueda_aplica_la_lista_negra(monkeypatch):
    """_candidatos manda la condición al SQL cuando el agente tiene colegas bloqueados."""
    from src.services import busqueda
    capturado = {}

    class Cur:
        pass

    class Db:
        cursor = Cur()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(col, "bloqueados", lambda uid: ["3001112233"] if uid == 5 else [])
    monkeypatch.setattr(busqueda, "get_db", lambda: Db())
    monkeypatch.setattr(busqueda, "fetch_all", lambda cur, sql, params: capturado.update(sql=sql, params=params) or [])
    with col.como(5):
        busqueda._candidatos({"tipos": ["apartamento"]}, None)
    assert "<> ALL(%s)" in capturado["sql"] and ["3001112233"] in capturado["params"]
    busqueda._candidatos({"tipos": ["apartamento"]}, None)
    assert "<> ALL(%s)" not in capturado["sql"]
