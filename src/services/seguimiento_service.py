"""
Seguimiento de los contactos desbloqueados (módulo Contactos): en qué va el
negocio con cada contacto, una nota y un recordatorio para volver a escribirle.
Solo el agente que desbloqueó el contacto puede verlo o cambiarlo.

Precio de cierre (migración 075): al marcarlo «cerrado» el agente puede anotar en cuánto se cerró.
Opcional y privado: solo entra agregado a las cifras de mercado, nunca con su nombre ni el inmueble.
"""
from datetime import date
from typing import Any, Dict, Optional

from src.services.db import fetch_one, get_db

ESTADOS = ("por_contactar", "contactado", "visita", "negociando", "cerrado", "descartado")
NOTA_MAX = 2000

_NO_DADO = object()


def _error(codigo: str, mensaje: str) -> Dict[str, Any]:
    return {"ok": False, "error": codigo, "mensaje": mensaje}


def salida(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Seguimiento listo para la API (sin registro = por contactar)."""
    if not row or not row.get("seg_estado"):
        return {"estado": "por_contactar", "nota": None, "recordatorio": None, "actualizado": None, "precio_cierre": None,
                "sirvio": row.get("seg_sirvio") if row else None}
    return {
        "estado": row["seg_estado"],
        "nota": row.get("seg_nota"),
        "recordatorio": row["seg_recordatorio"].isoformat() if row.get("seg_recordatorio") else None,
        "actualizado": row["seg_updated_at"].isoformat() if row.get("seg_updated_at") else None,
        "precio_cierre": row.get("seg_precio_cierre"),
        # ¿Le sirvió? (migración 086): True / False / None (no ha respondido).
        "sirvio": row.get("seg_sirvio"),
    }


def validar(estado: Any = _NO_DADO, nota: Any = _NO_DADO, recordatorio: Any = _NO_DADO,
            precio_cierre: Any = _NO_DADO, sirvio: Any = _NO_DADO) -> Dict[str, Any]:
    """Valida los cambios; devuelve {campo: valor} o {"error": mensaje}."""
    sets: Dict[str, Any] = {}
    if estado is not _NO_DADO:
        if estado not in ESTADOS:
            return {"error": f"Estado inválido. Usa uno de: {', '.join(ESTADOS)}."}
        sets["estado"] = estado
    if nota is not _NO_DADO:
        texto = (nota or "").strip() if isinstance(nota, str) or nota is None else None
        if texto is None:
            return {"error": "La nota debe ser texto."}
        if len(texto) > NOTA_MAX:
            return {"error": f"La nota puede tener máximo {NOTA_MAX} caracteres."}
        sets["nota"] = texto or None
    if recordatorio is not _NO_DADO:
        if recordatorio in (None, ""):
            sets["recordatorio"] = None
        else:
            try:
                sets["recordatorio"] = date.fromisoformat(str(recordatorio)[:10])
            except ValueError:
                return {"error": "La fecha del recordatorio no es válida (AAAA-MM-DD)."}
    if precio_cierre is not _NO_DADO:
        if precio_cierre in (None, ""):
            sets["precio_cierre"] = None
        else:
            try:
                valor = int(float(str(precio_cierre).replace(".", "").replace(",", "").strip()))
            except ValueError:
                return {"error": "El precio de cierre debe ser un número en pesos."}
            if valor < 1_000_000 or valor > 100_000_000_000:
                return {"error": "Escribe el precio completo en pesos (p. ej. 650000000)."}
            sets["precio_cierre"] = valor
    if sirvio is not _NO_DADO:
        if sirvio is not None and not isinstance(sirvio, bool):
            return {"error": "«sirvio» debe ser true, false o null."}
        sets["sirvio"] = sirvio
    if not sets:
        return {"error": "No hay cambios."}
    return sets


def actualizar(user_id: int, desbloqueo_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
    cambios = validar(**{k: data[k] for k in ("estado", "nota", "recordatorio", "precio_cierre", "sirvio") if k in data})
    if "error" in cambios:
        return _error("invalido", cambios["error"])
    with get_db() as db:
        cur = db.cursor
        d = fetch_one(cur, "SELECT id FROM desbloqueos WHERE id = %s AND user_id = %s", (desbloqueo_id, user_id))
        if not d:
            return _error("no_encontrado", "No encontré ese contacto.")
        cols = list(cambios.keys())
        sets_sql = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols)
        if "estado" in cambios:
            sets_sql += ", estado_at = NOW()"
        if "precio_cierre" in cambios:
            sets_sql += ", precio_cierre_at = NOW()"
        if "sirvio" in cambios:
            sets_sql += ", sirvio_at = NOW()"
        cur.execute(
            f"""
            INSERT INTO contacto_seguimiento (desbloqueo_id, user_id, {", ".join(cols)})
            VALUES (%s, %s, {", ".join(["%s"] * len(cols))})
            ON CONFLICT (desbloqueo_id) DO UPDATE SET {sets_sql}, updated_at = NOW()
            RETURNING estado AS seg_estado, nota AS seg_nota, recordatorio AS seg_recordatorio,
                      updated_at AS seg_updated_at, precio_cierre AS seg_precio_cierre, sirvio AS seg_sirvio
            """,
            (desbloqueo_id, user_id, *[cambios[c] for c in cols]),
        )
        row = cur.fetchone()
        db.conn.commit()
    return {"ok": True, "desbloqueo_id": desbloqueo_id, "seguimiento": salida(dict(row))}
