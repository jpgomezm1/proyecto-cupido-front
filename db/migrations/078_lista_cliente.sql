-- 078: la lista del cliente como una playlist (5-nov-2026).
-- El agente ordena los inmuebles de su cliente y comparte UN link que siempre muestra la lista
-- actual: si quita o agrega uno, el link del cliente cambia solo. El link reusa
-- shared_property_selections (/compartir/propiedades/<share_id>), sin vencimiento.

ALTER TABLE cliente_inmuebles ADD COLUMN IF NOT EXISTS orden INTEGER;
ALTER TABLE clientes_agente ADD COLUMN IF NOT EXISTS lista_share_id VARCHAR(50);

-- Orden inicial: el de siempre (lo último guardado primero).
UPDATE cliente_inmuebles ci SET orden = o.n
FROM (SELECT cliente_id, propiedad_id,
             ROW_NUMBER() OVER (PARTITION BY cliente_id ORDER BY updated_at DESC) AS n
      FROM cliente_inmuebles) o
WHERE ci.cliente_id = o.cliente_id AND ci.propiedad_id = o.propiedad_id AND ci.orden IS NULL;
