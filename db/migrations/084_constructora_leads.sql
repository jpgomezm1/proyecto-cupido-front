-- ============================================================================
-- MIGRACIÓN 084: En qué va cada lead de una constructora (piloto Conaltura, nov-2026)
-- Un lead es un pedido que encaja con alguna tipología de sus proyectos (constructora_service).
-- Estados: nuevo · contactado · interesado · descartado. Aditiva.
-- ============================================================================

CREATE TABLE IF NOT EXISTS constructora_leads (
    constructora_id INTEGER NOT NULL REFERENCES constructoras(id) ON DELETE CASCADE,
    pedido_id       INTEGER NOT NULL REFERENCES pedidos(id) ON DELETE CASCADE,
    estado          VARCHAR(20) NOT NULL DEFAULT 'nuevo'
                    CHECK (estado IN ('nuevo', 'contactado', 'interesado', 'descartado')),
    nota            TEXT,
    actualizado_por INTEGER REFERENCES chat_users(id),
    actualizado_at  TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (constructora_id, pedido_id)
);
