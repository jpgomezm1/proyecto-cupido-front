"""
Alarma de la captura de inventario: si dejan de entrar inmuebles de los grupos, avisa.

Entre el 8-ago y el 12-oct-2026 no entró ni un inmueble y nadie se enteró. El worker
llama `revisar()` cada hora: de lunes a sábado, de 8 a. m. a 8 p. m. (Bogotá), si la
última captura tiene más de `CAPTURA_ALERTA_HORAS` (6), manda el error a Sentry y un
correo al buzón de soporte. Repite como mucho cada 12 h mientras siga caída.
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from src.services.db import get_db, scalar

BOGOTA = timezone(timedelta(hours=-5))
_ultimo_aviso: Optional[datetime] = None


def ultima_captura(cur) -> Optional[datetime]:
    # fecha_evento es timestamp sin zona, en UTC.
    v = scalar(cur, "SELECT MAX(fecha_evento) FROM eventos_log WHERE tipo_evento = 'Propiedad_Captada'")
    return v.replace(tzinfo=timezone.utc) if v else None


def revisar(ahora: Optional[datetime] = None) -> Dict[str, Any]:
    global _ultimo_aviso
    ahora = ahora or datetime.now(timezone.utc)
    umbral = float(os.getenv("CAPTURA_ALERTA_HORAS", "6"))
    with get_db() as db:
        ultima = ultima_captura(db.cursor)
    horas = (ahora - ultima).total_seconds() / 3600 if ultima else None
    local = ahora.astimezone(BOGOTA)
    en_horario = local.weekday() < 6 and 8 <= local.hour < 20
    caida = en_horario and (horas is None or horas >= umbral)
    out = {"ultima_captura": ultima.isoformat() if ultima else None,
           "horas": round(horas, 1) if horas is not None else None, "caida": caida}
    if not caida or (_ultimo_aviso and ahora - _ultimo_aviso < timedelta(hours=12)):
        return out
    _ultimo_aviso = ahora
    _avisar(horas, ultima)
    out["avisado"] = True
    return out


def _avisar(horas: Optional[float], ultima: Optional[datetime]) -> None:
    hace = f"{horas:.0f} horas" if horas is not None else "nunca"
    cuando = ultima.astimezone(BOGOTA).strftime("%d-%b %H:%M") if ultima else "—"
    texto = (f"No entra inventario de los grupos hace {hace} (última captura: {cuando}, hora de Bogotá). "
             "Revisa la instancia de UltraMSG (que siga conectada y en los grupos), el webhook y el worker.")
    print(f"[CAPTURA] ALERTA {texto}")
    try:
        import sentry_sdk
        sentry_sdk.capture_message(f"Captura detenida: {hace} sin inmuebles", level="error")
    except Exception:  # noqa: BLE001
        pass
    try:
        from src.services import correo_service as cs
        cs.enviar(cs.buzon_soporte(), f"Fynder: la captura lleva {hace} sin inmuebles",
                  f"<p>{texto}</p>", texto, "alerta_captura", esperar=True)
    except Exception as e:  # noqa: BLE001
        print(f"[CAPTURA] No pude mandar el correo: {e}")


# ── ¿La instancia de WhatsApp sigue conectada? ───────────────────────────────
# 6 al 10-nov-2026: UltraMSG estuvo desconectado tres días y solo se supo por la falta de capturas
# (alarma de 6 h) y porque a los agentes no les llegaba el código. Ahora se le pregunta su estado.
_ultimo_aviso_wa: Optional[datetime] = None


def revisar_whatsapp(ahora: Optional[datetime] = None) -> Dict[str, Any]:
    """Si la instancia está desconectada avisa por correo y a Sentry, como mucho cada 6 h."""
    global _ultimo_aviso_wa
    from src.services.whatsapp_sender import instancia_conectada
    ahora = ahora or datetime.now(timezone.utc)
    conectada = instancia_conectada(forzar=True)
    if conectada:
        _ultimo_aviso_wa = None          # se reconectó: el próximo corte avisa de inmediato
        return {"conectada": True}
    if _ultimo_aviso_wa and ahora - _ultimo_aviso_wa < timedelta(hours=6):
        return {"conectada": False}
    _ultimo_aviso_wa = ahora
    texto = ("La instancia de WhatsApp (UltraMSG) está DESCONECTADA: no entran los grupos y no salen mensajes "
             "(códigos de verificación, presentaciones, alertas). Entra a UltraMSG, revisa el pago y escanea el QR "
             "con el celular de Fynder. Mientras tanto los códigos salen por SMS si está configurado.")
    print(f"[WHATSAPP] ALERTA {texto}")
    try:
        import sentry_sdk
        sentry_sdk.capture_message("UltraMSG desconectado", level="error")
    except Exception:  # noqa: BLE001
        pass
    try:
        from src.services import correo_service as cs
        cs.enviar(cs.buzon_soporte(), "Fynder: WhatsApp desconectado", f"<p>{texto}</p>", texto, "alerta_whatsapp", esperar=True)
    except Exception as e:  # noqa: BLE001
        print(f"[WHATSAPP] no se pudo avisar por correo: {e}")
    return {"conectada": False, "avisado": True}


# ── Qué pasa con cada link de los grupos de oferta ───────────────────────────
# 15-nov-2026: los inmuebles nuevos por semana bajaron de ~1.000 (12-oct) a ~330 (9-nov) y no se
# sabía si los grupos se saturaron (repiten lo que ya está) o si se pierden links. Cada link que
# llega a un grupo de oferta queda en eventos_log (tipo 'Link_Grupo') con su resultado:
#   nueva · repetida · repetida_inactiva (ya estaba y hoy figura dada de baja) · fallo (el portal
#   no devolvió datos) · no_soportado (portal que no leemos) · no_texto (foto/video con link en el
#   texto: hoy no se capta) · link_extra (2.º link en adelante del mismo mensaje: hoy no se capta).
# `embudo()` lo resume; `scripts/embudo_captura.py` lo imprime por semana.
TIPO_LINK = "Link_Grupo"
_URL = re.compile(r"https?://[^\s]+|(?:wasi\.co|lobbieapp\.com|tu360inmobiliario-pulppo\.com)/[^\s]*", re.I)
_PORTALES = ("wasi.co", "lobbieapp.com", "tu360inmobiliario-pulppo.com", "inmo.co", "crmred.co",
             "redinmobiliariamls.com", "xposureapp.com")
_MEDIA = ("ultramsg", "whatsapp.net", "whatsapp.com", "wa.me")


def _dominio(url: str) -> str:
    if not url.lower().startswith("http"):
        url = "https://" + url
    try:
        d = (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    return d[4:] if d.startswith("www.") else d


def dominios(texto: Optional[str]) -> list:
    """Dominios de los links del texto, sin repetir y sin los de WhatsApp/UltraMSG (la foto misma)."""
    out = []
    for u in _URL.findall(texto or ""):
        d = _dominio(u)
        if d and not any(m in d for m in _MEDIA) and d not in out:
            out.append(d)
    return out


def urls(texto: Optional[str]) -> list:
    """Links del texto (sin los de WhatsApp/UltraMSG), sin repetir y cortos."""
    out = []
    for u in _URL.findall(texto or ""):
        d = _dominio(u)
        if d and not any(m in d for m in _MEDIA) and u[:300] not in out:
            out.append(u[:300])
    return out


def links_de_portal(texto: Optional[str]) -> list:
    """Links de Wasi, Lobbie o Pulppo del texto, en orden y sin repetir."""
    out = []
    for u in _URL.findall(texto or ""):
        d = _dominio(u)
        if any(d == p or d.endswith("." + p) for p in _PORTALES) and u not in out:
            out.append(u)
    return out


def registrar_link(resultado: str, grupo_id: Optional[str] = None, agente: Optional[str] = None,
                   propiedad_id: Optional[int] = None, datos: Optional[Dict[str, Any]] = None,
                   error: Optional[str] = None) -> None:
    """Deja el resultado de un link en eventos_log. Nunca tumba la captura."""
    try:
        with get_db() as db:
            db.cursor.execute(
                """INSERT INTO eventos_log (tipo_evento, resultado, grupo_origen, agente_telefono,
                                            propiedad_id, datos_evento, mensaje_error)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (TIPO_LINK, resultado[:50], (grupo_id or None) and grupo_id[:100],
                 (agente or None) and agente[:20], propiedad_id,
                 json.dumps(datos, ensure_ascii=False) if datos else None, (error or None) and error[:500]))
            db.conn.commit()
    except Exception as e:  # noqa: BLE001
        print(f"[CAPTURA] no pude registrar el link ({resultado}): {e}")


def resultado_de(propiedad_id: Optional[int]) -> str:
    """nueva / repetida / repetida_inactiva según la fila que dejó el upsert (ON CONFLICT no toca
    fecha_creacion ni activa). Se llama justo después de guardar: creada hace < 10 min = nueva."""
    if not propiedad_id:
        return "fallo"
    try:
        with get_db() as db:
            db.cursor.execute(
                "SELECT fecha_creacion >= LOCALTIMESTAMP - interval '10 minutes' AS nueva, activa "
                "FROM propiedades WHERE id = %s", (propiedad_id,))
            r = db.cursor.fetchone()
    except Exception as e:  # noqa: BLE001
        print(f"[CAPTURA] no pude clasificar {propiedad_id}: {e}")
        return "repetida"
    if not r:
        return "fallo"
    if r["nueva"]:
        return "nueva"
    return "repetida" if r["activa"] else "repetida_inactiva"


def registrar_captura(result: Optional[Dict[str, Any]], fuente: str, url: str,
                      grupo_id: Optional[str], agente: Optional[str]) -> None:
    """Resultado de procesar un link de portal (lo llaman el worker y el camino síncrono)."""
    datos = {"fuente": fuente, "dominio": _dominio(url or "")}
    if result and result.get("success"):
        pid = result.get("propiedad_id")
        registrar_link(resultado_de(pid), grupo_id, agente, pid, datos)
    else:
        err = (result or {}).get("error") or "Sin resultado"
        registrar_link("fallo", grupo_id, agente, None, {**datos, "url": (url or "")[:300]}, err)


def embudo(dias: int = 7) -> Dict[str, Any]:
    """Cuántos links llegaron en los últimos `dias` y qué pasó con cada uno, en total y por grupo."""
    with get_db() as db:
        c = db.cursor
        c.execute("""SELECT resultado, COUNT(*) n FROM eventos_log
                     WHERE tipo_evento = %s AND fecha_evento >= LOCALTIMESTAMP - make_interval(days => %s)
                     GROUP BY 1 ORDER BY 2 DESC""", (TIPO_LINK, dias))
        total = {r["resultado"]: r["n"] for r in c.fetchall()}
        c.execute("""SELECT COALESCE(g.nombre, e.grupo_origen) grupo, e.resultado, COUNT(*) n
                     FROM eventos_log e LEFT JOIN grupos_whatsapp g ON g.grupo_id = e.grupo_origen
                     WHERE e.tipo_evento = %s AND e.fecha_evento >= LOCALTIMESTAMP - make_interval(days => %s)
                     GROUP BY 1, 2""", (TIPO_LINK, dias))
        grupos: Dict[str, Dict[str, int]] = {}
        for r in c.fetchall():
            grupos.setdefault(r["grupo"] or "?", {})[r["resultado"]] = r["n"]
        c.execute("""SELECT d.dom, COUNT(*) n FROM eventos_log e,
                       LATERAL jsonb_array_elements_text(COALESCE(e.datos_evento->'dominios', '[]'::jsonb)) d(dom)
                     WHERE e.tipo_evento = %s AND e.resultado IN ('no_soportado', 'no_texto')
                       AND e.fecha_evento >= LOCALTIMESTAMP - make_interval(days => %s)
                     GROUP BY 1 ORDER BY 2 DESC LIMIT 15""", (TIPO_LINK, dias))
        portales = {r["dom"]: r["n"] for r in c.fetchall()}
    return {"dias": dias, "total": total, "por_grupo": grupos, "portales_no_leidos": portales}
