-- 072: correcciones de datos sin tocar la frescura del aviso.
--
-- trigger_actualizar_fecha pone fecha_actualizacion = NOW() en cada UPDATE de propiedades.
-- Para arreglos de datos derivados (alcobas leídas de nuevo, número del agente) no debe
-- cambiar. Antes se hacía con ALTER TABLE ... DISABLE TRIGGER, que bloquea TODA la tabla
-- hasta el commit (3-nov-2026: 17 min con la app sin poder leer inmuebles).
-- Ahora el script hace, dentro de su transacción:
--     SET LOCAL fynder.sin_fecha = '1';
-- y el trigger deja la fecha como estaba. Sin bloqueos y solo para esa transacción.
-- CREATE OR REPLACE FUNCTION no toma bloqueos sobre la tabla.

CREATE OR REPLACE FUNCTION actualizar_fecha_actualizacion() RETURNS trigger AS $$
BEGIN
    IF current_setting('fynder.sin_fecha', true) = '1' THEN
        RETURN NEW;
    END IF;
    NEW.fecha_actualizacion = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
