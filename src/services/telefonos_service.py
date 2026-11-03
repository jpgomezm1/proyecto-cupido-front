"""
Números anteriores de un agente (migración 073).

El agente declara en Mi cuenta › Perfil un número que ya no usa (WhatsApp bloqueado, cambió de
línea). Queda `pendiente`; el admin lo aprueba en Agentes › Números y entonces se pasa al número
activo y verificado del agente lo que estaba a nombre del viejo:
- propiedades.agente_captador_telefono: dueño («Mis inmuebles», editar, «propio»);
- propiedades.telefono: el contacto que recibe quien abre el inmueble con una llave;
- pedidos.agente_telefono: sus pedidos.
Sin tocar la frescura de los avisos (SET LOCAL fynder.sin_fecha, migración 072).

Lo que llegue después desde los grupos con un número aprobado entra a nombre del activo
(`numero_activo`, lo usa cupido_manager).
"""
import json
import re
from typing import Any, Dict, List, Optional

from src.services.db import fetch_all, fetch_one, get_db, scalar

MAX_PENDIENTES = 5
D10 = "RIGHT(REGEXP_REPLACE(COALESCE({c}, ''), '[^0-9]', '', 'g'), 10)"


class TelefonoError(Exception):
    pass


def _diez(telefono: Optional[str]) -> str:
    return re.sub(r"\D", "", telefono or "")[-10:]


def _inmuebles(cur, tel10: str) -> int:
    return scalar(cur, f"SELECT COUNT(*) FROM propiedades WHERE {D10.format(c='agente_captador_telefono')} = %s",
                  (tel10,)) or 0


def mis_numeros(user_id: int) -> List[Dict[str, Any]]:
    with get_db() as db:
        return fetch_all(db.cursor, """
            SELECT id, telefono_10, estado, inmuebles, movidos, created_at, resuelto_at
            FROM telefonos_anteriores WHERE user_id = %s AND estado <> 'rechazado'
            ORDER BY created_at DESC""", (user_id,))


def solicitar(user_id: int, telefono: str) -> Dict[str, Any]:
    tel = _diez(telefono)
    if len(tel) != 10 or not tel.startswith("3"):
        raise TelefonoError("Escribe el celular completo (10 dígitos, empieza por 3).")
    with get_db() as db:
        cur = db.cursor
        u = fetch_one(cur, "SELECT telefono, telefono_verificado FROM chat_users WHERE id = %s", (user_id,))
        if not u or not u["telefono_verificado"]:
            raise TelefonoError("Primero verifica tu celular actual: tus inmuebles pasan a ese número.")
        if _diez(u["telefono"]) == tel:
            raise TelefonoError("Ese es tu número actual.")
        if scalar(cur, f"SELECT COUNT(*) FROM chat_users WHERE id <> %s AND telefono_verificado AND {D10.format(c='telefono')} = %s",
                  (user_id, tel)):
            raise TelefonoError("Ese número está verificado en otra cuenta de Fynder. Escríbenos si es tuyo.")
        if scalar(cur, "SELECT COUNT(*) FROM telefonos_anteriores WHERE telefono_10 = %s AND estado = 'aprobado' AND user_id <> %s",
                  (tel, user_id)):
            raise TelefonoError("Ese número ya está asociado a otra cuenta. Escríbenos si es tuyo.")
        if scalar(cur, "SELECT COUNT(*) FROM telefonos_anteriores WHERE user_id = %s AND telefono_10 = %s AND estado <> 'rechazado'",
                  (user_id, tel)):
            raise TelefonoError("Ya lo agregaste.")
        if (scalar(cur, "SELECT COUNT(*) FROM telefonos_anteriores WHERE user_id = %s AND estado = 'pendiente'", (user_id,)) or 0) >= MAX_PENDIENTES:
            raise TelefonoError("Ya tienes varios números esperando revisión. Te avisamos al aprobarlos.")
        fila = fetch_one(cur, """
            INSERT INTO telefonos_anteriores (user_id, telefono_10, inmuebles) VALUES (%s, %s, %s)
            RETURNING id, telefono_10, estado, inmuebles, movidos, created_at, resuelto_at""",
                         (user_id, tel, _inmuebles(cur, tel)))
        db.conn.commit()
    return fila


def quitar(user_id: int, solicitud_id: int) -> None:
    """El agente retira un número que todavía no se ha aprobado."""
    with get_db() as db:
        db.cursor.execute("DELETE FROM telefonos_anteriores WHERE id = %s AND user_id = %s AND estado = 'pendiente'",
                          (solicitud_id, user_id))
        if not db.cursor.rowcount:
            raise TelefonoError("Ese número ya fue revisado; escríbenos si hay que cambiarlo.")
        db.conn.commit()


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------

def listar(estado: str = "pendiente") -> List[Dict[str, Any]]:
    with get_db() as db:
        return fetch_all(db.cursor, """
            SELECT t.id, t.user_id, t.telefono_10, t.estado, t.inmuebles, t.movidos, t.resuelto_por,
                   t.resuelto_at, t.created_at, u.nombre, u.email, u.telefono AS telefono_activo,
                   u.telefono_verificado
            FROM telefonos_anteriores t JOIN chat_users u ON u.id = t.user_id
            WHERE (%s = 'todos' OR t.estado = %s)
            ORDER BY t.created_at DESC LIMIT 200""", (estado, estado))


def mover(cur, viejos: List[str], nuevo_e164: str) -> Dict[str, int]:
    """Pasa dueño, contacto y pedidos de los números viejos al nuevo. El caller hace commit."""
    cur.execute("SET LOCAL fynder.sin_fecha = '1'")
    cur.execute(f"UPDATE propiedades SET agente_captador_telefono = %s WHERE {D10.format(c='agente_captador_telefono')} = ANY(%s)",
                (nuevo_e164, viejos))
    duenos = cur.rowcount
    cur.execute(f"UPDATE propiedades SET telefono = %s WHERE {D10.format(c='telefono')} = ANY(%s)", (nuevo_e164, viejos))
    contactos = cur.rowcount
    cur.execute(f"UPDATE pedidos SET agente_telefono = %s WHERE {D10.format(c='agente_telefono')} = ANY(%s)", (nuevo_e164, viejos))
    return {"inmuebles": duenos, "contactos": contactos, "pedidos": cur.rowcount}


def aprobar(solicitud_id: int, admin: str) -> Dict[str, Any]:
    with get_db() as db:
        cur = db.cursor
        s = fetch_one(cur, """
            SELECT t.*, u.telefono AS telefono_activo, u.telefono_verificado
            FROM telefonos_anteriores t JOIN chat_users u ON u.id = t.user_id
            WHERE t.id = %s FOR UPDATE OF t""", (solicitud_id,))
        if not s or s["estado"] != "pendiente":
            raise TelefonoError("Esa solicitud ya no está pendiente.")
        if not s["telefono_verificado"]:
            raise TelefonoError("El agente no tiene su celular actual verificado: no hay a qué número pasarlo.")
        if scalar(cur, f"SELECT COUNT(*) FROM chat_users WHERE id <> %s AND telefono_verificado AND {D10.format(c='telefono')} = %s",
                  (s["user_id"], s["telefono_10"])):
            raise TelefonoError("Ese número está verificado en otra cuenta: no se puede aprobar.")
        movidos = mover(cur, [s["telefono_10"]], f"+57{_diez(s['telefono_activo'])}")
        cur.execute("""UPDATE telefonos_anteriores SET estado = 'aprobado', movidos = %s, resuelto_por = %s, resuelto_at = NOW()
                       WHERE id = %s""", (json.dumps(movidos), admin, solicitud_id))
        db.conn.commit()
    try:
        from src.services.auditoria import registrar
        registrar("telefono_anterior_aprobado", s["user_id"], {"telefono": s["telefono_10"], **movidos})
    except Exception:  # noqa: BLE001  (la auditoría no bloquea)
        pass
    return {"id": solicitud_id, "movidos": movidos}


def rechazar(solicitud_id: int, admin: str) -> None:
    with get_db() as db:
        db.cursor.execute("""UPDATE telefonos_anteriores SET estado = 'rechazado', resuelto_por = %s, resuelto_at = NOW()
                             WHERE id = %s AND estado = 'pendiente'""", (admin, solicitud_id))
        if not db.cursor.rowcount:
            raise TelefonoError("Esa solicitud ya no está pendiente.")
        db.conn.commit()


def numero_activo(telefono: Optional[str]) -> Optional[str]:
    """Si `telefono` es un número anterior aprobado, el número activo del agente (+57…); si no, None."""
    tel = _diez(telefono)
    if len(tel) != 10:
        return None
    try:
        with get_db() as db:
            fila = fetch_one(db.cursor, """
                SELECT u.telefono FROM telefonos_anteriores t JOIN chat_users u ON u.id = t.user_id
                WHERE t.telefono_10 = %s AND t.estado = 'aprobado' AND u.telefono_verificado""", (tel,))
    except Exception:  # noqa: BLE001  (si falla, la captura sigue con el número que llegó)
        return None
    return f"+57{_diez(fila['telefono'])}" if fila else None
