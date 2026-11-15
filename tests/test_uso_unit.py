"""Admin › Uso: nivel de cada agente y la consulta que junta las funciones (sin base de datos)."""
from src.services import uso_service as u


def test_nivel_por_dias_activos_normalizado_a_30():
    assert u._nivel(8, 30, True) == "alto"
    assert u._nivel(3, 30, True) == "medio"
    assert u._nivel(1, 30, True) == "bajo"
    assert u._nivel(2, 7, True) == "alto"      # 2 de 7 días ≈ 8,6 al mes
    assert u._nivel(1, 90, True) == "bajo"     # activo alguna vez en el periodo nunca es dormido
    assert u._nivel(0, 30, True) == "dormido"
    assert u._nivel(0, 30, False) == "sin_empezar"


def test_consulta_de_funciones_incluye_todas_con_su_clave():
    sql = u._f_sql()
    for clave, _, _, _ in u.FUNCIONES:
        assert f"SELECT '{clave}' AS k" in sql
    assert sql.count(" AS k, x.u, x.t FROM (") == len(u.FUNCIONES)


def test_pasos_del_embudo_usan_funciones_que_existen():
    claves = {k for k, _, _, _ in u.FUNCIONES}
    for _, _, fns in u.PASOS:
        assert fns is None or set(fns) <= claves
    assert [p[0] for p in u.PASOS][:2] == ["registro", "celular"]
