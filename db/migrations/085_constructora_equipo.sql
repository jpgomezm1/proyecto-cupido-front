-- ============================================================================
-- MIGRACIÓN 085: Equipo de la constructora y leads que llegan solos (piloto Conaltura, nov-2026)
-- - Varias personas por constructora: `constructora_rol` (admin crea y desactiva personas; asesor no).
-- - Cada lead lo toma una persona: el primero que llega se lo lleva (`asignado_a`); solo ella ve el contacto.
-- - El worker detecta los pedidos nuevos que encajan, los valida con Jev y los deja aquí (`detectado_at`);
--   la campana de cada persona cuenta los detectados después de `constructora_visto_at`.
-- Aditiva.
-- ============================================================================

ALTER TABLE chat_users ADD COLUMN IF NOT EXISTS constructora_rol VARCHAR(10)
    CHECK (constructora_rol IN ('admin', 'asesor'));
ALTER TABLE chat_users ADD COLUMN IF NOT EXISTS constructora_visto_at TIMESTAMPTZ;
UPDATE chat_users SET constructora_rol = 'admin', constructora_visto_at = NOW()
 WHERE constructora_id IS NOT NULL AND constructora_rol IS NULL;

ALTER TABLE constructora_leads
    ADD COLUMN IF NOT EXISTS asignado_a   INTEGER REFERENCES chat_users(id),
    ADD COLUMN IF NOT EXISTS asignado_at  TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS detectado_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS score        REAL,
    ADD COLUMN IF NOT EXISTS jev          REAL,
    ADD COLUMN IF NOT EXISTS visible      BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS busca        TEXT,
    ADD COLUMN IF NOT EXISTS proyectos    JSONB NOT NULL DEFAULT '[]';

COMMENT ON COLUMN constructora_leads.asignado_a IS 'Quién del equipo tomó el lead (el primero que llega); solo esa persona ve el contacto';
COMMENT ON COLUMN constructora_leads.jev IS 'Encaje según Jev, 0 (no sirve) a 3 (encaja); NULL si no se pudo calificar';
COMMENT ON COLUMN constructora_leads.visible IS 'FALSE si Jev dijo que no tiene sentido: no se muestra';

-- Lo que ya se marcó lo tomó quien lo marcó.
UPDATE constructora_leads SET asignado_a = actualizado_por, asignado_at = actualizado_at
 WHERE asignado_a IS NULL AND actualizado_por IS NOT NULL AND estado <> 'nuevo';
UPDATE constructora_leads SET detectado_at = actualizado_at WHERE detectado_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_constructora_leads_detectado ON constructora_leads(constructora_id, detectado_at DESC);
CREATE INDEX IF NOT EXISTS idx_constructora_leads_asignado ON constructora_leads(asignado_a) WHERE asignado_a IS NOT NULL;
