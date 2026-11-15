-- 087 · Gastos de la operación y cuenta con el socio (15-nov-2026)
-- Todo lo causado desde el 11-jul-2026 se reparte por mitades: el socio debe el 50 %, menos lo que va pagando.
-- Los gastos con API (Anthropic, OpenAI) los carga el worker cada día; los fijos salen de gastos_recurrentes
-- (un cargo por mes); lo demás se agrega a mano en Admin › Gastos. Todo se lleva en pesos con la TRM del día.

CREATE TABLE IF NOT EXISTS trm_diaria (
    fecha DATE PRIMARY KEY,
    valor NUMERIC(12, 2) NOT NULL
);

CREATE TABLE IF NOT EXISTS gastos_recurrentes (
    id          SERIAL PRIMARY KEY,
    proveedor   VARCHAR(80)  NOT NULL,
    concepto    VARCHAR(200) NOT NULL,
    monto       NUMERIC(14, 2) NOT NULL DEFAULT 0,       -- 0 = falta confirmar el monto
    moneda      VARCHAR(3)   NOT NULL DEFAULT 'USD' CHECK (moneda IN ('USD', 'COP')),
    dia_cobro   SMALLINT     NOT NULL DEFAULT 1 CHECK (dia_cobro BETWEEN 1 AND 28),
    periodo     VARCHAR(10)  NOT NULL DEFAULT 'mensual' CHECK (periodo IN ('mensual', 'anual')),
    desde       DATE         NOT NULL DEFAULT DATE '2026-07-11',
    hasta       DATE,
    activo      BOOLEAN      NOT NULL DEFAULT TRUE,
    notas       TEXT,
    creado_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS gastos_operacion (
    id          SERIAL PRIMARY KEY,
    fecha       DATE         NOT NULL,
    proveedor   VARCHAR(80)  NOT NULL,
    concepto    VARCHAR(200) NOT NULL,
    monto_usd   NUMERIC(14, 4),                          -- NULL si se pagó en pesos
    monto_cop   NUMERIC(14, 0) NOT NULL,
    trm         NUMERIC(12, 2),
    -- api: facturación del proveedor · estimado: registro de uso propio · recurrente · manual
    origen      VARCHAR(12)  NOT NULL CHECK (origen IN ('api', 'estimado', 'recurrente', 'manual')),
    referencia  VARCHAR(120) UNIQUE,                     -- para actualizar sin duplicar (anthropic:2026-11-14, rec:3:2026-11)
    notas       TEXT,
    creado_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    actualizado_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_gastos_operacion_fecha ON gastos_operacion (fecha);

CREATE TABLE IF NOT EXISTS socio_pagos (
    id          SERIAL PRIMARY KEY,
    fecha       DATE           NOT NULL,
    monto_cop   NUMERIC(14, 0) NOT NULL CHECK (monto_cop > 0),
    nota        TEXT,
    creado_por  VARCHAR(120),
    creado_at   TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

-- Fijos conocidos al 15-nov-2026 (precio de lista; se corrigen desde el admin con la factura).
INSERT INTO gastos_recurrentes (proveedor, concepto, monto, moneda, dia_cobro, notas)
SELECT * FROM (VALUES
    ('Heroku', 'Dyno web Standard-1X (proyecto-cupido-backend)', 25, 'USD', 1, 'Precio de lista'),
    ('Heroku', 'Dyno worker Standard-1X (proyecto-cupido-backend)', 25, 'USD', 1, 'Precio de lista'),
    ('Heroku', 'Dyno web Basic (fynder-mcp)', 7, 'USD', 1, 'Precio de lista'),
    ('Heroku', 'Redis mini', 3, 'USD', 1, 'Precio de lista'),
    ('Neon', 'Base de datos de Fynder (su parte de la factura de la organización)', 12, 'USD', 1, 'Estimado: la factura es de toda la org'),
    ('UltraMSG', 'Instancia de WhatsApp', 39, 'USD', 1, 'Estimado (precio de lista): confírmalo con la factura')
) AS v(proveedor, concepto, monto, moneda, dia_cobro, notas)
WHERE NOT EXISTS (SELECT 1 FROM gastos_recurrentes);

-- Con periodo, inicio o estado propios (15-nov-2026, estimados: se corrigen en Admin › Gastos y socio).
INSERT INTO gastos_recurrentes (proveedor, concepto, monto, moneda, dia_cobro, periodo, desde, activo, notas)
SELECT * FROM (VALUES
    ('Twilio', 'SMS de respaldo para códigos', 5, 'USD', 1, 'mensual', DATE '2026-11-01', TRUE, 'Estimado: por uso, empezó en nov-2026'),
    ('Squarespace', 'Dominio getfynder.com', 20, 'USD', 11, 'anual', DATE '2026-07-11', TRUE, 'Estimado (precio de lista anual)'),
    ('Netlify', 'Frontend', 0, 'USD', 1, 'mensual', DATE '2026-07-11', FALSE, 'Plan gratis')
) AS v(proveedor, concepto, monto, moneda, dia_cobro, periodo, desde, activo, notas)
WHERE NOT EXISTS (SELECT 1 FROM gastos_recurrentes WHERE proveedor IN ('Twilio', 'Squarespace', 'Netlify'));
