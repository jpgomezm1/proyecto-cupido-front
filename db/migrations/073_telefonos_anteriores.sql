-- 073: números anteriores de un agente (beta 3-nov-2026: Luis tenía su inventario en dos líneas
-- de WhatsApp que Meta le bloqueó). El agente los declara en Mi cuenta › Perfil; el admin los
-- aprueba (ya no reciben WhatsApp, así que no se pueden verificar con código) y al aprobar se pasa
-- al número activo lo que estaba a nombre del viejo: dueño, contacto y pedidos
-- (telefonos_service.aprobar). Lo que llegue después desde los grupos con un número aprobado
-- entra a nombre del activo (cupido_manager).

CREATE TABLE IF NOT EXISTS telefonos_anteriores (
    id           SERIAL PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES chat_users(id) ON DELETE CASCADE,
    telefono_10  VARCHAR(10) NOT NULL,
    estado       VARCHAR(12) NOT NULL DEFAULT 'pendiente'
                 CHECK (estado IN ('pendiente', 'aprobado', 'rechazado')),
    inmuebles    INTEGER NOT NULL DEFAULT 0,   -- cuántos tenía a su nombre al pedirlo (contexto para el admin)
    movidos      JSONB,                        -- lo que se pasó al aprobar
    resuelto_por TEXT,
    resuelto_at  TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Un número viejo solo puede quedar aprobado para un agente.
CREATE UNIQUE INDEX IF NOT EXISTS telefonos_anteriores_aprobado_uq
    ON telefonos_anteriores (telefono_10) WHERE estado = 'aprobado';
CREATE UNIQUE INDEX IF NOT EXISTS telefonos_anteriores_user_tel_uq
    ON telefonos_anteriores (user_id, telefono_10) WHERE estado <> 'rechazado';
