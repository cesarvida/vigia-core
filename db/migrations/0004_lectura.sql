-- Rol de solo lectura para la API, el servidor MCP y el agente: ve los datos de la blockchain, pero
-- no puede escribir ni leer los datos personales (esquema app). No puede iniciar sesión por sí
-- mismo: cada programa tendrá su usuario, que heredará sus permisos con GRANT vigia_lectura TO ...
CREATE SCHEMA IF NOT EXISTS morpho;

-- Los roles son de todo el servidor, no de una base de datos: puede que ya exista.
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vigia_lectura') THEN
    CREATE ROLE vigia_lectura NOLOGIN;
  END IF;
END $$;

GRANT USAGE ON SCHEMA public, morpho, aave TO vigia_lectura;
GRANT SELECT ON ALL TABLES IN SCHEMA public, morpho, aave TO vigia_lectura;
-- Y en las tablas y vistas que se creen después
ALTER DEFAULT PRIVILEGES IN SCHEMA public, morpho, aave GRANT SELECT ON TABLES TO vigia_lectura;
