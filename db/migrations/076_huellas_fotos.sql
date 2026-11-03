-- 076: el mismo inmueble publicado por varios agentes (beta 3-nov-2026: «al cliente le salen cuatro
-- veces la misma propiedad»; «otro lo publica más barato y el dueño no lo autorizó»).
-- Huella de la foto de portada (dHash 16x16 = 256 bits, en hex) y el grupo al que pertenece: misma
-- huella (≤ 16 bits de diferencia), misma ciudad y área ±3 %. Lo calcula el worker
-- (duplicados_service); grupo = el id más bajo del grupo, NULL si no tiene gemelos.
-- Tabla aparte de propiedades (gotcha: nunca UPDATE masivo sobre propiedades).

CREATE TABLE IF NOT EXISTS propiedades_huella (
    propiedad_id  INTEGER PRIMARY KEY REFERENCES propiedades(id) ON DELETE CASCADE,
    imagen        TEXT NOT NULL,          -- la portada que se usó (si cambia, se recalcula)
    dhash         VARCHAR(64),            -- NULL si la imagen no se pudo leer
    grupo         INTEGER,
    calculada_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS propiedades_huella_grupo_idx ON propiedades_huella (grupo) WHERE grupo IS NOT NULL;
