-- 088: piloto de constructoras (22-nov-2026)
-- * Dos estados más para medir el piloto: visita (agendó o hizo la visita) y separo (separó o compró).
-- * Motivo al descartar un lead, para aprender qué leads no sirven.
-- * Fecha del último resumen diario por correo de cada persona de la constructora.

ALTER TABLE constructora_leads DROP CONSTRAINT IF EXISTS constructora_leads_estado_check;
ALTER TABLE constructora_leads ADD CONSTRAINT constructora_leads_estado_check
    CHECK (estado IN ('nuevo', 'contactado', 'interesado', 'visita', 'separo', 'descartado'));

ALTER TABLE constructora_leads ADD COLUMN IF NOT EXISTS motivo_descarte VARCHAR(30)
    CHECK (motivo_descarte IS NULL OR motivo_descarte IN
           ('ya_compro', 'no_le_interesa', 'presupuesto', 'no_contesta', 'no_es_pedido', 'otro'));

ALTER TABLE chat_users ADD COLUMN IF NOT EXISTS constructora_resumen_at TIMESTAMPTZ;
