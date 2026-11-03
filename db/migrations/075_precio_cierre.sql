-- 075: precio de cierre (beta 3-nov-2026: «qué bueno saber en cuánto se vendió»). Al marcar un
-- contacto como «Cerrado», el agente puede anotar en cuánto se cerró. Es opcional y privado: nunca
-- se muestra con su nombre ni con el inmueble; solo entra agregado a las cifras de mercado
-- (precio de cierre vs. precio pedido por zona) cuando haya suficientes.
ALTER TABLE contacto_seguimiento ADD COLUMN IF NOT EXISTS precio_cierre BIGINT
    CHECK (precio_cierre IS NULL OR precio_cierre BETWEEN 1000000 AND 100000000000);
ALTER TABLE contacto_seguimiento ADD COLUMN IF NOT EXISTS precio_cierre_at TIMESTAMPTZ;
