"""
Correos transaccionales de Fynder para el agente (Resend), con la marca.

Momentos:
  - bienvenida            al crear la cuenta en la web
  - pago_aprobado         el plan quedó activo (comprobante con llaves y vencimiento)
  - pago_rechazado        el pago no pasó (no se cobró nada; reintentar)
  - plan_por_vencer       3 días antes del fin del periodo (job diario del worker)
  - plan_vencido          al entrar en los días de gracia (job diario del worker)
  - cuenta_eliminada      confirmación de que la cuenta se cerró
  - soporte_recibido      al agente: recibimos tu mensaje
  - soporte_nuevo         al equipo: llegó un mensaje de soporte
  - activación (job del worker, una vez por agente):
      act_verifica          ~1 día después de registrarse sin verificar el celular
      act_primera_busqueda  verificado hace 2+ días y aún no ha buscado nada
      act_llaves_esperando  busca pero en 5+ días no ha abierto ningún contacto
      act_sin_llaves        gastó sus llaves y no tiene plan

Diseño: HTML de tablas con estilos en línea (Gmail, Outlook, Apple Mail), sin
WebP (los íconos van en PNG en {FRONTEND}/email/). Cada correo trae su versión
en texto plano.

El envío nunca rompe el flujo que lo dispara: corre en un hilo aparte y, si
Resend falla o no hay llave, solo queda en el log. Los correos programados se
registran en `correos_enviados` para no repetirse.

Config (env): RESEND_API_KEY, FYNDER_EMAIL_FROM (remitente; por defecto el
dominio verificado de irrelevant), FYNDER_SOPORTE_EMAIL (buzón del equipo),
FYNDER_FRONTEND_URL.
"""

import html
import os
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import resend

from src.services.db import get_db, fetch_all

TINTA = "#0B100E"
MENTA = "#2AE38C"
MENTA_CLARA = "#5DFAAB"
CORAL = "#FF7A59"
ORO = "#F5B820"
FONDO = "#F4F3EE"
TEXTO = "#1A1A1A"
SUAVE = "#6B6B6B"
FUENTE = "'Poppins','Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif"

ICONO_PLAN = {"basico": "visita", "medio": "negocio", "pro": "cierre", "fundador": "cierre"}
METODO = {"CARD": "Tarjeta", "PSE": "PSE", "NEQUI": "Nequi", "BANCOLOMBIA_TRANSFER": "Bancolombia",
          "BANCOLOMBIA_QR": "QR Bancolombia", "DAVIPLATA": "Daviplata"}
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]


# ---------------------------------------------------------------------------
# Config y utilidades
# ---------------------------------------------------------------------------

def _frontend() -> str:
    return os.getenv("FYNDER_FRONTEND_URL", "https://getfynder.com").rstrip("/")


def _dominios_relleno() -> set:
    """Dominios de las cuentas precargadas (correos inventados): nunca se les escribe."""
    return {d.strip().lower() for d in os.getenv("CORREO_DOMINIOS_RELLENO", "fynder.co,fynder.com").split(",") if d.strip()}


def destinatario_real(email: Optional[str]) -> bool:
    email = (email or "").strip().lower()
    if "@" not in email or email.endswith(".invalid"):
        return False
    return email.rsplit("@", 1)[1] not in _dominios_relleno()


def _remitente() -> str:
    return os.getenv("FYNDER_EMAIL_FROM", "Fynder <hola@updates.stayirrelevant.com>")


def buzon_soporte() -> str:
    return os.getenv("FYNDER_SOPORTE_EMAIL", "jpgomez@stayirrelevant.com")


def _img(nombre: str) -> str:
    return f"{_frontend()}/email/{nombre}.png"


def _e(texto: Any) -> str:
    return html.escape(str(texto if texto is not None else ""))


def _primer_nombre(nombre: Optional[str]) -> str:
    return (nombre or "").strip().split(" ")[0] or "agente"


def _pesos(n: Any) -> str:
    try:
        return "$" + f"{int(n):,}".replace(",", ".")
    except (TypeError, ValueError):
        return "—"


def _fecha(valor: Any) -> str:
    if not valor:
        return "—"
    if isinstance(valor, str):
        try:
            valor = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        except ValueError:
            return valor
    return f"{valor.day} de {MESES[valor.month - 1]} de {valor.year}"


def _llaves(n: Any) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "llaves"
    return f"{n} {'llave' if n == 1 else 'llaves'}"


# ---------------------------------------------------------------------------
# Plantilla
# ---------------------------------------------------------------------------

def _boton(texto: str, url: str, fondo: str = MENTA, color: str = TINTA) -> str:
    return f"""
<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 auto;">
  <tr><td align="center" bgcolor="{fondo}" style="border-radius:12px;">
    <a href="{_e(url)}" target="_blank" style="display:inline-block;padding:14px 26px;font-family:{FUENTE};font-size:15px;font-weight:600;color:{color};text-decoration:none;border-radius:12px;">{_e(texto)}</a>
  </td></tr>
</table>"""


def _filas(datos: List[Tuple[str, str]]) -> str:
    """Tabla clave → valor (comprobantes, detalles)."""
    filas = "".join(f"""
    <tr>
      <td style="padding:10px 0;border-bottom:1px solid #EEECE6;font-family:{FUENTE};font-size:14px;color:{SUAVE};">{_e(k)}</td>
      <td align="right" style="padding:10px 0;border-bottom:1px solid #EEECE6;font-family:{FUENTE};font-size:14px;font-weight:600;color:{TEXTO};">{v}</td>
    </tr>""" for k, v in datos)
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{filas}</table>'


def _pasos(items: List[Tuple[str, str, str]]) -> str:
    """Lista con ícono: (imagen, título, texto)."""
    filas = "".join(f"""
    <tr>
      <td width="52" valign="top" style="padding:10px 14px 10px 0;"><img src="{_img(img)}" width="44" height="44" alt="" style="display:block;border:0;" /></td>
      <td valign="top" style="padding:10px 0;font-family:{FUENTE};">
        <div style="font-size:15px;font-weight:600;color:{TEXTO};">{_e(t)}</div>
        <div style="font-size:14px;line-height:1.5;color:{SUAVE};margin-top:2px;">{_e(d)}</div>
      </td>
    </tr>""" for img, t, d in items)
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{filas}</table>'


def _parrafo(texto_html: str) -> str:
    return f'<p style="margin:0 0 14px;font-family:{FUENTE};font-size:15px;line-height:1.6;color:{TEXTO};">{texto_html}</p>'


def _layout(*, preheader: str, icono: str, eyebrow: str, titulo: str, intro: str,
            cuerpo: str = "", cta: Optional[Tuple[str, str]] = None, acento: str = MENTA_CLARA) -> str:
    """Correo completo: logo, héroe en tinta con el ícono, cuerpo blanco y pie."""
    boton = f'<div style="padding:8px 0 4px;">{_boton(*cta)}</div>' if cta else ""
    return f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light">
<title>{_e(titulo)}</title>
<link href="https://fonts.googleapis.com/css2?family=Poppins:wght@500;600&family=Inter:wght@400;600&display=swap" rel="stylesheet">
</head>
<body style="margin:0;padding:0;background:{FONDO};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{_e(preheader)}&#847;&zwnj;&nbsp;&#847;&zwnj;&nbsp;</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{FONDO}">
<tr><td align="center" style="padding:28px 12px;">
  <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:600px;">
    <tr><td style="padding:0 6px 18px;"><img src="{_img('logo-negro')}" height="22" alt="Fynder" style="display:block;border:0;height:22px;width:auto;" /></td></tr>
    <tr><td bgcolor="{TINTA}" style="border-radius:24px 24px 0 0;padding:36px 32px 30px;background:{TINTA};background-image:radial-gradient(circle at 50% 0%,rgba(93,250,171,0.22),rgba(11,16,14,0) 60%);" align="center">
      <img src="{_img(icono)}" width="96" height="96" alt="" style="display:block;border:0;margin:0 auto 18px;" />
      <div style="font-family:{FUENTE};font-size:11px;font-weight:600;letter-spacing:2px;text-transform:uppercase;color:{acento};">{_e(eyebrow)}</div>
      <h1 style="margin:10px 0 0;font-family:{FUENTE};font-size:28px;line-height:1.15;font-weight:600;color:#FFFFFF;">{_e(titulo)}</h1>
      <p style="margin:12px auto 0;max-width:440px;font-family:{FUENTE};font-size:15px;line-height:1.6;color:#B9C2BD;">{intro}</p>
    </td></tr>
    <tr><td bgcolor="#FFFFFF" style="border-radius:0 0 24px 24px;padding:28px 32px 32px;">
      {cuerpo}
      {boton}
    </td></tr>
    <tr><td align="center" style="padding:22px 16px 0;font-family:{FUENTE};font-size:12px;line-height:1.6;color:{SUAVE};">
      ¿Dudas? Responde este correo o escríbenos desde <a href="{_frontend()}/app/cuenta/ayuda" style="color:{TEXTO};">Ayuda</a>.<br>
      Fynder · Medellín, Colombia · <a href="{_frontend()}/terminos" style="color:{SUAVE};">Términos y datos</a><br>
      <span style="color:#A3A3A3;">Recibes este correo porque tienes una cuenta en Fynder.</span>
    </td></tr>
  </table>
</td></tr></table>
</body></html>"""


# ---------------------------------------------------------------------------
# Envío
# ---------------------------------------------------------------------------

def _enviar_ya(para: str, asunto: str, html_: str, texto: str, etiqueta: str,
               responder_a: Optional[str] = None) -> bool:
    resend.api_key = resend.api_key or os.getenv("RESEND_API_KEY", "")
    if not resend.api_key or not destinatario_real(para):
        print(f"[CORREO] Omitido {etiqueta}: sin RESEND_API_KEY o sin destinatario real")
        return False
    try:
        params: Dict[str, Any] = {"from": _remitente(), "to": [para], "subject": asunto, "html": html_,
                                  "text": texto, "reply_to": responder_a or buzon_soporte(),
                                  "tags": [{"name": "tipo", "value": etiqueta}]}
        resend.Emails.send(params)
        print(f"[CORREO] {etiqueta} enviado")
        return True
    except Exception as e:  # noqa: BLE001 — un correo nunca rompe el flujo
        print(f"[CORREO] Error enviando {etiqueta}: {e}")
        return False


def enviar(para: str, asunto: str, html_: str, texto: str, etiqueta: str,
           responder_a: Optional[str] = None, esperar: bool = False) -> None:
    """Envía en segundo plano (o en línea con `esperar`, para jobs y pruebas)."""
    if esperar:
        _enviar_ya(para, asunto, html_, texto, etiqueta, responder_a)
        return
    threading.Thread(target=_enviar_ya, args=(para, asunto, html_, texto, etiqueta, responder_a),
                     daemon=True).start()


# ---------------------------------------------------------------------------
# Correos
# ---------------------------------------------------------------------------

def bienvenida(nombre: str, email: str, **kw) -> None:
    n = _primer_nombre(nombre)
    cuerpo = _parrafo(f"Hola {_e(n)}, ya tienes tu cuenta. Fynder cruza lo que capta y lo que busca la red de "
                      "agentes y te muestra el negocio que encaja: el comprador para tu inmueble y el inmueble para tu cliente.") + \
        _pasos([
            ("verificado", "1. Verifica tu celular", "Te llega un código por WhatsApp y recibes 2 llaves de prueba para abrir contactos."),
            ("findy-busca", "2. Pregúntale a Findy", "Escribe lo que busca tu cliente, como se lo dirías a un colega."),
            ("llave", "3. Abre el contacto con una llave", "Hablas directo con quien tiene el inmueble o el cliente."),
        ])
    html_ = _layout(preheader="Tu cuenta está lista. Verifica tu celular y estrena 2 llaves.",
                    icono="findy-saludo", eyebrow="Bienvenido a Fynder", titulo=f"¡Hola, {n}! Ya eres parte de la red",
                    intro="El negocio que buscas ya existe. Encuéntralo antes que los demás.",
                    cuerpo=cuerpo, cta=("Entrar a Fynder", f"{_frontend()}/app/bienvenida"))
    texto = (f"¡Hola, {n}! Tu cuenta de Fynder está lista.\n\n"
             "1. Verifica tu celular y recibe 2 llaves de prueba.\n2. Pregúntale a Findy lo que busca tu cliente.\n"
             f"3. Abre el contacto con una llave.\n\nEntra: {_frontend()}/app/bienvenida")
    enviar(email, f"Bienvenido a Fynder, {n} 🔑", html_, texto, "bienvenida", **kw)


def avisos_registro() -> List[str]:
    """A quién le llega el aviso de cada cuenta nueva (FYNDER_AVISO_REGISTRO, separados por coma)."""
    v = os.getenv("FYNDER_AVISO_REGISTRO", "jpgomez@stayirrelevant.com,hdrios321@gmail.com")
    return [x.strip() for x in v.split(",") if x.strip()]


def aviso_nuevo_registro(user_id: int, nombre: str, email: str, telefono: Optional[str], via: str,
                         desde: Optional[str] = None, verificado: bool = False, **kw) -> None:
    """Aviso interno (a los socios) de que alguien creó su cuenta. Nunca rompe el registro."""
    try:
        from src.services.db import get_db, scalar
        with get_db() as db:
            total = scalar(db.cursor, "SELECT COUNT(*) FROM chat_users WHERE activo") or 0
            hoy = scalar(db.cursor, "SELECT COUNT(*) FROM chat_users WHERE fecha_creacion >= "
                                    "(NOW() AT TIME ZONE 'America/Bogota')::date") or 0
    except Exception:  # noqa: BLE001
        total = hoy = None
    n = (nombre or "").strip() or "Sin nombre"
    cel = telefono or "—"
    datos = [("Nombre", _e(n)), ("Correo", _e(email)), ("Celular", _e(cel) + (" ✓ verificado" if verificado else "")),
             ("Cómo llegó", _e(via + (f" · {desde}" if desde and desde not in via else ""))),
             ("Cuenta", f"#{user_id}")]
    if total is not None:
        datos.append(("Agentes en Fynder", f"{total:,}".replace(",", ".") + (f" · {hoy} hoy" if hoy else "")))
    html_ = _layout(preheader=f"{n} acaba de crear su cuenta ({via}).", icono="findy-saludo",
                    eyebrow="Nuevo registro", titulo=f"{_e(n)} se registró en Fynder",
                    intro="Alguien nuevo entró a la red. Estos son sus datos.",
                    cuerpo=_filas(datos), cta=("Ver agentes", f"{_frontend()}/admin/agentes"))
    texto = (f"{n} se registró en Fynder.\n\nCorreo: {email}\nCelular: {cel}"
             f"{' (verificado)' if verificado else ''}\nCómo llegó: {via}"
             f"{f' · {desde}' if desde and desde not in via else ''}\nCuenta: #{user_id}"
             + (f"\nAgentes en Fynder: {total}" if total is not None else "")
             + f"\n\n{_frontend()}/admin/agentes")
    for para in avisos_registro():
        enviar(para, f"🆕 Nuevo registro: {n}", html_, texto, "aviso_registro", **kw)


def pago_aprobado(nombre: str, email: str, pago: Dict[str, Any], **kw) -> None:
    if pago.get("tipo") == "paquete":
        return llave_comprada(nombre, email, pago, **kw)
    if pago.get("tipo") == "fotos":
        return fotos_compradas(nombre, email, pago, **kw)
    if pago.get("tipo") == "complemento":
        return complemento_activo(nombre, email, pago, **kw)
    n = _primer_nombre(nombre)
    plan = pago.get("plan_nombre") or "tu plan"
    llaves = _llaves(pago.get("llaves"))
    cuerpo = _parrafo(f"{_e(n)}, recibimos tu pago y tu plan <b>{_e(plan)}</b> ya está activo. "
                      f"Tienes <b>{_e(llaves)}</b> para abrir contactos hasta el <b>{_e(_fecha(pago.get('vence')))}</b>.") + \
        f'<div style="margin:18px 0 22px;padding:18px 20px;border:1px dashed #DAD7CE;border-radius:16px;">' \
        f'<div style="font-family:{FUENTE};font-size:11px;font-weight:600;letter-spacing:2px;text-transform:uppercase;color:{SUAVE};margin-bottom:6px;">Comprobante</div>' + \
        _filas([("Plan", f"{_e(plan)} · {_e(llaves)}"), ("Valor", _e(_pesos(pago.get("monto_cop")))),
                ("Medio de pago", _e(METODO.get(pago.get("metodo") or "", pago.get("metodo") or "—"))),
                ("Fecha", _e(_fecha(pago.get("creado")))), ("Activo hasta", _e(_fecha(pago.get("vence")))),
                ("Referencia", f'<span style="font-family:monospace;font-size:13px;">{_e(pago.get("referencia"))}</span>')]) + \
        "</div>" + _parrafo('<span style="color:#6B6B6B;font-size:13px;">Procesado por Wompi (Bancolombia). '
                            "Fynder no ve ni guarda los datos de tu tarjeta.</span>")
    html_ = _layout(preheader=f"Tu plan {plan} está activo: {llaves} para abrir contactos.",
                    icono=ICONO_PLAN.get(pago.get("plan") or "", "llave"), eyebrow="Pago aprobado",
                    titulo=f"Tu plan {plan} está activo", intro=f"Tienes {_e(llaves)} listas para usar.",
                    cuerpo=cuerpo, cta=("Usar mis llaves", f"{_frontend()}/app/mercado"))
    texto = (f"{n}, tu plan {plan} está activo: {llaves} hasta el {_fecha(pago.get('vence'))}.\n"
             f"Valor: {_pesos(pago.get('monto_cop'))} · Ref. {pago.get('referencia')}\n\n{_frontend()}/app/mercado")
    enviar(email, f"✅ Tu plan {plan} está activo", html_, texto, "pago_aprobado", **kw)


def pieza_vista(nombre: str, email: str, titulo: str, vistas: int, **kw) -> None:
    """Quién vio tu link: el cliente acaba de abrir lo que el agente le mandó."""
    n = _primer_nombre(nombre)
    veces = "por primera vez" if vistas <= 1 else f"(ya van {vistas} veces)"
    cuerpo = _parrafo(f"{_e(n)}, tu cliente acaba de abrir <b>{_e(titulo)}</b> {_e(veces)}. "
                      "Es el mejor momento para escribirle: todavía lo tiene en la cabeza.")
    html_ = _layout(preheader=f"Tu cliente abrió {titulo}.", icono="findy-saludo", eyebrow="Quién vio tu link",
                    titulo="Tu cliente lo está mirando", intro="Escríbele hoy.", cuerpo=cuerpo,
                    cta=("Ver mis links", f"{_frontend()}/app/clientes/contactos#links"))
    texto = f"{n}, tu cliente acaba de abrir {titulo} {veces}. Escríbele hoy."
    enviar(email, f"👀 Tu cliente abrió {titulo}", html_, texto, "pieza_vista", **kw)


def presentacion_pedida(nombre: str, email: str, **kw) -> None:
    """Findy Conecta: otro agente quiere que lo presentemos (tiene un comprador o un inmueble para ti)."""
    n = _primer_nombre(nombre)
    url = f"{_frontend()}/app/clientes/encargos#presentaciones"
    cuerpo = _parrafo(f"{_e(n)}, un agente de Fynder encontró algo que encaja con lo tuyo y quiere que los presentemos. "
                      "Mira de qué se trata y decide: si aceptas, cada uno recibe el contacto del otro. A ti no te cuesta nada.") + \
        _parrafo('<span style="color:#6B6B6B;font-size:13px;">Tienes 7 días para responder. Si no te interesa, recházala y listo.</span>')
    html_ = _layout(preheader="Un agente quiere hacer negocio contigo.", icono="negocio", eyebrow="Findy Conecta",
                    titulo="Un agente quiere conectar contigo", intro="Tiene algo que encaja con tu inmueble o tu cliente.",
                    cuerpo=cuerpo, cta=("Ver la presentación", url))
    texto = f"{n}, un agente de Fynder quiere que los presentemos. Míralo y decide: {url}"
    enviar(email, f"{n}, un agente quiere hacer negocio contigo", html_, texto, "presentacion_pedida", **kw)


def presentacion_aceptada(nombre: str, email: str, **kw) -> None:
    n = _primer_nombre(nombre)
    url = f"{_frontend()}/app/clientes/encargos#presentaciones"
    cuerpo = _parrafo(f"{_e(n)}, el otro agente aceptó la presentación. Ya tienes su contacto en Fynder (usaste 1 llave) "
                      "y él tiene el tuyo. ¡Escríbele hoy!")
    html_ = _layout(preheader="Ya tienes su contacto.", icono="findy-celebra", eyebrow="Findy Conecta",
                    titulo="¡Aceptaron tu presentación!", intro="Ya pueden hablar directo.",
                    cuerpo=cuerpo, cta=("Ver su contacto", url))
    texto = f"{n}, aceptaron tu presentación. Ya tienes su contacto: {url}"
    enviar(email, "✅ Aceptaron tu presentación", html_, texto, "presentacion_aceptada", **kw)


def complemento_activo(nombre: str, email: str, pago: Dict[str, Any], **kw) -> None:
    """Complemento mensual (Findy trabaja por ti / Tu marca): 30 días que se suman al plan."""
    n = _primer_nombre(nombre)
    comp = pago.get("plan_nombre") or "tu complemento"
    cuerpo = _parrafo(f"{_e(n)}, recibimos tu pago: <b>{_e(comp)}</b> ya está activo por 30 días, sumado a tu plan.") + \
        f'<div style="margin:18px 0 22px;padding:18px 20px;border:1px dashed #DAD7CE;border-radius:16px;">' + \
        _filas([("Complemento", _e(comp)), ("Valor", _e(_pesos(pago.get("monto_cop")))),
                ("Medio de pago", _e(METODO.get(pago.get("metodo") or "", pago.get("metodo") or "—"))),
                ("Fecha", _e(_fecha(pago.get("creado")))),
                ("Referencia", f'<span style="font-family:monospace;font-size:13px;">{_e(pago.get("referencia"))}</span>')]) + \
        "</div>" + _parrafo('<span style="color:#6B6B6B;font-size:13px;">No se renueva solo: cada mes decides si sigues.</span>')
    html_ = _layout(preheader=f"{comp} está activo por 30 días.", icono="findy-celebra", eyebrow="Pago aprobado",
                    titulo=f"{comp} está activo", intro="Ya lo tienes en tu cuenta.",
                    cuerpo=cuerpo, cta=("Ir a Fynder", f"{_frontend()}/app"))
    texto = f"{n}, {comp} está activo por 30 días. Valor: {_pesos(pago.get('monto_cop'))} · Ref. {pago.get('referencia')}"
    enviar(email, f"✅ {comp} está activo", html_, texto, "pago_aprobado", **kw)


def fotos_compradas(nombre: str, email: str, pago: Dict[str, Any], **kw) -> None:
    """Paquete de fotos con IA: se suman al cupo y no vencen."""
    n = _primer_nombre(nombre)
    fotos = f"{pago.get('fotos') or ''} fotos con IA".strip()
    comprobante = (
        f'<div style="margin:18px 0 22px;padding:18px 20px;border:1px dashed #DAD7CE;border-radius:16px;">'
        f'<div style="font-family:{FUENTE};font-size:11px;font-weight:600;letter-spacing:2px;text-transform:uppercase;'
        f'color:{SUAVE};margin-bottom:6px;">Comprobante</div>'
        + _filas([("Compra", _e(fotos)), ("Valor", _e(_pesos(pago.get("monto_cop")))),
                  ("Medio de pago", _e(METODO.get(pago.get("metodo") or "", pago.get("metodo") or "—"))),
                  ("Fecha", _e(_fecha(pago.get("creado")))),
                  ("Referencia", f'<span style="font-family:monospace;font-size:13px;">{_e(pago.get("referencia"))}</span>')])
        + "</div>"
    )
    cuerpo = (
        _parrafo(f"{_e(n)}, recibimos tu pago: <b>{_e(fotos)}</b> más para dejar las fotos de tus inmuebles "
                 "como de fotógrafo profesional. Se usan después del cupo de tu plan y no vencen.")
        + comprobante
        + _parrafo('<span style="color:#6B6B6B;font-size:13px;">Procesado por Wompi (Bancolombia). '
                   "Fynder no ve ni guarda los datos de tu tarjeta.</span>")
    )
    html_ = _layout(preheader=f"{fotos} más en tu cupo. No vencen.", icono="findy-celebra", eyebrow="Pago aprobado",
                    titulo="Tus fotos con IA están listas", intro=f"Tienes {_e(fotos)} más.",
                    cuerpo=cuerpo, cta=("Mejorar mis fotos", f"{_frontend()}/app/inmuebles"))
    texto = (f"{n}, tu compra está lista: {fotos} más (no vencen).\n"
             f"Valor: {_pesos(pago.get('monto_cop'))} · Ref. {pago.get('referencia')}\n\n{_frontend()}/app/inmuebles")
    enviar(email, "✅ Tus fotos con IA están listas", html_, texto, "pago_aprobado", **kw)


def llave_comprada(nombre: str, email: str, pago: Dict[str, Any], **kw) -> None:
    """Compra de llaves sueltas: se suman al saldo y no vencen."""
    n = _primer_nombre(nombre)
    llaves = _llaves(pago.get("llaves"))
    comprobante = (
        f'<div style="margin:18px 0 22px;padding:18px 20px;border:1px dashed #DAD7CE;border-radius:16px;">'
        f'<div style="font-family:{FUENTE};font-size:11px;font-weight:600;letter-spacing:2px;text-transform:uppercase;'
        f'color:{SUAVE};margin-bottom:6px;">Comprobante</div>'
        + _filas([("Compra", _e(llaves)), ("Valor", _e(_pesos(pago.get("monto_cop")))),
                  ("Medio de pago", _e(METODO.get(pago.get("metodo") or "", pago.get("metodo") or "—"))),
                  ("Fecha", _e(_fecha(pago.get("creado")))),
                  ("Referencia", f'<span style="font-family:monospace;font-size:13px;">{_e(pago.get("referencia"))}</span>')])
        + "</div>"
    )
    cuerpo = (
        _parrafo(f"{_e(n)}, recibimos tu pago: <b>{_e(llaves)}</b> más en tu saldo, listas para abrir "
                 "un contacto. Las llaves sueltas no vencen.")
        + comprobante
        + _parrafo('<span style="color:#6B6B6B;font-size:13px;">Procesado por Wompi (Bancolombia). '
                   "Fynder no ve ni guarda los datos de tu tarjeta.</span>")
    )
    html_ = _layout(preheader=f"{llaves} más en tu saldo. No vencen.", icono="llave", eyebrow="Pago aprobado",
                    titulo="Tu llave ya está lista", intro=f"Tienes {_e(llaves)} más para abrir contactos.",
                    cuerpo=cuerpo, cta=("Usar mi llave", f"{_frontend()}/app/mercado"))
    texto = (f"{n}, tu compra está lista: {llaves} más en tu saldo (no vencen).\n"
             f"Valor: {_pesos(pago.get('monto_cop'))} · Ref. {pago.get('referencia')}\n\n{_frontend()}/app/mercado")
    enviar(email, "✅ Tu llave ya está lista", html_, texto, "pago_aprobado", **kw)


# Links del correo de alertas: así PostHog cuenta cuántos llegan del correo a ver compradores y a abrir uno.
_UTM_ALERTAS = "utm_source=correo&utm_medium=email&utm_campaign=alertas"


def _hace_pedido(iso: Optional[str]) -> str:
    """«hoy», «ayer», «hace 3 días»: qué tan fresco está un pedido (la frescura es lo que lo hace valioso)."""
    from datetime import datetime, timezone
    if not iso:
        return ""
    try:
        f = datetime.fromisoformat(iso)
        f = f if f.tzinfo else f.replace(tzinfo=timezone.utc)
        d = (datetime.now(timezone.utc).astimezone(f.tzinfo).date() - f.date()).days
    except ValueError:
        return ""
    return "hoy" if d <= 0 else "ayer" if d == 1 else f"hace {d} días"


def resumen_alertas(nombre: str, email: str, alertas: List[Dict[str, Any]], mas_en_app: int = 0, **kw) -> None:
    """Lo nuevo para los clientes del agente, compradores para sus inmuebles y cambios de precio.
    `alertas` ya viene recortada a lo mejor (alertas_service.para_correo); `mas_en_app` es el resto."""
    n = _primer_nombre(nombre)
    interes = [a for a in alertas if a["tipo"] == "interes_cliente"]
    nuevos = [a for a in alertas if a["tipo"] == "nuevo_inmueble"]
    compradores = [a for a in alertas if a["tipo"] == "comprador"]
    precios = [a for a in alertas if a["tipo"] in ("baja_precio", "sube_precio")]

    def tarjeta(a: Dict[str, Any]) -> str:
        p = a.get("propiedad") or {}
        url = f"{_frontend()}/app/mercado?p={p.get('slug') or p.get('id')}&{_UTM_ALERTAS}"
        foto = (f'<img src="{_e(p["imagen_principal"])}" width="88" height="66" alt="" '
                f'style="display:block;border:0;border-radius:10px;object-fit:cover;" />') if p.get("imagen_principal") else ""
        color = "#088650" if a["tipo"] == "baja_precio" else TEXTO
        return (f'<tr><td width="100" valign="top" style="padding:12px 12px 12px 0;"><a href="{_e(url)}">{foto}</a></td>'
                f'<td valign="top" style="padding:12px 0;font-family:{FUENTE};border-bottom:1px solid #EEECE6;">'
                f'<a href="{_e(url)}" style="font-size:15px;font-weight:600;color:{color};text-decoration:none;">{_e(a["titulo"])}</a>'
                f'<div style="font-size:13px;line-height:1.5;color:{SUAVE};margin-top:3px;">{_e(a["detalle"])}</div>'
                f'</td></tr>')

    def bloque(titulo: str, items: List[Dict[str, Any]]) -> str:
        if not items:
            return ""
        filas = "".join(tarjeta(a) for a in items[:8])
        mas = (f'<div style="font-family:{FUENTE};font-size:13px;color:{SUAVE};padding-top:8px;">'
               f'Y {len(items) - 8} más en la app.</div>') if len(items) > 8 else ""
        return (f'<div style="font-family:{FUENTE};font-size:11px;font-weight:600;letter-spacing:2px;text-transform:uppercase;'
                f'color:{SUAVE};margin:18px 0 4px;">{_e(titulo)}</div>'
                f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{filas}</table>{mas}')

    primero: List[str] = []   # el link del primer comprador: también es el del botón grande

    def bloque_compradores(items: List[Dict[str, Any]]) -> str:
        """Compradores agrupados por inmueble, cada uno con su botón a la acción (dic-2026: 531 alertas de
        compradores en un mes, 0 leídas y 0 contactos: la tarjeta abría el inmueble del propio agente y el
        agente no sabía qué hacer con el correo)."""
        if not items:
            return ""
        grupos: Dict[Any, List[Dict[str, Any]]] = {}
        for a in items:
            grupos.setdefault((a.get("propiedad") or {}).get("id"), []).append(a)
        filas = []
        primero.clear()
        for _pid, als in list(grupos.items())[:5]:
            p = als[0].get("propiedad") or {}
            n_c = len(als)
            inmueble = p.get("titulo") or "tu inmueble"
            ref = f"{_frontend()}/compartir/{p.get('id')}"
            bloqueada = all(a.get("bloqueada") for a in als)
            # Directo al pedido del correo (dic-2026, grupo: «me lleva a mi inventario, mas no al pedido»): Buscar
            # abre los compradores de ese inmueble con ESE pedido primero.
            top = max(als, key=lambda a: a.get("score") or 0)
            url = (f"{_frontend()}/app/cuenta/plan?{_UTM_ALERTAS}#planes" if bloqueada
                   else f"{_frontend()}/app/findy?para=inmueble&q={quote(ref)}"
                        f"{'&pedido=' + str(top['pedido_id']) if top.get('pedido_id') else ''}&{_UTM_ALERTAS}")
            if not primero:
                primero.append(url)
            # De dónde salió y cuándo: es lo que responde «¿y por qué tengo que escribirle yo?».
            mas_fresco = min((a.get("pedido_fecha") or "9999" for a in als))
            hace = _hace_pedido(mas_fresco if mas_fresco != "9999" else None)
            de_fynder = all(a.get("origen") == "fynder" for a in als)
            origen = (("Lo pidió un agente de Fynder" if n_c == 1 else "Los pidieron agentes de Fynder") if de_fynder
                      else ("Un colega lo publicó" if n_c == 1 else "Colegas los publicaron") + " en un grupo de agentes")
            sello = (f'<div style="font-size:12px;font-weight:600;color:#088650;margin-bottom:3px;">'
                     f'{_e(origen)}{(" · " + _e(hace)) if hace else ""}</div>')
            pide = ""
            if not bloqueada:
                mejor = max(als, key=lambda a: a.get("score") or 0)
                texto = " ".join((mejor.get("detalle") or "").split())
                if texto:
                    pide = (f'<div style="font-size:13px;line-height:1.5;color:{TEXTO};margin-top:6px;padding:8px 10px;'
                            f'background:#F6F5F1;border-radius:8px;">«{_e(texto[:160])}{"…" if len(texto) > 160 else ""}»</div>')
            foto = (f'<img src="{_e(p["imagen_principal"])}" width="88" height="66" alt="" '
                    f'style="display:block;border:0;border-radius:10px;object-fit:cover;" />') if p.get("imagen_principal") else ""
            accion = "Mira qué buscan" if bloqueada else ("Ver el comprador y escribirle" if n_c == 1 else f"Ver los {n_c} compradores y escribirles")
            filas.append(
                f'<tr><td width="100" valign="top" style="padding:14px 12px 14px 0;"><a href="{_e(url)}">{foto}</a></td>'
                f'<td valign="top" style="padding:14px 0;font-family:{FUENTE};border-bottom:1px solid #EEECE6;">'
                + sello
                + f'<div style="font-size:15px;font-weight:600;color:{TEXTO};">'
                f'{"Tiene un comprador que busca" if n_c == 1 else f"Tienen {n_c} compradores que buscan"} algo como tu {_e(inmueble)}</div>'
                + (f'<div style="font-size:13px;color:{SUAVE};margin-top:4px;">Con Negocio o Cierre ves qué piden y abres su contacto.</div>'
                   if bloqueada else pide)
                + f'<a href="{_e(url)}" style="display:inline-block;margin-top:8px;font-size:14px;font-weight:600;color:#088650;'
                  f'text-decoration:none;">{_e(accion)} →</a></td></tr>')
        return (f'<div style="font-family:{FUENTE};font-size:11px;font-weight:600;letter-spacing:2px;text-transform:uppercase;'
                f'color:{SUAVE};margin:18px 0 4px;">Compradores para tus inmuebles</div>'
                f'<div style="font-family:{FUENTE};font-size:13px;line-height:1.55;color:{SUAVE};margin:0 0 4px;">'
                'Fynder lee los pedidos que los colegas publican en los grupos de agentes. Casi ninguno está en Fynder, '
                'así que no ven tu inmueble: llégales tú primero.</div>'
                f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{"".join(filas)}</table>'
                f'<div style="font-family:{FUENTE};font-size:13px;font-weight:600;color:{TEXTO};margin:18px 0 0;">Cómo sacarle provecho</div>'
                + _pasos([
                    ("findy-busca", "1. Mira qué busca", "En Findy ves lo que pidió cada comprador y por qué encaja con tu inmueble."),
                    ("llave", "2. Abre su contacto", "Con una llave te llega el contacto del colega que tiene al comprador. Si el pedido ya no está vigente, no se cobra."),
                    ("negocio", "3. Escríbele hoy", "Te dejamos el mensaje listo con el link de tu inmueble. Responder el mismo día es lo que cierra."),
                ]))

    clientes = sorted({a["cliente"]["nombre"] for a in nuevos if a.get("cliente")})
    para = (", ".join(clientes[:3]) + (" y otros" if len(clientes) > 3 else "")) if clientes else ""
    if interes:
        intro = f"{len(interes)} {'inmueble le interesó' if len(interes) == 1 else 'inmuebles les interesaron'} a tus clientes."
    elif nuevos:
        intro = (f"Entraron {len(nuevos)} {'inmueble' if len(nuevos) == 1 else 'inmuebles'} para {_e(para)}." if para
                 else f"{'Un colega de Fynder tiene algo' if len(nuevos) == 1 else 'Colegas de Fynder tienen inmuebles'} para tu pedido.")
    elif compradores:
        intro = (f"{'Hay un comprador' if len(compradores) == 1 else f'Hay {len(compradores)} compradores'} "
                 "que encajan con tus inmuebles.")
    else:
        intro = f"{len(precios)} {'cambio' if len(precios) == 1 else 'cambios'} de precio en lo que guardaste."
    mas = (_parrafo(f'<span style="color:#6B6B6B;">Y {mas_en_app} {"novedad más" if mas_en_app == 1 else "novedades más"} '
                    "en la campana de la app.</span>") if mas_en_app > 0 else "")
    cuerpo = (_parrafo(f"{_e(n)}, esto es lo más importante desde tu último resumen.")
              + bloque("Les interesa a tus clientes", interes) + bloque("Para tus clientes", nuevos)
              + bloque_compradores(compradores) + bloque("Cambios de precio", precios) + mas
              + _parrafo('<span style="color:#6B6B6B;font-size:12px;">Puedes apagar estos correos en Mi cuenta → Perfil.</span>'))
    titulo = ("Novedades para tus clientes" if (nuevos or interes)
              else "Compradores para tus inmuebles" if compradores else "Cambios de precio")
    solo_compradores = compradores and not (nuevos or interes)
    cta = (("Ver el comprador" if len(compradores) == 1 else "Ver el primer comprador",
            primero[0] if primero else f"{_frontend()}/app/inmuebles?{_UTM_ALERTAS}") if solo_compradores
           else ("Verlas en Fynder", f"{_frontend()}/app/clientes?{_UTM_ALERTAS}"))
    html_ = _layout(preheader=intro, icono="findy-busca", eyebrow="Alertas de Fynder", titulo=titulo,
                    intro=intro, cuerpo=cuerpo, cta=cta)
    lineas = [f"- {a['titulo']} ({a['detalle']})" for a in alertas[:16]]
    texto = f"{n}, esto es lo nuevo en Fynder:\n\n" + "\n".join(lineas) + f"\n\n{_frontend()}/app/clientes"
    if interes:
        asunto = f"♥ {len(interes)} {'inmueble le interesó' if len(interes) == 1 else 'inmuebles les interesaron'} a tus clientes"
    elif nuevos:
        asunto = f"🏠 {len(nuevos)} {'opción nueva' if len(nuevos) == 1 else 'opciones nuevas'} para tus clientes"
    elif compradores:
        asunto = f"🙋 {'Un comprador' if len(compradores) == 1 else f'{len(compradores)} compradores'} para tus inmuebles"
    else:
        asunto = f"💲 {len(precios)} {'cambio' if len(precios) == 1 else 'cambios'} de precio en lo que guardaste"
    enviar(email, asunto, html_, texto, "resumen_alertas", **kw)


def resumen_constructora(nombre: str, email: str, constructora: str, mejores: List[Dict[str, Any]],
                         total: int, **kw) -> None:
    """Resumen diario para la constructora: cuántos leads nuevos sin tomar y los mejores 3 (constructora_service)."""
    n = _primer_nombre(nombre)
    url = f"{_frontend()}/app/constructora"

    def tarjeta(l: Dict[str, Any]) -> str:
        proyectos = ", ".join(p.get("nombre", "") for p in (l.get("proyectos") or [])[:3])
        return (f'<tr><td style="padding:12px 0;font-family:{FUENTE};border-bottom:1px solid #EEECE6;">'
                f'<div style="font-size:15px;font-weight:600;color:{TEXTO};">{_e(l.get("busca") or "Pedido")}</div>'
                f'<div style="font-size:13px;line-height:1.5;color:{SUAVE};margin-top:3px;">'
                f'Encaja {round(l.get("score") or 0)} % · {_e(proyectos)}</div></td></tr>')

    intro = (f"{'Llegó 1 lead nuevo' if total == 1 else f'Llegaron {total} leads nuevos'} para los proyectos de "
             f"{_e(constructora)}.")
    cuerpo = (_parrafo(f"{_e(n)}, estos son los que mejor encajan. El primero del equipo que lo toma se lo lleva.")
              + f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
              + "".join(tarjeta(l) for l in mejores) + "</table>"
              + (_parrafo(f'<span style="color:#6B6B6B;">Y {total - len(mejores)} más en Fynder.</span>')
                 if total > len(mejores) else ""))
    html_ = _layout(preheader=intro, icono="findy-busca", eyebrow="Leads de Fynder", titulo="Compradores para tus proyectos",
                    intro=intro, cuerpo=cuerpo, cta=("Ver los leads", url))
    texto = (f"Hola {n}. {intro}\n\n" + "\n".join(f"- {l.get('busca')} ({round(l.get('score') or 0)} %)" for l in mejores)
             + f"\n\n{url}")
    asunto = f"🙋 {'1 lead nuevo' if total == 1 else f'{total} leads nuevos'} para {constructora}"
    enviar(email, asunto, html_, texto, "resumen_constructora", **kw)


def pago_rechazado(nombre: str, email: str, pago: Dict[str, Any], **kw) -> None:
    n = _primer_nombre(nombre)
    plan = pago.get("plan_nombre") or "tu plan"
    if pago.get("tipo") == "paquete":
        plan = "Llave suelta"
    cuerpo = _parrafo(f"{_e(n)}, el pago de <b>{_e(plan)}</b> por {_e(_pesos(pago.get('monto_cop')))} no se completó "
                      "y <b>no se te cobró nada</b>. Suele pasar por fondos o cupo, o porque el banco pidió una confirmación.") + \
        _pasos([("findy-piensa", "Prueba otro medio", "PSE, Nequi, otra tarjeta o el botón Bancolombia."),
                ("renovacion", "Confirma en tu banco", "Algunos bancos piden autorizar compras en línea.")])
    html_ = _layout(preheader="No se te cobró nada. Puedes intentarlo de nuevo con otro medio.",
                    icono="findy-piensa", eyebrow="Pago no completado", titulo="No se pudo completar tu pago",
                    intro="No se te cobró nada.", acento=CORAL, cuerpo=cuerpo,
                    cta=("Intentar de nuevo", f"{_frontend()}/app/cuenta/plan#planes"))
    texto = (f"{n}, el pago de {plan} no se completó y no se te cobró nada.\n"
             f"Intenta de nuevo: {_frontend()}/app/cuenta/plan")
    enviar(email, f"Tu pago de {plan} no se completó", html_, texto, "pago_rechazado", **kw)


def renovacion_activada(nombre: str, email: str, plan: str, monto_cop: Any, tarjeta: str, proximo: Any, **kw) -> None:
    n = _primer_nombre(nombre)
    cuando = f"el <b>{_e(_fecha(proximo))}</b>" if proximo else "cuando termine tu periodo"
    cuerpo = _parrafo(f"{_e(n)}, activaste la <b>renovación automática</b> de tu plan <b>{_e(plan)}</b> con la tarjeta "
                      f"<b>{_e(tarjeta)}</b>. Te cobraremos {_e(_pesos(monto_cop))} {cuando} y así cada 30 días. "
                      "Puedes cancelarla cuando quieras en Mi cuenta › Plan, sin permanencia.")
    html_ = _layout(preheader=f"Tu plan {plan} se renueva solo con {tarjeta}. Cancélalo cuando quieras.",
                    icono="renovacion", eyebrow="Renovación automática", titulo="Tu plan se renueva solo",
                    intro="Sin acordarte de pagar y sin perder días.", acento=MENTA, cuerpo=cuerpo,
                    cta=("Ver mi plan", f"{_frontend()}/app/cuenta/plan"))
    texto = (f"{n}, activaste la renovación automática de {plan} con {tarjeta}: {_pesos(monto_cop)} cada 30 días. "
             f"Cancélala cuando quieras: {_frontend()}/app/cuenta/plan")
    enviar(email, f"Renovación automática de {plan} activada", html_, texto, "renovacion_activada", **kw)


def renovacion_fallida(nombre: str, email: str, plan: str, tarjeta: str, **kw) -> None:
    n = _primer_nombre(nombre)
    cuerpo = _parrafo(f"{_e(n)}, intentamos renovar tu plan <b>{_e(plan)}</b> con la tarjeta <b>{_e(tarjeta)}</b> "
                      "varias veces y el banco no lo aprobó, así que <b>no se te cobró nada</b> y la renovación "
                      "automática quedó en pausa. Actualiza la tarjeta o renueva con PSE o Nequi.")
    html_ = _layout(preheader="No se te cobró nada. Actualiza la tarjeta para no perder tus llaves.",
                    icono="findy-piensa", eyebrow="Renovación automática", titulo="No pudimos renovar tu plan",
                    intro="No se te cobró nada.", acento=CORAL, cuerpo=cuerpo,
                    cta=("Actualizar mi tarjeta", f"{_frontend()}/app/cuenta/plan"))
    texto = (f"{n}, no pudimos renovar {plan} con {tarjeta} y no se te cobró nada. "
             f"Actualiza la tarjeta: {_frontend()}/app/cuenta/plan")
    enviar(email, f"No pudimos renovar tu plan {plan}", html_, texto, "renovacion_fallida", **kw)


def plan_por_vencer(nombre: str, email: str, plan: str, vence: Any, llaves_restantes: int, **kw) -> None:
    n = _primer_nombre(nombre)
    cuerpo = _parrafo(f"{_e(n)}, tu plan <b>{_e(plan)}</b> vence el <b>{_e(_fecha(vence))}</b>. "
                      + (f"Aún tienes <b>{_e(_llaves(llaves_restantes))}</b> por usar este mes. " if llaves_restantes else "")
                      + "Renuévalo antes y el periodo nuevo arranca cuando termine el actual: no pierdes días.")
    html_ = _layout(preheader=f"Tu plan {plan} vence el {_fecha(vence)}. Renuévalo y no pierdes días.",
                    icono="renovacion", eyebrow="Tu plan vence pronto", titulo=f"Tu plan {plan} vence en 3 días",
                    intro="Renuévalo en un minuto con PSE, Nequi o tarjeta.", acento=ORO, cuerpo=cuerpo,
                    cta=("Renovar mi plan", f"{_frontend()}/app/cuenta/plan#planes"))
    texto = f"{n}, tu plan {plan} vence el {_fecha(vence)}. Renuévalo: {_frontend()}/app/cuenta/plan"
    enviar(email, f"Tu plan {plan} vence el {_fecha(vence)}", html_, texto, "plan_por_vencer", **kw)


def plan_vencido(nombre: str, email: str, plan: str, gracia_hasta: Any, **kw) -> None:
    n = _primer_nombre(nombre)
    cuerpo = _parrafo(f"{_e(n)}, tu plan <b>{_e(plan)}</b> terminó. Tienes hasta el <b>{_e(_fecha(gracia_hasta))}</b> "
                      "para renovarlo sin perder el mes. Buscar y analizar sigue siendo gratis.")
    html_ = _layout(preheader=f"Renueva antes del {_fecha(gracia_hasta)} y no pierdes el mes.",
                    icono="findy-piensa", eyebrow="Tu plan venció", titulo="Tus llaves del mes se acabaron",
                    intro=f"Renueva antes del {_e(_fecha(gracia_hasta))}.", acento=CORAL, cuerpo=cuerpo,
                    cta=("Renovar mi plan", f"{_frontend()}/app/cuenta/plan#planes"))
    texto = f"{n}, tu plan {plan} venció. Renueva antes del {_fecha(gracia_hasta)}: {_frontend()}/app/cuenta/plan"
    enviar(email, f"Tu plan {plan} venció: renueva antes del {_fecha(gracia_hasta)}", html_, texto, "plan_vencido", **kw)


def cuenta_eliminada(nombre: str, email: str, **kw) -> None:
    n = _primer_nombre(nombre)
    cuerpo = _parrafo(f"{_e(n)}, cerramos tu cuenta de Fynder como lo pediste. Ya no puedes entrar con este correo, "
                      "tus sesiones y la conexión con tu IA quedaron cerradas, y borramos tus datos personales "
                      "(nombre, correo y celular) según la Ley 1581 de 2012.") + \
        _parrafo('<span style="color:#6B6B6B;">Guardamos solo el registro contable de los pagos que hiciste, '
                 "como exige la ley. Si no fuiste tú quien lo pidió, responde este correo de inmediato.</span>")
    html_ = _layout(preheader="Tu cuenta de Fynder quedó cerrada.", icono="findy-piensa",
                    eyebrow="Cuenta cerrada", titulo="Tu cuenta quedó cerrada",
                    intro="Gracias por haber sido parte de Fynder. Si algún día vuelves, aquí estaremos.",
                    cuerpo=cuerpo, cta=("Conocer Fynder", _frontend()))
    texto = (f"{n}, cerramos tu cuenta de Fynder y borramos tus datos personales. "
             "Si no fuiste tú, responde este correo de inmediato.")
    enviar(email, "Tu cuenta de Fynder quedó cerrada", html_, texto, "cuenta_eliminada", **kw)


def codigo_clave(nombre: str, email: str, codigo: str, minutos: int, **kw) -> None:
    """«¿Olvidaste tu clave?»: el código para poner una clave nueva (clave_service)."""
    n = _primer_nombre(nombre)
    cuerpo = _parrafo(f"{_e(n)}, pediste cambiar la clave de tu cuenta de Fynder. Escribe este código "
                      "en la pantalla donde lo pediste:") + \
        (f'<p style="margin:18px 0;padding:18px 20px;background:{FONDO};border-radius:16px;text-align:center;'
         f'font-family:{FUENTE};font-size:32px;font-weight:700;letter-spacing:8px;color:{TINTA};">{_e(codigo)}</p>') + \
        _parrafo(f'<span style="color:#6B6B6B;">Vence en {minutos} minutos. Si no lo pediste, ignora este correo: '
                 "tu clave sigue igual.</span>")
    html_ = _layout(preheader=f"Tu código es {codigo}. Vence en {minutos} minutos.", icono="llave",
                    eyebrow="Cambiar tu clave", titulo="Tu código para entrar de nuevo",
                    intro="Con él pones una clave nueva y entras a tu cuenta.", cuerpo=cuerpo)
    texto = (f"{n}, tu código para cambiar la clave de Fynder es {codigo}. Vence en {minutos} minutos. "
             "Si no lo pediste, ignora este correo.")
    enviar(email, f"{codigo} es tu código de Fynder", html_, texto, "codigo_clave", **kw)


def clave_cambiada(nombre: str, email: str, **kw) -> None:
    """Aviso de que la clave cambió (por si no fue el agente)."""
    if not destinatario_real(email):
        return
    n = _primer_nombre(nombre)
    cuerpo = _parrafo(f"{_e(n)}, la clave de tu cuenta de Fynder cambió y cerramos las sesiones abiertas "
                      "en otros navegadores.") + \
        _parrafo('<span style="color:#6B6B6B;">Si no fuiste tú, responde este correo de inmediato.</span>')
    html_ = _layout(preheader="La clave de tu cuenta de Fynder cambió.", icono="llave", eyebrow="Tu cuenta",
                    titulo="Cambiaste tu clave", intro="Ya puedes entrar con la clave nueva.", cuerpo=cuerpo,
                    cta=("Entrar a Fynder", f"{_frontend()}/entrar"))
    texto = f"{n}, la clave de tu cuenta de Fynder cambió. Si no fuiste tú, responde este correo de inmediato."
    enviar(email, "Cambiaste tu clave de Fynder", html_, texto, "clave_cambiada", **kw)


CATEGORIAS_SOPORTE = {"pago": "Pagos y planes", "contacto": "Un contacto o una llave", "cuenta": "Mi cuenta",
                      "ia": "Conexión con mi IA", "inmueble": "Mis inmuebles", "otro": "Otro tema"}


def soporte_recibido(nombre: str, email: str, ticket: int, categoria: str, asunto: str, mensaje: str, **kw) -> None:
    n = _primer_nombre(nombre)
    cuerpo = _parrafo(f"{_e(n)}, recibimos tu mensaje y te respondemos por este correo, normalmente el mismo día hábil.") + \
        f'<div style="margin:16px 0;padding:18px 20px;background:{FONDO};border-radius:16px;">' + \
        _filas([("Caso", f"#{ticket}"), ("Tema", _e(CATEGORIAS_SOPORTE.get(categoria, categoria))), ("Asunto", _e(asunto))]) + \
        f'<p style="margin:14px 0 0;font-family:{FUENTE};font-size:14px;line-height:1.6;color:{SUAVE};white-space:pre-line;">{_e(mensaje)}</p></div>'
    html_ = _layout(preheader=f"Caso #{ticket}: te respondemos por este correo.", icono="soporte",
                    eyebrow=f"Caso #{ticket}", titulo="Recibimos tu mensaje",
                    intro="Un humano del equipo de Fynder lo está leyendo.", cuerpo=cuerpo)
    texto = f"{n}, recibimos tu mensaje (caso #{ticket}): {asunto}. Te respondemos por este correo."
    enviar(email, f"Recibimos tu mensaje · Caso #{ticket}", html_, texto, "soporte_recibido", **kw)


def soporte_nuevo(ticket: int, usuario: Dict[str, Any], categoria: str, asunto: str, mensaje: str, **kw) -> None:
    cuerpo = _filas([("Agente", _e(usuario.get("nombre"))), ("Correo", _e(usuario.get("email"))),
                     ("Celular", _e(usuario.get("telefono") or "—")),
                     ("Verificado", "Sí" if usuario.get("telefono_verificado") else "No"),
                     ("Tema", _e(CATEGORIAS_SOPORTE.get(categoria, categoria))), ("Asunto", _e(asunto))]) + \
        f'<p style="margin:18px 0 0;font-family:{FUENTE};font-size:15px;line-height:1.6;color:{TEXTO};white-space:pre-line;">{_e(mensaje)}</p>'
    html_ = _layout(preheader=f"{usuario.get('nombre')}: {asunto}", icono="soporte", eyebrow=f"Soporte · caso #{ticket}",
                    titulo=asunto[:80], intro="Responde este correo para contestarle directo al agente.", cuerpo=cuerpo)
    texto = f"Caso #{ticket} de {usuario.get('nombre')} <{usuario.get('email')}>\n{asunto}\n\n{mensaje}"
    enviar(buzon_soporte(), f"[Soporte #{ticket}] {asunto}", html_, texto, "soporte_nuevo",
           responder_a=usuario.get("email"), **kw)


# ---------------------------------------------------------------------------
# Activación: llevar al agente nuevo a su primer contacto
# ---------------------------------------------------------------------------

def act_verifica(nombre: str, email: str, **kw) -> None:
    n = _primer_nombre(nombre)
    url = f"{_frontend()}/app/verificar-celular"
    cuerpo = _parrafo(f"{_e(n)}, tu cuenta está lista pero falta un paso: verificar tu celular. "
                      "Es lo que te da tus <b>2 llaves de prueba</b> y lo que hace que tus inmuebles aparezcan como tuyos.") + \
        _pasos([
            ("verificado", "Toma menos de un minuto", "Te llega un código por WhatsApp y lo escribes en Fynder."),
            ("llave", "Estrenas 2 llaves", "Con cada una abres el contacto de quien tiene un inmueble o de un comprador."),
        ]) + \
        _parrafo('<span style="color:#6B6B6B;font-size:13px;">¿No te llega el código? En la misma pantalla hay un botón '
                 "para escribirnos por WhatsApp desde tu celular y lo verificamos.</span>")
    html_ = _layout(preheader="Verifica tu celular y recibe 2 llaves de prueba.", icono="verificado",
                    eyebrow="Te falta un paso", titulo="Verifica tu celular y estrena 2 llaves",
                    intro="Sin verificar no puedes abrir contactos.", cuerpo=cuerpo, cta=("Verificar mi celular", url))
    texto = f"{n}, verifica tu celular en Fynder y recibe 2 llaves de prueba para abrir contactos.\n\n{url}"
    enviar(email, f"{n}, te faltan tus 2 llaves de prueba", html_, texto, "act_verifica", **kw)


_EJEMPLOS = [
    "Apartamento en Laureles, 3 alcobas, hasta 650 millones",
    "Casa en Envigado con patio, hasta 900 millones",
    "¿Quién está buscando un apartamento como el que tengo en El Poblado?",
]


def act_primera_busqueda(nombre: str, email: str, llaves: int, **kw) -> None:
    n = _primer_nombre(nombre)
    base = f"{_frontend()}/app/findy"
    ejemplos = "".join(
        f'<tr><td style="padding:6px 0;"><a href="{_e(base + "?q=" + quote(t))}" target="_blank" '
        f'style="display:block;padding:12px 16px;border:1px solid #E6E3DA;border-radius:12px;font-family:{FUENTE};'
        f'font-size:14px;color:{TEXTO};text-decoration:none;">🔎 {_e(t)}</a></td></tr>'
        for t in _EJEMPLOS)
    cuerpo = _parrafo(f"{_e(n)}, pruébalo con lo que busca uno de tus clientes. Escríbele a Findy como se lo dirías "
                      "a un colega y te muestra lo que encaja en la red, con el precio comparado contra la zona.") + \
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:6px 0 16px;">{ejemplos}</table>' + \
        (_parrafo(f"Y tienes <b>{_e(_llaves(llaves))}</b> para abrir el contacto del que te guste.") if llaves else "") + \
        _parrafo('<span style="color:#6B6B6B;font-size:13px;">Buscar y analizar es gratis. '
                 "Si usas Claude o ChatGPT, también puedes conectar Fynder ahí, en “Conecta tu IA”.</span>")
    html_ = _layout(preheader="Escribe lo que busca tu cliente y mira qué hay en la red.", icono="findy-busca",
                    eyebrow="Tu primera búsqueda", titulo="¿Qué está buscando tu cliente?",
                    intro="Findy cruza su pedido con más de 6.500 inmuebles de la red.", cuerpo=cuerpo,
                    cta=("Buscar con Findy", base))
    texto = (f"{n}, escríbele a Findy lo que busca tu cliente, por ejemplo: \"{_EJEMPLOS[0]}\".\n"
             + (f"Tienes {_llaves(llaves)} para abrir contactos.\n" if llaves else "") + f"\n{base}")
    enviar(email, f"{n}, ¿qué busca tu cliente? Pruébalo con Findy", html_, texto, "act_primera_busqueda", **kw)


def act_llaves_esperando(nombre: str, email: str, llaves: int, **kw) -> None:
    n = _primer_nombre(nombre)
    url = f"{_frontend()}/app/mercado"
    cuerpo = _parrafo(f"{_e(n)}, ya buscaste en Fynder, pero aún no abres ningún contacto. Tienes "
                      f"<b>{_e(_llaves(llaves))}</b> esperando.") + \
        _pasos([
            ("llave", "Una llave = un contacto", "Hablas directo con quien tiene el inmueble o con el comprador."),
            ("verificado", "Solo se gasta si sirve", "Si el inmueble ya no está o el número no sirve, la llave vuelve a ti."),
        ])
    html_ = _layout(preheader=f"Tienes {_llaves(llaves)} sin usar. Abre tu primer contacto.", icono="llave",
                    eyebrow="Tus llaves te esperan", titulo=f"Tienes {_llaves(llaves)} sin usar",
                    intro="Abre el contacto del inmueble que le sirve a tu cliente.", cuerpo=cuerpo,
                    cta=("Ver el inventario", url))
    texto = f"{n}, tienes {_llaves(llaves)} sin usar en Fynder. Abre tu primer contacto: {url}"
    enviar(email, f"{n}, tienes {_llaves(llaves)} esperando", html_, texto, "act_llaves_esperando", **kw)


def act_sin_llaves(nombre: str, email: str, **kw) -> None:
    n = _primer_nombre(nombre)
    url = f"{_frontend()}/app/cuenta/plan#planes"
    planes = [(ICONO_PLAN.get(p["codigo"], "llave"), p["nombre"], f"{p['desbloqueos_mes']} llaves al mes · {_pesos(p['precio_cop'])}")
              for p in _planes_mensuales()]
    cuerpo = _parrafo(f"{_e(n)}, usaste todas tus llaves. Buscar y analizar sigue siendo gratis; para abrir más "
                      "contactos elige un plan o compra una llave suelta.") + \
        (_pasos(planes) if planes else "") + \
        _parrafo('<span style="color:#6B6B6B;font-size:13px;">No se renueva solo: cada mes decides si sigues.</span>')
    html_ = _layout(preheader="Elige un plan o una llave suelta para seguir abriendo contactos.", icono="findy-piensa",
                    eyebrow="Te quedaste sin llaves", titulo="Sigue abriendo contactos",
                    intro="Activa un plan en un minuto.", acento=ORO, cuerpo=cuerpo, cta=("Ver planes", url))
    texto = f"{n}, usaste todas tus llaves de Fynder. Elige un plan para seguir abriendo contactos: {url}"
    enviar(email, f"{n}, te quedaste sin llaves", html_, texto, "act_sin_llaves", **kw)


def _planes_mensuales() -> List[Dict[str, Any]]:
    """Planes a la venta, con el precio de hoy (no copiado en el correo)."""
    try:
        with get_db() as db:
            return fetch_all(db.cursor, """
                SELECT codigo, nombre, desbloqueos_mes, precio_cop FROM planes
                WHERE activo AND codigo <> 'prueba' AND COALESCE(tipo, 'suscripcion') = 'suscripcion' ORDER BY orden
            """)
    except Exception as e:  # noqa: BLE001
        print(f"[CORREO] No se pudieron leer los planes: {e}")
        return []


# Cuentas reales (no precargadas sin entregar), con la dirección a la que sí se puede escribir.
_CANDIDATOS_ACTIVACION = """
    SELECT u.id, u.nombre, COALESCE(NULLIF(TRIM(u.correo_personal), ''), u.email) AS destino,
           GREATEST(u.fecha_creacion, u.telefono_verificado_at, u.acceso_entregado_at) AS desde,
           COALESCE(u.telefono_verificado, FALSE) AS verificado,
           (COALESCE(u.total_busquedas, 0) > 0
              OR EXISTS (SELECT 1 FROM mcp_tool_calls m WHERE m.user_id = u.id)) AS busco,
           (SELECT COUNT(*) FROM desbloqueos d WHERE d.user_id = u.id) AS contactos,
           (SELECT MAX(d.created_at) FROM desbloqueos d WHERE d.user_id = u.id) AS ultimo_contacto
    FROM chat_users u
    WHERE u.activo AND u.eliminada_at IS NULL
      AND (u.origen IS DISTINCT FROM 'provision' OR u.acceso_entregado)
      AND GREATEST(u.fecha_creacion, u.telefono_verificado_at, u.acceso_entregado_at) > NOW() - INTERVAL '45 days'
"""

TOPE_ACTIVACION = 60  # por corrida: un error de segmento nunca se vuelve un envío masivo


def momento_activacion(u: Dict[str, Any], ahora: datetime, disponibles: int, con_plan: bool) -> Optional[str]:
    """Qué correo de activación le toca a este agente hoy (o None)."""
    desde = u.get("desde")
    if not desde:
        return None
    edad = ahora - desde
    if not u.get("verificado"):
        return "act_verifica" if timedelta(hours=20) <= edad <= timedelta(days=7) else None
    if not u.get("contactos"):
        if not u.get("busco") and timedelta(days=2) <= edad <= timedelta(days=14):
            return "act_primera_busqueda"
        if u.get("busco") and disponibles > 0 and timedelta(days=5) <= edad <= timedelta(days=21):
            return "act_llaves_esperando"
        return None
    ultimo = u.get("ultimo_contacto")
    if disponibles == 0 and not con_plan and ultimo and ahora - ultimo <= timedelta(days=14):
        return "act_sin_llaves"
    return None


def recordatorios_activacion() -> Dict[str, int]:
    """Un correo por momento y por agente (registrado en `correos_enviados`)."""
    from src.services import suscripcion_service
    enviados: Dict[str, int] = {}
    with get_db() as db:
        cur = db.cursor
        ahora = fetch_all(cur, "SELECT NOW() AS t")[0]["t"]
        for u in fetch_all(cur, _CANDIDATOS_ACTIVACION):
            if sum(enviados.values()) >= TOPE_ACTIVACION:
                break
            if not destinatario_real(u["destino"]):
                continue
            saldos = suscripcion_service._saldos(cur, u["id"])
            disponibles = int(saldos["disponibles"])
            momento = momento_activacion(u, ahora, disponibles, bool(saldos["periodo"]))
            if not momento or not _marcar(cur, momento, str(u["id"]), u["id"]):
                continue
            db.conn.commit()
            if momento == "act_verifica":
                act_verifica(u["nombre"], u["destino"], esperar=True)
            elif momento == "act_primera_busqueda":
                act_primera_busqueda(u["nombre"], u["destino"], disponibles, esperar=True)
            elif momento == "act_llaves_esperando":
                act_llaves_esperando(u["nombre"], u["destino"], disponibles, esperar=True)
            else:
                act_sin_llaves(u["nombre"], u["destino"], esperar=True)
            enviados[momento] = enviados.get(momento, 0) + 1
        db.conn.commit()
    return enviados


# ---------------------------------------------------------------------------
# Recordatorios programados (worker, una vez al día)
# ---------------------------------------------------------------------------

def _marcar(cur, tipo: str, ref: str, user_id: int) -> bool:
    """True si este correo aún no se había enviado (y lo deja registrado)."""
    cur.execute("""
        INSERT INTO correos_enviados (tipo, ref, user_id) VALUES (%s, %s, %s)
        ON CONFLICT (tipo, ref) DO NOTHING RETURNING id
    """, (tipo, ref, user_id))
    return cur.fetchone() is not None


def recordatorios_plan() -> Dict[str, int]:
    """Plan por vencer (≤3 días) y plan vencido (en gracia), una vez por periodo y sin
    avisar si el agente ya renovó (tiene un periodo que arranca después)."""
    enviados = {"por_vencer": 0, "vencido": 0}
    with get_db() as db:
        cur = db.cursor
        filas = fetch_all(cur, """
            SELECT s.id, s.user_id, s.fin, s.gracia_hasta, s.desbloqueos_incluidos, p.nombre AS plan,
                   u.nombre, u.email,
                   (SELECT COUNT(*) FROM desbloqueos d WHERE d.suscripcion_id = s.id
                      AND d.fuente_credito = 'plan' AND d.estado = 'vigente') AS usadas,
                   CASE WHEN s.fin > NOW() THEN 'por_vencer' ELSE 'vencido' END AS momento
            FROM suscripciones s
            JOIN planes p ON p.codigo = s.plan_codigo
            JOIN chat_users u ON u.id = s.user_id AND u.activo
            WHERE s.estado = 'activa'
              AND ((s.fin > NOW() AND s.fin <= NOW() + INTERVAL '3 days')
                   OR (s.fin <= NOW() AND s.gracia_hasta > NOW()))
              AND NOT EXISTS (SELECT 1 FROM suscripciones s2 WHERE s2.user_id = s.user_id
                              AND s2.estado = 'activa' AND s2.inicio >= s.fin)
              -- Con renovación automática el plan se cobra solo: no se le pide renovar.
              AND NOT EXISTS (SELECT 1 FROM medios_pago m WHERE m.user_id = s.user_id AND m.estado = 'activa')
        """)
        for f in filas:
            if not _marcar(cur, f"plan_{f['momento']}", str(f["id"]), f["user_id"]):
                continue
            db.conn.commit()
            if f["momento"] == "por_vencer":
                plan_por_vencer(f["nombre"], f["email"], f["plan"], f["fin"],
                                max(0, int(f["desbloqueos_incluidos"]) - int(f["usadas"] or 0)), esperar=True)
            else:
                plan_vencido(f["nombre"], f["email"], f["plan"], f["gracia_hasta"], esperar=True)
            enviados[f["momento"]] += 1
        db.conn.commit()
    return enviados
