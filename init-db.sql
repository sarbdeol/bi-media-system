-- Create separate databases for each microservice (Database-per-Service pattern)
CREATE DATABASE auth_db;
CREATE DATABASE media_db;
CREATE DATABASE sync_db;
CREATE DATABASE notification_db;

GRANT ALL PRIVILEGES ON DATABASE auth_db TO biprops;
GRANT ALL PRIVILEGES ON DATABASE media_db TO biprops;
GRANT ALL PRIVILEGES ON DATABASE sync_db TO biprops;
GRANT ALL PRIVILEGES ON DATABASE notification_db TO biprops;
