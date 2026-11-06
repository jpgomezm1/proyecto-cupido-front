-- 080: «¿Olvidaste tu clave?» autogestionado (6-nov-2026).
-- El agente escribe su correo o su celular en /recuperar-clave y le llega un código de 6 dígitos
-- por WhatsApp (solo si el celular está verificado: un número auto-declarado no prueba nada) y por
-- correo. Con el código pone una clave nueva; se cierran sus sesiones web anteriores.
-- El código se guarda solo como hash, vence a los 15 minutos y admite 5 intentos.

CREATE TABLE IF NOT EXISTS codigos_clave (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES chat_users(id) ON DELETE CASCADE,
    codigo_hash VARCHAR(64) NOT NULL,
    canales TEXT NOT NULL DEFAULT '',          -- 'whatsapp,correo': por dónde salió
    intentos SMALLINT NOT NULL DEFAULT 0,
    ip VARCHAR(64),
    expira_at TIMESTAMPTZ NOT NULL,
    usado_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_codigos_clave_user ON codigos_clave(user_id, created_at DESC);
