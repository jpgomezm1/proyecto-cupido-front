"""
Referidos (migración 077): un agente invita a un colega con su link (/registro?ref=<pagina_slug>).
Cuando el invitado verifica su celular (un celular solo puede estar verificado en una cuenta, así
que no se puede inflar con cuentas falsas), quien invitó gana PREMIO_INVITA Fyns y el invitado
PREMIO_INVITADO, como logros ('referido' / 'invitado') que respetan el tope mensual de Fyns.
Máximo MAX_MES premios por mes para quien invita.
"""
from typing import Any, Dict, Optional

from src.services.db import fetch_one, get_db, scalar

PREMIO_INVITA = 200     # 2 llaves
PREMIO_INVITADO = 100   # 1 llave
MAX_MES = 10
_TZ = "America/Bogota"


def quien_invita(cur, ref: Optional[str]) -> Optional[int]:
    """El agente dueño del link (activo y verificado), o None."""
    ref = (ref or "").strip().lower()[:60]
    if not ref:
        return None
    u = fetch_one(cur, "SELECT id FROM chat_users WHERE LOWER(pagina_slug) = %s AND activo AND telefono_verificado", (ref,))
    return u["id"] if u else None


def premiar(user_id: int) -> Dict[str, Any]:
    """Se llama al verificar el celular del invitado. Idempotente (logros únicos por referencia)."""
    from src.services import logros_service
    with get_db() as db:
        cur = db.cursor
        u = fetch_one(cur, """
            SELECT i.id, i.referido_por, i.telefono_verificado, r.telefono_verificado AS ref_verificado, r.activo AS ref_activo
            FROM chat_users i LEFT JOIN chat_users r ON r.id = i.referido_por WHERE i.id = %s""", (user_id,))
        if not u or not u["referido_por"] or not u["telefono_verificado"] or not u["ref_activo"]:
            return {"ok": False}
        ref = u["referido_por"]
        este_mes = scalar(cur, f"""
            SELECT COUNT(*) FROM logros WHERE user_id = %s AND codigo = 'referido'
              AND created_at >= date_trunc('month', NOW() AT TIME ZONE '{_TZ}') AT TIME ZONE '{_TZ}'""", (ref,)) or 0
        premio_ref = PREMIO_INVITA if este_mes < MAX_MES else 0
        a = logros_service._otorgar(cur, ref, "referido", f"user:{user_id}", premio_ref, False, bool(u["ref_verificado"]))
        b = logros_service._otorgar(cur, user_id, "invitado", f"por:{ref}", PREMIO_INVITADO, False, True)
        db.conn.commit()
    return {"ok": True, "referido": a, "invitado": b}


def mi_invitacion(user_id: int) -> Dict[str, Any]:
    """El link de invitación del agente y cómo le ha ido."""
    from src.services.valorador_service import _asignar_slug
    with get_db() as db:
        cur = db.cursor
        u = fetch_one(cur, "SELECT nombre, pagina_slug, telefono_verificado FROM chat_users WHERE id = %s", (user_id,))
        if not u or not u["telefono_verificado"]:
            return {"ref": None, "motivo": "Verifica tu celular para invitar colegas."}
        ref = u.get("pagina_slug") or _asignar_slug(cur, user_id, u.get("nombre"))
        db.conn.commit()
        invitados = scalar(cur, "SELECT COUNT(*) FROM chat_users WHERE referido_por = %s", (user_id,)) or 0
        activos = scalar(cur, "SELECT COUNT(*) FROM chat_users WHERE referido_por = %s AND telefono_verificado", (user_id,)) or 0
        fyns = scalar(cur, "SELECT COALESCE(SUM(fyns), 0) FROM logros WHERE user_id = %s AND codigo = 'referido'", (user_id,)) or 0
    return {"ref": ref, "motivo": None, "invitados": int(invitados), "verificados": int(activos), "fyns": int(fyns),
            "premio": PREMIO_INVITA, "premio_invitado": PREMIO_INVITADO, "max_mes": MAX_MES}
