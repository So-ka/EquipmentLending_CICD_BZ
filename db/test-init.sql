-- Runs once, when the test Postgres container initialises.
-- POSTGRES_DB already created items_test; add the second service database.
CREATE DATABASE loans_test OWNER lending;
