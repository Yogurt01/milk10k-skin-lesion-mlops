"""Show that the registry rejects an incompatible change of a subject's schema (`make registry-reject-demo`).

Through the Confluent-compatible API (docs/stream-design.md, section 6): print the rule that applies, take the
latest schema of the subject, add a required field without a default (incompatible under BACKWARD: a reader on the
new schema cannot read old records), check it, try to register it (expect HTTP 409), then check the compatible
variant (the same field as an optional union with default null) without registering it. The subject's versions are
printed before and after; nothing is changed. Exit 0 only when the change was rejected and the versions are unchanged.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

CT = "application/vnd.schemaregistry.v1+json"


def call(url: str, method: str = "GET", body: dict | None = None) -> tuple[int, object]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": CT})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def with_field(schema: dict, field: dict) -> str:
    changed = dict(schema, fields=[*schema["fields"], field])
    return json.dumps(changed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("subject")
    parser.add_argument(
        "--registry", default=os.environ.get("REGISTRY_URL", "http://schema-registry:8080/apis/ccompat/v7")
    )
    args = parser.parse_args()
    base, subject = args.registry.rstrip("/"), args.subject

    print(f"global rule: {call(f'{base}/config')[1]}")
    print(f"rule for {subject}: {call(f'{base}/config/{subject}?defaultToGlobal=true')[1]}")
    _, before = call(f"{base}/subjects/{subject}/versions")
    print(f"versions before: {before}")
    _, latest = call(f"{base}/subjects/{subject}/versions/latest")
    schema = json.loads(latest["schema"])
    print(f"latest: version {latest['version']}, id {latest['id']}, {len(schema['fields'])} fields")

    incompatible = with_field(schema, {"name": "referral_code", "type": "string"})
    compatible = with_field(schema, {"name": "referral_code", "type": ["null", "string"], "default": None})

    status, result = call(
        f"{base}/compatibility/subjects/{subject}/versions/latest?verbose=true", "POST", {"schema": incompatible}
    )
    print(f"check: add required field referral_code (no default) -> HTTP {status} {json.dumps(result)}")
    status_register, result = call(f"{base}/subjects/{subject}/versions", "POST", {"schema": incompatible})
    print(f"register it -> HTTP {status_register} {json.dumps(result)}")
    status, result = call(f"{base}/compatibility/subjects/{subject}/versions/latest", "POST", {"schema": compatible})
    print(f"check: the same field as optional, default null -> HTTP {status} {json.dumps(result)} (not registered)")

    _, after = call(f"{base}/subjects/{subject}/versions")
    print(f"versions after: {after}")
    ok = status_register == 409 and after == before
    print("REJECTED as expected, subject unchanged" if ok else "UNEXPECTED: the change was not rejected")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
