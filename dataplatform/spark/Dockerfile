# syntax=docker/dockerfile:1
# Spark job image for the lake profile: official Spark 4.1.4 image (Scala 2.13, Java 17, Python 3), pinned by
# digest, plus the Iceberg runtime, the Iceberg AWS bundle (S3FileIO) and the PostgreSQL JDBC driver, each
# pinned by version and sha256, and boto3 (upload script) installed from requirements.txt with hash checking.
# Versions and sources: ../docs/versions.md.
FROM spark@sha256:040e86d283e691901993de44750ba6a37226272f6c551700b4e6a7389959e52f

ARG MAVEN=https://repo1.maven.org/maven2

USER root

ADD --checksum=sha256:3123c3798af642dd537230923548e013ef41cc28b6626e5225808cf5670a0f82 \
    ${MAVEN}/org/apache/iceberg/iceberg-spark-runtime-4.1_2.13/1.12.0/iceberg-spark-runtime-4.1_2.13-1.12.0.jar /opt/spark/jars/
ADD --checksum=sha256:dd7e49ffa4ac9b215bed846581991259e3aec9bb2fa08d6cec029c46cd66d957 \
    ${MAVEN}/org/apache/iceberg/iceberg-aws-bundle/1.12.0/iceberg-aws-bundle-1.12.0.jar /opt/spark/jars/
ADD --checksum=sha256:9776fca62dfc84f312d5c1aff9791f6f3cf56d518a8eca4a3a8dca7a95ef8881 \
    ${MAVEN}/org/postgresql/postgresql/42.7.15/postgresql-42.7.15.jar /opt/spark/jars/
RUN chmod 0644 /opt/spark/jars/iceberg-spark-runtime-4.1_2.13-1.12.0.jar \
        /opt/spark/jars/iceberg-aws-bundle-1.12.0.jar \
        /opt/spark/jars/postgresql-42.7.15.jar

COPY requirements.txt /tmp/requirements.txt
RUN python3 -m pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY conf/spark-defaults.conf conf/log4j2.properties /opt/spark/conf/

USER spark
