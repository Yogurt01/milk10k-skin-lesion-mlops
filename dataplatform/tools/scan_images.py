"""Scan the platform's images with Trivy (make scan-images; the Image scan stage of ci/Jenkinsfile runs the same).

Trivy runs as a sibling container on the host Docker daemon, pinned by digest, with a 1 GiB memory limit and its
databases in the named volume trivy-cache. It uses the host's network (--network host, the default): on the default
bridge network, lookups from the container timed out on this laptop and the database registry was reached over IPv6,
which has no route here; the host's resolver and routes work. The databases are refreshed once per run, then every
image is scanned with the updates skipped, one image at a time. Local images are read from the daemon; the third-party
images we only pin (--remote: MinIO, Debezium Connect) are read from the daemon when they are there, else pulled from
their registry.
Reports: <out>/<name>.json and <name>.txt per image, and summary.txt.

Policy (docs/image-scan.md, Policy): --fail-on none reports only; --fail-on critical fails on a CRITICAL
finding that has a fixed version and is not accepted in the ignore file. Images we build must fix such a finding;
for third-party images we only pin, each one is accepted in the ignore file with its reason (the fix has to come
from upstream), so they stay report-only. Each accepted finding names the CVE, the
image, the reason, the date it was added and an expiry at most 90 days later; an expired entry fails under
--fail-on critical and is a warning otherwise.

Exit codes: 0 done, 1 policy failure, 2 tool error, 3 an image is not built (the Jenkins stage marks it UNSTABLE).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

SEVERITIES = ("CRITICAL", "HIGH")
MAX_IGNORE_DAYS = 90


@dataclass
class Result:
    name: str
    ref: str
    status: str  # scanned, not built, error
    seconds: float = 0.0
    counts: Counter = field(default_factory=Counter)  # (severity, fixable) -> findings
    findings: list[dict] = field(default_factory=list)


def findings_of(report: dict) -> list[dict]:
    """One dict per finding (CVE in a package), from Trivy's JSON report."""
    rows = []
    for target in report.get("Results") or []:
        for vuln in target.get("Vulnerabilities") or []:
            rows.append({
                "id": vuln.get("VulnerabilityID", ""),
                "severity": vuln.get("Severity", "UNKNOWN"),
                "package": vuln.get("PkgName", ""),
                "installed": vuln.get("InstalledVersion", ""),
                "fixed": vuln.get("FixedVersion", ""),
                "target": target.get("Target", ""),
                "class": target.get("Class", ""),
            })  # fmt: skip
    return rows


def count(findings: list[dict]) -> Counter:
    return Counter((f["severity"], bool(f["fixed"])) for f in findings)


def load_ignores(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    import yaml  # only needed when the file exists

    entries = (yaml.safe_load(path.read_text()) or {}).get("ignores") or []
    for entry in entries:
        missing = {"id", "image", "reason", "added", "expires"} - set(entry)
        if missing:
            raise ValueError(f"ignore entry {entry.get('id', '?')}: missing {sorted(missing)}")
        added, expires = date.fromisoformat(str(entry["added"])), date.fromisoformat(str(entry["expires"]))
        if expires > added + timedelta(days=MAX_IGNORE_DAYS):
            raise ValueError(f"ignore entry {entry['id']}: expires more than {MAX_IGNORE_DAYS} days after it was added")
    return entries


def policy_failures(results: list[Result], ignores: list[dict], today: date) -> tuple[list[str], list[str]]:
    """(blocking findings, expired ignore entries) for --fail-on critical."""
    active = {(e["id"], e["image"]) for e in ignores if date.fromisoformat(str(e["expires"])) >= today}
    expired = [f"{e['id']} ({e['image']}, expired {e['expires']})" for e in ignores
               if date.fromisoformat(str(e["expires"])) < today]  # fmt: skip
    blocking = sorted({
        f"{r.name}: {f['id']} in {f['package']} {f['installed']} (fixed in {f['fixed']})"
        for r in results for f in r.findings
        if f["severity"] == "CRITICAL" and f["fixed"] and (f["id"], r.name) not in active
    })  # fmt: skip
    return blocking, expired


def table(result: Result) -> str:
    lines = [f"{result.name}  {result.ref}", f"status: {result.status}"]
    for sev in SEVERITIES:
        fixable, total = result.counts[(sev, True)], result.counts[(sev, True)] + result.counts[(sev, False)]
        lines.append(f"{sev}: {total} ({fixable} with a fixed version)")
    for f in sorted(result.findings, key=lambda f: (SEVERITIES.index(f["severity"]), f["id"], f["package"])):
        lines.append(f"  {f['severity']:<8} {f['id']:<20} {f['package']} {f['installed']} -> {f['fixed'] or '-'}"
                     f"  [{f['class']}: {f['target']}]")  # fmt: skip
    return "\n".join(lines) + "\n"


def summary(results: list[Result]) -> str:
    cols = f"{'CRITICAL':>8} {'fixable':>7} {'HIGH':>6} {'fixable':>7} {'seconds':>7}"
    head = f"{'image':<8} {'status':<10} {cols}  reference"
    lines = [head]
    for r in results:
        crit = r.counts[("CRITICAL", True)] + r.counts[("CRITICAL", False)]
        high = r.counts[("HIGH", True)] + r.counts[("HIGH", False)]
        lines.append(f"{r.name:<8} {r.status:<10} {crit:>8} {r.counts[('CRITICAL', True)]:>7} {high:>6}"
                     f" {r.counts[('HIGH', True)]:>7} {r.seconds:>7.0f}  {r.ref}")  # fmt: skip
    return "\n".join(lines) + "\n"


def trivy(args: argparse.Namespace, *cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "run", "--rm", "--network", args.network, "--memory", args.memory,
         "-v", f"{args.cache_volume}:/root/.cache/trivy",
         "-v", "/var/run/docker.sock:/var/run/docker.sock:ro", args.trivy, *cmd],
        capture_output=True, text=True,
    )  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--trivy", required=True, help="Trivy image, pinned by digest")
    parser.add_argument("--image", action="append", default=[], metavar="NAME=REF", help="local image")
    parser.add_argument("--remote", action="append", default=[], metavar="NAME=REF", help="image pulled by digest")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ignore-file", type=Path, default=Path("ci/trivyignore.yaml"))
    parser.add_argument("--fail-on", choices=("none", "critical"), default="none")
    parser.add_argument("--memory", default="1g")
    parser.add_argument("--cache-volume", default="trivy-cache")
    parser.add_argument("--network", default="host", help="docker network of the Trivy containers")
    args = parser.parse_args(argv)
    if "@sha256:" not in args.trivy:
        print("the Trivy image must be pinned by digest", file=sys.stderr)
        return 2
    try:
        ignores = load_ignores(args.ignore_file)
    except ValueError as exc:
        print(f"ignore file: {exc}", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)

    started = time.time()
    for flag in ("--download-db-only", "--download-java-db-only"):
        done = trivy(args, "image", flag, "--quiet")
        if done.returncode:  # one retry: a registry lookup can still time out once
            time.sleep(10)
            done = trivy(args, "image", flag, "--quiet")
        if done.returncode:
            print(f"database refresh ({flag}) failed:\n{done.stderr[-2000:]}", file=sys.stderr)
            return 2
    print(f"databases ready in {time.time() - started:.0f} s (volume {args.cache_volume})")

    results = []
    images = [(spec, "docker") for spec in args.image] + [(spec, "docker,remote") for spec in args.remote]
    for spec, source in images:
        name, ref = spec.split("=", 1)
        result = Result(name, ref, "scanned")
        if source == "docker" and subprocess.run(["docker", "image", "inspect", ref], capture_output=True).returncode:
            result.status = "not built"
            results.append(result)
            print(f"{name}: not built ({ref})")
            continue
        started = time.time()
        done = trivy(args, "image", "--image-src", source, "--scanners", "vuln", "--severity", ",".join(SEVERITIES),
                     "--skip-db-update", "--skip-java-db-update", "--format", "json", "--quiet", ref)  # fmt: skip
        result.seconds = time.time() - started
        if done.returncode:
            result.status = "error"
            print(f"{name}: Trivy exit {done.returncode}:\n{done.stderr[-2000:]}", file=sys.stderr)
        else:
            (args.out / f"{name}.json").write_text(done.stdout)
            result.findings = findings_of(json.loads(done.stdout))
            result.counts = count(result.findings)
        (args.out / f"{name}.txt").write_text(table(result))
        results.append(result)
        print(f"{name}: {result.status} in {result.seconds:.0f} s")

    text = summary(results)
    (args.out / "summary.txt").write_text(text)
    print(text, end="")
    if any(r.status == "error" for r in results):
        return 2
    blocking, expired = policy_failures(results, ignores, date.today())
    for line in expired:
        print(f"expired ignore entry: {line}")
    if args.fail_on == "critical":
        for line in blocking:
            print(f"blocking: {line}")
        if blocking or expired:
            return 1
    else:
        print(f"report only: {len(blocking)} CRITICAL findings with a fix would block under --fail-on critical")
    return 3 if any(r.status == "not built" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
