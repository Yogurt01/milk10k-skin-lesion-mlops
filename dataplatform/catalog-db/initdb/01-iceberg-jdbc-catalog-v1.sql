-- Iceberg JDBC catalog tables, schema version V1, for Apache Iceberg 1.12.0.
-- DDL copied from the Iceberg 1.12.0 source:
--   https://github.com/apache/iceberg/blob/apache-iceberg-1.12.0/core/src/main/java/org/apache/iceberg/jdbc/JdbcUtil.java
--   V0_CREATE_CATALOG_SQL, then V1_UPDATE_CATALOG_SQL (adds iceberg_type: V1 = views supported),
--   then CREATE_NAMESPACE_PROPERTIES_TABLE_SQL.
-- Column names metadata_location and previous_metadata_location come from
--   https://github.com/apache/iceberg/blob/apache-iceberg-1.12.0/core/src/main/java/org/apache/iceberg/BaseMetastoreTableOperations.java
--
-- Why here: Trino creates its JdbcCatalog with table creation switched off and requires these tables to exist;
-- with schema version V1 it would otherwise fail at start. Spark (jdbc.init-catalog-tables=true by default)
-- finds them and creates nothing. Runs once, when the catalog-db volume is first initialised.

CREATE TABLE iceberg_tables(catalog_name VARCHAR(255) NOT NULL,table_namespace VARCHAR(255) NOT NULL,table_name VARCHAR(255) NOT NULL,metadata_location VARCHAR(1000),previous_metadata_location VARCHAR(1000),PRIMARY KEY (catalog_name, table_namespace, table_name));

ALTER TABLE iceberg_tables ADD COLUMN iceberg_type VARCHAR(5);

CREATE TABLE iceberg_namespace_properties(catalog_name VARCHAR(255) NOT NULL,namespace VARCHAR(255) NOT NULL,property_key VARCHAR(255),property_value VARCHAR(1000),PRIMARY KEY (catalog_name, namespace, property_key));
