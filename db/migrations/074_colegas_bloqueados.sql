-- 074: lista negra de colegas (beta 3-nov-2026: «hay colegas con los que no me gusta trabajar»).
-- El agente bloquea a un colega desde un contacto que abrió (Guardados › Contactos). Desde ese
-- momento no le salen sus inmuebles ni sus pedidos (busqueda._candidatos, compradores, encargos,
-- alertas, inventario). La llave de ese contacto se devuelve si lo bloquea dentro de las 24 h
-- siguientes a abrirlo, máximo 2 veces al mes (colegas_service).

CREATE TABLE IF NOT EXISTS colegas_bloqueados (
    id              SERIAL PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES chat_users(id) ON DELETE CASCADE,
    telefono_10     VARCHAR(10) NOT NULL,
    nombre          TEXT,
    agencia         TEXT,
    desbloqueo_id   INTEGER REFERENCES desbloqueos(id) ON DELETE SET NULL,
    llave_devuelta  BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, telefono_10)
);

CREATE INDEX IF NOT EXISTS colegas_bloqueados_user_idx ON colegas_bloqueados (user_id);
