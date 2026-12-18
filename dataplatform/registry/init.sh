#!/usr/bin/env bash
# Global compatibility rule BACKWARD for every subject, through the registry's Confluent-compatible API
# (docs/stream-design.md, section 6). Apicurio's default is NONE. Idempotent: PUT sets the same value again.
set -euo pipefail
: "${REGISTRY_URL:?REGISTRY_URL must be set}"
curl -fsS -X PUT -H 'Content-Type: application/vnd.schemaregistry.v1+json' \
    --data '{"compatibility":"BACKWARD"}' "$REGISTRY_URL/config" >/dev/null
echo "global compatibility: $(curl -fsS "$REGISTRY_URL/config")"
