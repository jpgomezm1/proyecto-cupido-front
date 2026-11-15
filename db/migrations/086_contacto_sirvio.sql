-- 086 · ¿Te sirvió este contacto? (15-nov-2026)
-- La respuesta del agente después de abrir un contacto: mide la calidad real de lo que se cobra
-- (antes solo se sabía cuando lo reportaba como «No sirve»). NULL = no ha respondido.
ALTER TABLE contacto_seguimiento ADD COLUMN IF NOT EXISTS sirvio BOOLEAN;
ALTER TABLE contacto_seguimiento ADD COLUMN IF NOT EXISTS sirvio_at TIMESTAMPTZ;
