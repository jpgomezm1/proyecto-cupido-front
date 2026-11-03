"""
Lista negra de colegas (migración 074).

El agente bloquea a un colega desde un contacto que abrió con una llave. Desde ese momento no le
salen los inmuebles ni los pedidos de ese número: el filtro vive en `filtro_sql`, que usan
busqueda._candidatos (Findy, MCP, encargos, alertas), compradores_service y el inventario.

La llave de ese contacto se devuelve si lo bloquea dentro de las 24 h siguientes a abrirlo, el
contacto le costó una llave y no lleva más de 2 devoluciones por lista negra este mes (así no se
puede abrir, mirar quién es y recuperar la llave cada vez).

¿Quién está buscando? `usuario_actual()`: el que fije `como(user_id)` (worker), el agente del MCP
(identity_context) o el agente del request web (request.chat_user).
"""
import contextlib
import contextvars
import re
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from src.services.db import fetch_all, fetch_one, get_db, scalar

HORAS_PARA_DEVOLVER = 24
DEVOLUCIONES_MES = 2
_TZ = "America/Bogota"
_LOCK_COBRO = 7101   # el mismo de suscripcion_service: no cruzar un cobro con una devolución

_usuario: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar("fynder_colegas_usuario", default=None)


class ColegaError(Exception):
    pass


def _diez(t: Optional[str]) -> str:
    return re.sub(r"\D", "", t or "")[-10:]


# ---------------------------------------------------------------------------
# Quién busca y qué se oculta
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def como(user_id: Optional[int]) -> Iterator[None]:
    """Las búsquedas dentro del bloque se hacen como `user_id` (lo usa el worker)."""
    token = _usuario.set(user_id)
    try:
        yield
    finally:
        _usuario.reset(token)


def usuario_actual() -> Optional[int]:
    uid = _usuario.get()
    if uid:
        return uid
    try:
        from src.mcp_server.identity_context import _bound_agent
        agente = _bound_agent.get()
        if agente is not None:
            return agente.user_id
    except Exception:  # noqa: BLE001
        pass
    try:
        from flask import has_request_context, request
        if has_request_context():
            u = getattr(request, "chat_user", None)
            if u:
                return u.get("id")
    except Exception:  # noqa: BLE001
        pass
    return None


def bloqueados(user_id: Optional[int]) -> List[str]:
    if not user_id:
        return []
    try:
        with get_db() as db:
            return [r["telefono_10"] for r in fetch_all(db.cursor,
                    "SELECT telefono_10 FROM colegas_bloqueados WHERE user_id = %s", (user_id,))]
    except Exception:  # noqa: BLE001  (si falla, se busca sin filtro: nunca rompe una búsqueda)
        return []


def filtro_sql(columnas: Sequence[str], user_id: Optional[int] = None) -> Tuple[Optional[str], List[Any]]:
    """Condición SQL que deja fuera los números bloqueados en esas columnas, o (None, []) si no hay."""
    tels = bloqueados(user_id if user_id is not None else usuario_actual())
    if not tels:
        return None, []
    partes = [f"RIGHT(REGEXP_REPLACE(COALESCE({c}, ''), '[^0-9]', '', 'g'), 10) <> ALL(%s)" for c in columnas]
    return "(" + " AND ".join(partes) + ")", [tels] * len(columnas)


# ---------------------------------------------------------------------------
# Bloquear / desbloquear
# ---------------------------------------------------------------------------

def listar(user_id: int) -> List[Dict[str, Any]]:
    with get_db() as db:
        return fetch_all(db.cursor, """
            SELECT id, telefono_10, nombre, agencia, llave_devuelta, created_at
            FROM colegas_bloqueados WHERE user_id = %s ORDER BY created_at DESC""", (user_id,))


def bloquear(user_id: int, desbloqueo_id: int) -> Dict[str, Any]:
    with get_db() as db:
        cur = db.cursor
        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (_LOCK_COBRO, user_id))
        d = fetch_one(cur, """
            SELECT id, contacto_telefono, contacto_nombre, contacto_agencia, estado, fuente_credito, created_at,
                   created_at > NOW() - make_interval(hours => %s) AS reciente
            FROM desbloqueos WHERE id = %s AND user_id = %s""", (HORAS_PARA_DEVOLVER, desbloqueo_id, user_id))
        if not d:
            raise ColegaError("No encontré ese contacto entre los que abriste.")
        tel = _diez(d["contacto_telefono"])
        if len(tel) != 10:
            raise ColegaError("Ese contacto no tiene un celular que podamos bloquear.")
        propio = fetch_one(cur, "SELECT telefono FROM chat_users WHERE id = %s", (user_id,))
        if propio and _diez(propio["telefono"]) == tel:
            raise ColegaError("Ese es tu número.")
        if scalar(cur, "SELECT 1 FROM colegas_bloqueados WHERE user_id = %s AND telefono_10 = %s", (user_id, tel)):
            raise ColegaError("Ya no te mostramos los inmuebles de ese colega.")

        devueltas = scalar(cur, f"""
            SELECT COUNT(*) FROM colegas_bloqueados
            WHERE user_id = %s AND llave_devuelta
              AND created_at >= date_trunc('month', NOW() AT TIME ZONE '{_TZ}') AT TIME ZONE '{_TZ}'""",
                           (user_id,)) or 0
        devolver = bool(d["reciente"] and d["estado"] == "vigente" and d["fuente_credito"] != "gratis"
                        and devueltas < DEVOLUCIONES_MES)
        if devolver:
            cur.execute("UPDATE desbloqueos SET estado = 'reembolsado' WHERE id = %s AND estado = 'vigente'", (d["id"],))
            devolver = cur.rowcount == 1
        cur.execute("""
            INSERT INTO colegas_bloqueados (user_id, telefono_10, nombre, agencia, desbloqueo_id, llave_devuelta)
            VALUES (%s, %s, %s, %s, %s, %s)""",
                    (user_id, tel, d["contacto_nombre"], d["contacto_agencia"], d["id"], devolver))
        db.conn.commit()

    if devolver:
        motivo = None
    elif not d["reciente"]:
        motivo = f"Ya pasaron más de {HORAS_PARA_DEVOLVER} horas desde que abriste el contacto."
    elif d["fuente_credito"] == "gratis" or d["estado"] != "vigente":
        motivo = "Ese contacto no te costó una llave."
    else:
        motivo = f"Este mes ya te devolvimos {DEVOLUCIONES_MES} llaves por la lista negra."
    return {"ok": True, "llave_devuelta": devolver, "motivo_sin_devolucion": motivo,
            "nombre": d["contacto_nombre"]}


def quitar(user_id: int, bloqueo_id: int) -> None:
    """Vuelve a mostrar los inmuebles de ese colega (la llave devuelta no se cobra de nuevo)."""
    with get_db() as db:
        db.cursor.execute("DELETE FROM colegas_bloqueados WHERE id = %s AND user_id = %s", (bloqueo_id, user_id))
        if not db.cursor.rowcount:
            raise ColegaError("Ese colega ya no estaba en tu lista.")
        db.conn.commit()

