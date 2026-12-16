-- Trino step of the shared-catalog check (make -C dataplatform catalog-check), run between the two Spark steps
-- of spark/jobs/catalog_check.py: list and read the table Spark created, then create one for Spark to read.
SHOW TABLES FROM lake.smoke;

SELECT * FROM lake.smoke.created_by_spark;

CREATE OR REPLACE TABLE lake.smoke.created_by_trino (
    id integer,
    engine varchar,
    created_at timestamp(6) with time zone
);

INSERT INTO lake.smoke.created_by_trino VALUES (1, 'trino', current_timestamp);

SHOW TABLES FROM lake.smoke;
