"""
Ajustes por modelo para las llamadas a Claude (15-nov-2026).

Las tareas de volumen (anonimizar avisos, fichas, pedidos, entender la búsqueda, intención, bot de
WhatsApp) pueden correr en Claude Haiku 5.5, que cuesta una décima parte de Haiku 4.5 (US$0,10 / 0,50
por millón de tokens contra US$1 / 5). Haiku 5.5 piensa por defecto: para estas tareas de extracción no
hace falta, cuesta tokens de salida y no se puede combinar con tool_choice forzado, así que se apaga.
El modelo de cada tarea se elige con su variable de entorno (FYNDER_MODELO_*), sin desplegar código.
"""
import os
from typing import Any, Dict

# Modelo barato por defecto para las tareas de volumen. Se cambia con FYNDER_MODELO_BARATO.
BARATO = os.getenv("FYNDER_MODELO_BARATO", "claude-haiku-4-5")


def ajustes(modelo: str) -> Dict[str, Any]:
    """Parámetros extra que necesita `modelo` en messages.create (vacío si ninguno)."""
    if (modelo or "").startswith("claude-haiku-5"):
        return {"thinking": {"type": "disabled"}}
    return {}
