-- 090: reintentos de la invitación por WhatsApp cuando Meta la frena por su tope de marketing
-- por persona (error 131049, «healthy ecosystem engagement»). No es culpa del agente: vuelve a la
-- fila después de unos días, máximo 2 veces.
ALTER TABLE ventas_agentes ADD COLUMN IF NOT EXISTS reintentar_despues TIMESTAMPTZ;
ALTER TABLE ventas_agentes ADD COLUMN IF NOT EXISTS reintentos INT NOT NULL DEFAULT 0;
