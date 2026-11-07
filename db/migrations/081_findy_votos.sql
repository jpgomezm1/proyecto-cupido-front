-- 081: 👍/👎 en cada respuesta de Findy (6-nov-2026).
-- La primera semana no hubo ni un feedback dentro de la app (todo llegó por WhatsApp). Cada voto
-- queda ligado al mensaje, así se ve qué preguntó el agente y qué le contestó Findy.
-- Un voto por agente y mensaje; cambiarlo lo actualiza.

CREATE TABLE IF NOT EXISTS findy_votos (
    mensaje_id INTEGER NOT NULL REFERENCES mensajes_conversacion(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES chat_users(id) ON DELETE CASCADE,
    voto SMALLINT NOT NULL CHECK (voto IN (-1, 1)),
    motivo VARCHAR(40),                          -- el 👎: no_entendio, resultados, faltan_datos, lento, otro
    comentario TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (mensaje_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_findy_votos_fecha ON findy_votos(created_at DESC);
