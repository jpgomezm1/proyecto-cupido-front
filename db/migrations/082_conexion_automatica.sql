-- 082: «Te conectamos» automático (9-nov-2026).
-- Semana 1: las 10 solicitudes que se cerraron vencieron sin respuesta porque pedir permiso era un
-- paso manual del equipo. Ahora, al usar la llave, Fynder le escribe al instante por WhatsApp a quien
-- hizo el pedido: el inmueble, el link y el WhatsApp del agente (que sí autorizó compartirlo). Si
-- responde SÍ, el agente recibe su celular; si responde NO, no se le vuelve a escribir.
-- Sin respuesta en 48 h, la llave vuelve (como antes). Idempotente.

ALTER TABLE conexiones ADD COLUMN IF NOT EXISTS presentada_at TIMESTAMPTZ;      -- cuándo salió el WhatsApp
ALTER TABLE conexiones ADD COLUMN IF NOT EXISTS presentacion_error TEXT;        -- por qué no salió (lo atiende el equipo)
ALTER TABLE conexiones ADD COLUMN IF NOT EXISTS inmueble JSONB;                 -- lo que se le mostró: título, precio, link
ALTER TABLE conexiones ADD COLUMN IF NOT EXISTS respuesta TEXT;                 -- lo que contestó por WhatsApp

-- Quien respondió NO (o pidió no recibir más): no se le escribe otra vez y su pedido no se cobra.
CREATE TABLE IF NOT EXISTS conexiones_no_contactar (
    telefono   VARCHAR(10) PRIMARY KEY,                  -- los 10 dígitos
    origen     TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
