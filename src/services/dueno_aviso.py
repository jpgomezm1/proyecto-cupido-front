"""
¿De quién es un aviso de Wasi que llegó por un grupo de WhatsApp?

Los agentes reenvían a los grupos avisos de sus colegas todo el tiempo. Hasta el 10-nov-2026
el dueño (Mis inmuebles) y el contacto que se entrega con la llave eran siempre quien mandó el
mensaje: a Saby le salió una colega que no tenía el inmueble y a Luz le aparecieron como suyos
avisos de otros. Ahora manda el asesor que publica la ficha en Wasi (la página trae un solo
número, el suyo). Quien lo reenvió queda en `contacto_responsable` y en el mensaje original.

Excepción: si el asesor de Wasi es el mismo agente con otro número (p. ej. «Luis Jorge Toro –
TORO Propiedad Raíz»), se respeta a quien lo mandó. Solo Wasi: en Tu360/Pulppo el teléfono
del portal es el de la inmobiliaria, no el del asesor.
"""
import re
import unicodedata
from typing import Iterable, Optional

# Palabras del oficio o de la empresa: no identifican a nadie.
_GENERICAS = {
    "propiedad", "propiedades", "raiz", "raices", "bienes", "inmobiliaria", "inmobiliario", "inmobiliarios",
    "asesor", "asesora", "agente", "broker", "realtor", "finca", "proyectos", "proyecto", "grupo",
    "consultores", "servicios", "negocios", "inversiones", "colombia", "medellin", "nombre", "telefono",
    "movil", "mostrar", "numero", "fijo", "celular", "whatsapp", "venta", "ventas", "arrendamientos",
    "arriendos", "usados", "nuevos", "finca", "raiz",
}


def tel10(tel: Optional[str]) -> str:
    return re.sub(r"\D", "", tel or "")[-10:]


def _celular(t: str) -> bool:
    return len(t) == 10 and t.startswith("3")


def _tokens(texto: Optional[str]) -> set:
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return {w for w in re.findall(r"[a-zñ]{4,}", t) if w not in _GENERICAS}


def _segmentos(texto: Optional[str]) -> list:
    """«Luis Jorge Toro J - TORO Propiedad Raíz» → la persona y la marca por separado."""
    limpio = re.sub(r"(?i)tel[eé]fono.*", "", texto or "", flags=re.S).replace("Nombre:", " ")
    return [t for t in (_tokens(p) for p in re.split(r"\s[-|·/]\s|\n|,", limpio)) if t]


def misma_persona(nombres_del_que_envia: Iterable[Optional[str]], asesor: Optional[str],
                  inmobiliaria: Optional[str] = None) -> bool:
    """El asesor de la ficha es quien lo mandó con otro número: coinciden nombre y apellido
    («Gloria Arbelaez» = «Gloria Arbeláez»), o toda la marca («Propiedades Carva»). Un solo
    apellido en común no basta («Camila Uribe Vanegas» ≠ «Liliana Vanegas»)."""
    suyos = set().union(*[_tokens(n) for n in nombres_del_que_envia if n] or [set()])
    if not suyos:
        return False
    for seg in _segmentos(asesor) + _segmentos(inmobiliaria):
        if len(suyos & seg) >= min(2, len(seg)):
            return True
    return False


def dueno_por_portal(quien_envia: Optional[str], tel_portal: Optional[str], asesor: Optional[str] = None,
                     inmobiliaria: Optional[str] = None, nombres_del_que_envia: Iterable[Optional[str]] = ()) -> Optional[str]:
    """Teléfono (+57…) del dueño del aviso. None = se queda quien lo envió."""
    envia, portal = tel10(quien_envia), tel10(tel_portal)
    if not _celular(portal) or portal == envia:
        return None
    if misma_persona(nombres_del_que_envia, asesor, inmobiliaria):
        return None
    return "+57" + portal


def nombres_de(cur, tel: Optional[str]) -> list:
    """Cómo se llama quien tiene ese número en Fynder (cuenta y marca) y en los grupos."""
    t = tel10(tel)
    if not t:
        return []
    cur.execute("""
        SELECT nombre, marca_nombre AS otro FROM chat_users
         WHERE RIGHT(REGEXP_REPLACE(COALESCE(telefono,''), '[^0-9]', '', 'g'), 10) = %s
        UNION ALL
        SELECT nombre, NULL FROM agentes
         WHERE RIGHT(REGEXP_REPLACE(COALESCE(telefono,''), '[^0-9]', '', 'g'), 10) = %s
    """, (t, t))
    out = []
    for r in cur.fetchall() or []:
        r = dict(r) if not isinstance(r, dict) else r
        out += [r.get("nombre"), r.get("otro")]
    return [n for n in out if n]
