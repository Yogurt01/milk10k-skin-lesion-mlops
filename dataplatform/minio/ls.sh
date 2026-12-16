#!/usr/bin/env bash
# Bucket listing for evidence and screenshots (`make -C dataplatform lake-ls`), as the MinIO user "lake".
# Runs on the MinIO server image (bash, coreutils, mc; no grep). Credentials come from the environment only.
set -euo pipefail
: "${LAKE_S3_ACCESS_KEY:?}" "${LAKE_S3_SECRET_KEY:?}"
export MC_CONFIG_DIR=/tmp/mc
export MC_HOST_lake="http://${LAKE_S3_ACCESS_KEY}:${LAKE_S3_SECRET_KEY}@minio:9000"
prefix="${1:-isic2018/task3/train}"

echo "== buckets (mc ls lake)"
mc ls lake
echo
echo "== size per bucket (mc du)"
mc du lake/raw
mc du lake/lakehouse
echo
echo "== image objects under raw/${prefix}/ (count, then the first 5)"
mc ls --recursive "lake/raw/${prefix}/" | wc -l
n=0  # print 5 lines and read the rest (head would close the pipe: SIGPIPE under pipefail)
while read -r line; do
  n=$((n + 1))
  if [ "${n}" -le 5 ]; then echo "${line}"; fi
done < <(mc ls "lake/raw/${prefix}/")
echo
echo "== package sidecar files (raw/_manifests/${prefix}/)"
mc ls "lake/raw/_manifests/${prefix}/"
echo
echo "== bronze table data files (lakehouse/warehouse/bronze/)"
mc ls --recursive lake/lakehouse/warehouse/bronze/ | while read -r line; do
  case "${line}" in *"/data/"*) echo "${line}" ;; esac
done
