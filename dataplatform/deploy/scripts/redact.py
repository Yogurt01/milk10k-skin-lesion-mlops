"""Run a command with its stdout and stderr passed through the redaction filter; exit with the command's code.

    python3 deploy/scripts/redact.py -- kubectl get pods -A      # in a session: r() { python3 ... -- "$@"; }
    python3 deploy/scripts/redact.py --init                      # once per laptop: write the values file
    some-command 2>&1 | python3 deploy/scripts/redact.py         # filter stdin only

Masked: the values in the values file (project id, project number, billing account, the laptop's public address),
GKE_PROJECT from dataplatform/.env, the home path, the user and host names, e-mail addresses (service accounts
too), private IPv4 addresses, OAuth access tokens and anything shaped like a billing account id.

The values file is DP_DATA_DIR/gke/redact.json (mode 600, outside the repository), or DP_REDACT_FILE. It maps a
placeholder to a value, e.g. {"<project-number>": "..."}. --init fills it from gcloud and prints the keys only.
Standard library only.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path

DATAPLATFORM = Path(__file__).resolve().parents[2]
PATTERNS = [
    (re.compile(r"ya29\.[0-9A-Za-z_\-.]+"), "<token>"),
    (re.compile(r"\b[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}\b"), "<billing>"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.(com|net|org|vn|io|dev)\b"), "<account>"),
    (
        re.compile(
            r"(?<![\d.])(10(\.\d{1,3}){3}|192\.168(\.\d{1,3}){2}|172\.(1[6-9]|2\d|3[01])(\.\d{1,3}){2})(?![\d.])"
        ),
        "<private-ip>",
    ),
]


def env_value(name: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    env = DATAPLATFORM / ".env"
    if env.is_file():
        for line in env.read_text().splitlines():
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip()
    return ""


def values_file() -> Path | None:
    if os.environ.get("DP_REDACT_FILE"):
        return Path(os.environ["DP_REDACT_FILE"])
    data = env_value("DP_DATA_DIR")
    return Path(data) / "gke" / "redact.json" if data else None


def load_pairs() -> list[tuple[str, str]]:
    """(value, placeholder), longest value first, so that a value inside a longer one is not masked half."""
    pairs: dict[str, str] = {}
    path = values_file()
    if path and path.is_file():
        for key, value in json.loads(path.read_text()).items():
            if value:
                pairs[str(value)] = key
    if env_value("GKE_PROJECT"):
        pairs.setdefault(env_value("GKE_PROJECT"), "<project>")
    home = str(Path.home())
    if len(home) > 1:
        pairs[home] = "~"
    for name, key in ((getpass.getuser(), "<user>"), (socket.gethostname(), "<host>")):
        if name and len(name) >= 4:  # a short name would mask ordinary words
            pairs.setdefault(name, key)
    return sorted(pairs.items(), key=lambda pair: -len(pair[0]))


def mask(text: str, pairs: list[tuple[str, str]]) -> str:
    for value, key in pairs:
        text = text.replace(value, key)
    for pattern, key in PATTERNS:
        text = pattern.sub(key, text)
    return text


def pump(source, sink, pairs) -> None:
    for raw in iter(source.readline, b""):
        sink.write(mask(raw.decode("utf-8", "replace"), pairs).encode())
        sink.flush()
    source.close()


def run(command: list[str]) -> int:
    pairs = load_pairs()
    try:
        child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        print(f"redact: command not found: {mask(command[0], pairs)}", file=sys.stderr)
        return 127
    threads = [
        threading.Thread(target=pump, args=(child.stdout, sys.stdout.buffer, pairs)),
        threading.Thread(target=pump, args=(child.stderr, sys.stderr.buffer, pairs)),
    ]
    for thread in threads:
        thread.start()
    try:
        code = child.wait()
    except KeyboardInterrupt:
        child.terminate()
        code = child.wait()
    for thread in threads:
        thread.join()
    return code


def quiet(command: list[str]) -> str:
    """Output of a gcloud call, kept out of the terminal; '' on failure."""
    result = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return result.stdout.strip() if result.returncode == 0 else ""


def init() -> int:
    path, project = values_file(), env_value("GKE_PROJECT")
    if not path or not project:
        print("redact: DP_DATA_DIR and GKE_PROJECT must be set in dataplatform/.env", file=sys.stderr)
        return 2
    values = {
        "<project>": project,
        "<project-number>": quiet(["gcloud", "projects", "describe", project, "--format=value(projectNumber)"]),
        "<billing>": quiet(
            ["gcloud", "billing", "projects", "describe", project, "--format=value(billingAccountName)"]
        ).removeprefix("billingAccounts/"),
        "<admin-ip>": quiet(["dig", "-4", "+short", "TXT", "o-o.myaddr.l.google.com", "@ns1.google.com"]).strip('"'),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    old = os.umask(0o077)
    try:
        path.write_text(json.dumps(values))
    finally:
        os.umask(old)
    path.chmod(0o600)
    print("redact: values file written; keys:", ", ".join(k for k, v in values.items() if v))
    missing = [k for k, v in values.items() if not v]
    if missing:
        print("redact: not found (not masked):", ", ".join(missing), file=sys.stderr)
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["--init"]:
        return init()
    if argv[:1] == ["--"]:
        if len(argv) < 2:
            print("redact: nothing to run after --", file=sys.stderr)
            return 2
        return run(argv[1:])
    if argv:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        return 2
    pairs = load_pairs()
    for line in sys.stdin.buffer:
        sys.stdout.write(mask(line.decode("utf-8", "replace"), pairs))
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
