-- Runs ONCE, on first start with an empty data volume, as the superuser against POSTGRES_DB
-- (docintel). Role passwords are read from the Docker secrets at that moment and stored in
-- the cluster: rotating a secret file later changes nothing until the volume is re-created
-- (or the password is changed with ALTER ROLE).
\set ON_ERROR_STOP on
\set owner_pw `cat /run/secrets/db_owner_password`
\set app_pw `cat /run/secrets/db_app_password`

-- docintel_owner owns the schemas and runs migrations; docintel_app is the runtime role.
CREATE ROLE docintel_owner LOGIN PASSWORD :'owner_pw';
CREATE ROLE docintel_app LOGIN PASSWORD :'app_pw';

REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;

-- Application database.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_textsearch;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
ALTER DATABASE docintel OWNER TO docintel_owner;
ALTER SCHEMA public OWNER TO docintel_owner;
REVOKE ALL ON DATABASE docintel FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE docintel TO docintel_app;
GRANT USAGE ON SCHEMA public TO docintel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE docintel_owner IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO docintel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE docintel_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO docintel_app;
-- Functions the owner creates are not callable by everyone; migrations GRANT EXECUTE per function.
ALTER DEFAULT PRIVILEGES FOR ROLE docintel_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- DBOS system database (workflow state). The owner creates its tables
-- (`dbos migrate -s <owner url>`); the app runs with run_migrations disabled.
CREATE DATABASE docintel_dbos OWNER docintel_owner;
REVOKE ALL ON DATABASE docintel_dbos FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE docintel_dbos TO docintel_app;
\c docintel_dbos
ALTER SCHEMA public OWNER TO docintel_owner;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA dbos AUTHORIZATION docintel_owner;
GRANT USAGE ON SCHEMA dbos TO docintel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE docintel_owner IN SCHEMA dbos
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO docintel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE docintel_owner IN SCHEMA dbos
  GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO docintel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE docintel_owner IN SCHEMA dbos
  GRANT EXECUTE ON FUNCTIONS TO docintel_app;
