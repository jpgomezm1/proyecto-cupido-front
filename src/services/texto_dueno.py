"""
El texto del portal (Wasi, Lobbie, Tu360) para el dueño del aviso y sus clientes (Luz y Sara, 10-nov-2026).

Fynder reescribe título y descripción de lo que capta (core/listing_anonymizer.py) para que otro agente
no pueda rastrear el aviso en el portal y saltarse la llave. Esa protección se mantiene frente a los demás
agentes. Pero el dueño prefiere su propio texto: lo ve en Mis inmuebles y sale en los links que él manda
a sus clientes. Esos links llevan una firma (`w`) que solo genera el servidor para el dueño; con `?a=`
solo (que cualquiera puede cambiar) no se muestra.
"""
import hashlib
import hmac
import re
from typing import Any, Dict, Iterable, Optional

from src.services.redact import redact_phones
from src.services.share_service import _b64e, _secret

_URL = re.compile(r"(https?://\S+|www\.\S+|\S+@\S+\.\w+)", re.I)


def firma(property_id: int, user_id: int) -> str:
    body = f"texto:{int(property_id)}:{int(user_id)}"
    return _b64e(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())[:16]


def firma_valida(property_id: Any, user_id: Any, w: Optional[str]) -> bool:
    try:
        return bool(w) and hmac.compare_digest(firma(int(property_id), int(user_id)), str(w))
    except (TypeError, ValueError):
        return False


def _limpio(texto: Optional[str]) -> Optional[str]:
    if not texto or not texto.strip():
        return None
    return _URL.sub("", redact_phones(texto)).strip() or None


def textos_portal(cur, ids: Iterable[int]) -> Dict[int, Dict[str, Optional[str]]]:
    """{id: {titulo, descripcion}} del portal, sin teléfonos ni links. Si el dueño ya editó un campo en
    Fynder, manda lo suyo (no se devuelve ese campo)."""
    ids = [int(i) for i in ids if i]
    if not ids:
        return {}
    cur.execute("""
        SELECT id, titulo_original, descripcion_original, COALESCE(campos_editados, '{}') AS editados
        FROM propiedades WHERE id = ANY(%s) AND origen LIKE '%%\\_Captado' AND titulo_original IS NOT NULL
    """, (ids,))
    out = {}
    for r in cur.fetchall():
        r = dict(r)
        ed = set(r.get("editados") or [])
        t = None if "titulo" in ed else _limpio(r.get("titulo_original"))
        d = None if "descripcion" in ed else _limpio(r.get("descripcion_original"))
        if t or d:
            out[r["id"]] = {"titulo": t, "descripcion": d}
    return out


def dueno_comparte(cur, property_id: Any, user_id: Any, w: Optional[str]) -> bool:
    """El link lo mandó el dueño del aviso: firma válida y su celular verificado es el del captador."""
    if not firma_valida(property_id, user_id, w):
        return False
    cur.execute("""
        SELECT 1 FROM chat_users u JOIN propiedades p ON p.id = %s
        WHERE u.id = %s AND u.telefono_verificado
          AND RIGHT(REGEXP_REPLACE(COALESCE(u.telefono,''), '[^0-9]', '', 'g'), 10)
            = RIGHT(REGEXP_REPLACE(COALESCE(p.agente_captador_telefono,''), '[^0-9]', '', 'g'), 10)
    """, (int(property_id), int(user_id)))
    return cur.fetchone() is not None
