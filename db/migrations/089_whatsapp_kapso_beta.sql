-- 089 · Invitaciones a la beta por WhatsApp (Kapso) e inbox en Admin › Ventas (dic-2026)
--
-- La línea de ventas deja de ser «copiar el mensaje y mandarlo a mano»: el worker manda la
-- plantilla aprobada por Meta en tandas (50 al día; L-V 8-18, sábado 8-12, domingo nada) a la
-- lista de ventas_agentes. Quien toca «Quiero mi acceso» recibe solo su link de registro de un
-- toque (su celular queda verificado, porque nos escribió desde él). Quien dice que no queda
-- 'excluido'. Todo lo que entra y sale queda en wa_hilos / wa_mensajes para el inbox del admin.
--
-- Modelo adaptado del inbox de Órbita (una persona = un hilo; el estado de un mensaje solo sube).

CREATE TABLE IF NOT EXISTS wa_hilos (
    id                   SERIAL PRIMARY KEY,
    telefono_10          VARCHAR(10) NOT NULL UNIQUE,   -- celular colombiano sin +57
    wa_id                VARCHAR(20),                   -- como lo manda Meta (57XXXXXXXXXX)
    nombre_perfil        TEXT,                          -- el nombre que tiene en WhatsApp
    kapso_conversation_id TEXT,
    ultimo_mensaje_at    TIMESTAMPTZ,
    ultimo_entrante_at   TIMESTAMPTZ,                   -- abre la ventana de 24 h para texto libre
    ultimo_saliente_at   TIMESTAMPTZ,
    ultimo_preview       TEXT,
    ultima_direccion     VARCHAR(3),                    -- 'in' | 'out'
    sin_leer             INTEGER NOT NULL DEFAULT 0,
    atendido_at          TIMESTAMPTZ,
    creado_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    actualizado_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_wa_hilos_ultimo ON wa_hilos (ultimo_mensaje_at DESC NULLS LAST);

CREATE TABLE IF NOT EXISTS wa_mensajes (
    id            BIGSERIAL PRIMARY KEY,
    hilo_id       INTEGER NOT NULL REFERENCES wa_hilos(id) ON DELETE CASCADE,
    wamid         TEXT UNIQUE,                          -- id de Meta (nulo mientras se envía)
    direccion     VARCHAR(3) NOT NULL CHECK (direccion IN ('in', 'out')),
    tipo          VARCHAR(16) NOT NULL DEFAULT 'text',  -- text, template, button, interactive, image, audio…
    texto         TEXT,
    plantilla     TEXT,                                 -- nombre de la plantilla, si fue una
    origen        VARCHAR(12),                          -- 'campana' (tanda), 'auto' (respuesta sola), 'manual' (admin)
    enviado_por   TEXT,
    estado        VARCHAR(10) NOT NULL DEFAULT 'pendiente'
                  CHECK (estado IN ('pendiente', 'enviado', 'recibido', 'entregado', 'leido', 'fallido')),
    estado_rank   SMALLINT NOT NULL DEFAULT 0,          -- pendiente 0, enviado/recibido 1, entregado 2, leído 3, fallido 4
    error         JSONB,
    ocurrido_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    entregado_at  TIMESTAMPTZ,
    leido_at      TIMESTAMPTZ,
    fallido_at    TIMESTAMPTZ,
    creado_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_wa_mensajes_hilo ON wa_mensajes (hilo_id, ocurrido_at);
CREATE INDEX IF NOT EXISTS idx_wa_mensajes_campana ON wa_mensajes (ocurrido_at) WHERE origen = 'campana';

-- Bandeja de entrada del webhook: idempotencia (Kapso reintenta) y para reprocesar si algo falló.
CREATE TABLE IF NOT EXISTS wa_eventos (
    id               BIGSERIAL PRIMARY KEY,
    idempotency_key  TEXT NOT NULL UNIQUE,
    evento           TEXT,
    payload          JSONB NOT NULL,
    estado           VARCHAR(10) NOT NULL DEFAULT 'recibido',   -- recibido, procesado, ignorado, error
    error            TEXT,
    recibido_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    procesado_at     TIMESTAMPTZ
);

-- La campaña: interruptor y tope que se cambian desde el admin sin redeploy.
CREATE TABLE IF NOT EXISTS beta_campana (
    id           SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    activa       BOOLEAN NOT NULL DEFAULT FALSE,
    tope_diario  INTEGER NOT NULL DEFAULT 50 CHECK (tope_diario BETWEEN 0 AND 500),
    actualizado_por TEXT,
    actualizado_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
INSERT INTO beta_campana (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

-- El embudo de cada agente de la lista.
ALTER TABLE ventas_agentes ADD COLUMN IF NOT EXISTS invitacion_at TIMESTAMPTZ;   -- salió la plantilla
ALTER TABLE ventas_agentes ADD COLUMN IF NOT EXISTS acepto_at     TIMESTAMPTZ;   -- tocó «Quiero mi acceso»
ALTER TABLE ventas_agentes ADD COLUMN IF NOT EXISTS registrado_at TIMESTAMPTZ;   -- creó su cuenta con el link
