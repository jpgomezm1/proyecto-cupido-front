"""
Llave de Anthropic con respaldo (15-nov-2026).

Fynder usa primero la llave principal (ANTHROPIC_API_KEY, la de los créditos gratis o *grants*) y,
cuando esa cuenta se queda sin saldo, la de respaldo (ANTHROPIC_API_KEY_RESPALDO, que sí cobra):

- Revisión programada: 3 veces al día (cada 8 h, en el primer uso después de ese plazo) se prueba la
  principal con una llamada mínima a Claude Haiku 5.5 (~US$0,000003). Si responde, se vuelve a ella.
- Cambio inmediato: si una llamada falla con «credit balance is too low», se repite al instante con la
  de respaldo y el proceso sigue con ella hasta la próxima revisión. Así no se pierden pedidos ni avisos
  durante el día.
- Cada cambio queda en eventos_log (tipo Llave_IA) para saber cuánto tiempo se usó cada una.

Todas las llamadas pasan por aquí sin tocar su código: se envuelve Messages.create / Messages.stream del
SDK y, antes de cada llamada, el cliente toma la llave activa (si usa la principal o la de respaldo; un
cliente con otra llave, p. ej. una prueba, no se toca). Sin ANTHROPIC_API_KEY_RESPALDO no cambia nada.
"""
import os
import threading
import time
from typing import Optional

HORAS_ENTRE_REVISIONES = float(os.getenv("FYNDER_LLAVE_REVISION_HORAS", "8"))  # 3 veces al día
_MODELO_PRUEBA = "claude-haiku-5-5"

_lock = threading.Lock()
_estado = {"activa": "principal", "ultima_revision": 0.0}
_PRINCIPAL: Optional[str] = None
_RESPALDO: Optional[str] = None
_CREAR_ORIGINAL = None   # Messages.create sin envolver: la prueba de la principal no debe pasar por el cambio de llave


def _llaves():
    global _PRINCIPAL, _RESPALDO
    if _PRINCIPAL is None:
        _PRINCIPAL = os.getenv("ANTHROPIC_API_KEY_GRANTS") or os.getenv("ANTHROPIC_API_KEY") or ""
        _RESPALDO = os.getenv("ANTHROPIC_API_KEY_RESPALDO") or ""
    return _PRINCIPAL, _RESPALDO


def sin_credito(error: Exception) -> bool:
    return "credit balance" in str(error).lower()


def activa() -> str:
    """'principal' o 'respaldo'."""
    return _estado["activa"]


def llave_activa() -> str:
    principal, respaldo = _llaves()
    return respaldo if _estado["activa"] == "respaldo" and respaldo else principal


def _registrar(cual: str, motivo: str) -> None:
    print(f"[LLAVE-IA] usando la llave {cual} ({motivo})")
    try:
        import json
        from src.services.db import get_db
        with get_db() as db:
            db.cursor.execute("INSERT INTO eventos_log (tipo_evento, resultado, datos_evento) VALUES (%s, %s, %s)",
                              ("Llave_IA", cual, json.dumps({"motivo": motivo})))
            db.conn.commit()
    except Exception as e:  # noqa: BLE001
        print(f"[LLAVE-IA] no se pudo registrar el cambio: {e}")


def _usar(cual: str, motivo: str) -> None:
    if _estado["activa"] != cual:
        _estado["activa"] = cual
        os.environ["ANTHROPIC_API_KEY"] = llave_activa()   # los clientes nuevos nacen con la activa
        _registrar(cual, motivo)


def revisar(forzar: bool = False) -> str:
    """Prueba la principal (si hay respaldo) y elige la llave. Devuelve la activa."""
    principal, respaldo = _llaves()
    if not respaldo or not principal:
        return _estado["activa"]
    with _lock:
        if not forzar and time.time() - _estado["ultima_revision"] < HORAS_ENTRE_REVISIONES * 3600:
            return _estado["activa"]
        _estado["ultima_revision"] = time.time()
    try:
        import anthropic
        cliente = anthropic.Anthropic(api_key=principal, max_retries=0, timeout=20)
        crear = _CREAR_ORIGINAL or type(cliente.messages).create
        crear(cliente.messages, model=_MODELO_PRUEBA, max_tokens=1, thinking={"type": "disabled"},
              messages=[{"role": "user", "content": "ok"}])
        _usar("principal", "la principal tiene saldo")
    except Exception as e:  # noqa: BLE001
        if sin_credito(e):
            _usar("respaldo", "la principal no tiene saldo")
        else:
            print(f"[LLAVE-IA] no se pudo revisar la principal (se sigue con la {activa()}): {str(e)[:120]}")
    return _estado["activa"]


def _sincronizar(cliente) -> None:
    """El cliente toma la llave activa si usa una de las dos de Fynder."""
    principal, respaldo = _llaves()
    if respaldo and getattr(cliente, "api_key", None) in (principal, respaldo):
        cliente.api_key = llave_activa()


def instalar() -> None:
    """Envuelve el SDK una sola vez por proceso."""
    try:
        from anthropic.resources.messages.messages import Messages
    except Exception:  # noqa: BLE001
        return
    if getattr(Messages.create, "_fynder_llave", False):
        return
    global _CREAR_ORIGINAL
    crear, transmitir = Messages.create, Messages.stream
    _CREAR_ORIGINAL = crear

    def create(self, *args, **kwargs):
        revisar()
        _sincronizar(self._client)
        try:
            return crear(self, *args, **kwargs)
        except Exception as e:  # noqa: BLE001
            principal, respaldo = _llaves()
            if respaldo and sin_credito(e) and getattr(self._client, "api_key", None) == principal:
                _usar("respaldo", "una llamada falló sin saldo")
                self._client.api_key = respaldo
                return crear(self, *args, **kwargs)
            raise

    def stream(self, *args, **kwargs):
        revisar()
        _sincronizar(self._client)
        return transmitir(self, *args, **kwargs)

    create._fynder_llave = True  # type: ignore[attr-defined]
    Messages.create, Messages.stream = create, stream
