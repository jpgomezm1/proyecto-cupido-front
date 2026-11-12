-- ============================================================================
-- MIGRACIÓN 083: Vista de constructora (piloto Conaltura, nov-2026)
-- Una cuenta de la app (chat_users, correo y contraseña) puede ser de una constructora: ve su inventario
-- y los pedidos que le encajan con contacto (constructora_service). Su inventario sale con su logo y su
-- contacto no gasta llave. Aditiva.
-- El portal propio de la migración 037 (constructora_users/sessions) quedó sin uso.
-- ============================================================================

ALTER TABLE chat_users ADD COLUMN IF NOT EXISTS constructora_id INTEGER REFERENCES constructoras(id);
CREATE INDEX IF NOT EXISTS idx_chat_users_constructora ON chat_users(constructora_id) WHERE constructora_id IS NOT NULL;

ALTER TABLE constructoras ADD COLUMN IF NOT EXISTS logo_url TEXT;

COMMENT ON COLUMN chat_users.constructora_id IS 'Cuenta de una constructora (vista /constructora): no es un agente';

-- La constructora de la migración 037 pasa a ser la del piloto.
UPDATE constructoras SET nombre = 'Conaltura', logo_url = '/marcas/conaltura.png', nit = NULL,
       contacto_email = NULL
 WHERE id = 1 AND nombre = 'Conaltura (DEMO)';
