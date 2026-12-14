-- Две раздельные базы (п. 4.8.1 ТЗ):
--   identity  - учётные записи, приглашения, согласия, исходные ответы;
--   analytics - только обезличенные данные, без идентификаторов пользователей.
\getenv identity_password IDENTITY_DB_PASSWORD
\getenv analytics_password ANALYTICS_DB_PASSWORD
\getenv admin_password POSTGRES_PASSWORD

SELECT (:'identity_password' ~ '^[A-Za-z0-9]+$'
    AND :'analytics_password' ~ '^[A-Za-z0-9]+$'
    AND :'identity_password' <> :'analytics_password'
    AND :'identity_password' <> :'admin_password'
    AND :'analytics_password' <> :'admin_password') AS valid_passwords \gset

\if :valid_passwords
CREATE ROLE interviewer_identity LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'identity_password';
CREATE ROLE interviewer_analytics LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'analytics_password';
\else
DO $$ BEGIN
  RAISE EXCEPTION 'Set distinct PostgreSQL passwords and use letters and digits for the application passwords';
END $$;
\endif

CREATE DATABASE identity OWNER interviewer_identity;
CREATE DATABASE analytics OWNER interviewer_analytics;
REVOKE ALL ON DATABASE identity, analytics, postgres, template1 FROM PUBLIC;

\connect analytics
CREATE EXTENSION IF NOT EXISTS vector;
