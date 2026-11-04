-- 077: referidos (beta 3-nov-2026). Quién invitó a cada agente. El link es /registro?ref=<pagina_slug>.
-- Al verificar su celular, quien invitó gana 200 Fyns y el invitado 100 (logros 'referido' e
-- 'invitado', con el tope mensual de Fyns), máximo 10 premios por mes (referidos_service).
ALTER TABLE chat_users ADD COLUMN IF NOT EXISTS referido_por INTEGER REFERENCES chat_users(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS chat_users_referido_por_idx ON chat_users (referido_por) WHERE referido_por IS NOT NULL;
