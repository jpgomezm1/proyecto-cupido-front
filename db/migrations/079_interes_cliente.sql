-- 079: el cliente dice qué le interesa desde el link de su lista (5-nov-2026).
-- En /compartir/propiedades/<share_id> de la lista de un cliente, cada inmueble trae «Me interesa»
-- y «No es para mí». La respuesta queda en cliente_inmuebles y, si le interesa, al agente le llega
-- una alerta `interes_cliente`: así sabe qué contacto vale la pena abrir con una llave.

ALTER TABLE cliente_inmuebles ADD COLUMN IF NOT EXISTS respuesta_cliente VARCHAR(2)
    CHECK (respuesta_cliente IN ('si', 'no'));
ALTER TABLE cliente_inmuebles ADD COLUMN IF NOT EXISTS respuesta_at TIMESTAMPTZ;
ALTER TABLE cliente_inmuebles ADD COLUMN IF NOT EXISTS motivo_cliente TEXT;

ALTER TABLE alertas DROP CONSTRAINT IF EXISTS alertas_tipo_check;
ALTER TABLE alertas ADD CONSTRAINT alertas_tipo_check
    CHECK (tipo IN ('nuevo_inmueble', 'baja_precio', 'sube_precio', 'comprador', 'interes_cliente'));
