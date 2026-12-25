"""Offline check of the Cloud Build configs in cloudbuild/ (make -C dataplatform cloud-build-check; no Google call).

Each config must: build one image with a pinned builder (by digest), name a Dockerfile and a target that exist,
tag the image in Artifact Registry with ${_GIT_SHA} and push it, declare every substitution it uses, log to Cloud
Logging only (needed with a user-managed service account) and fail on an unknown substitution. Two forms:

- classic: `gcr.io/cloud-builders/docker` runs `docker build`, and Cloud Build pushes the tag listed in `images:`;
- buildx: a pinned `docker` CLI image runs `sh -c` with `docker buildx build --push` on a pinned `moby/buildkit`
  builder (docker-container driver), so BuildKit pulls, unpacks and pushes without the builder host's daemon; no
  `images:` list (the host daemon never holds the image).

Exit 0 when every config passes, 1 otherwise, with one line per problem.
"""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "cloudbuild"
IMAGES = {"spark", "flink", "feast", "airflow"}
TOP_KEYS = {"steps", "images", "substitutions", "options", "timeout"}
BUILT_IN = {"PROJECT_ID"}
REGISTRY = re.compile(
    r"^\$\{_REGION\}-docker\.pkg\.dev/\$PROJECT_ID/\$\{_REPO\}/[a-z0-9.-]+:[A-Za-z0-9._-]+-\$\{_GIT_SHA\}$"
)
SUBST = re.compile(r"\$\{?([A-Z_][A-Z0-9_]*)\}?")


def _arg(args: list[str], name: str) -> str | None:
    for item in args:
        if item.startswith(f"--{name}="):
            return item.split("=", 1)[1]
    return None


def check_config(path: Path) -> list[str]:
    """Problems of one config file (empty list: it passes)."""
    problems: list[str] = []
    text = path.read_text()
    config = yaml.safe_load(text)
    name = path.stem
    if set(config) - TOP_KEYS:
        problems.append(f"{name}: unknown top-level keys {sorted(set(config) - TOP_KEYS)}")
    steps = config.get("steps") or []
    if len(steps) != 1:
        problems.append(f"{name}: expected one build step, found {len(steps)}")
        return problems
    step = steps[0]
    buildx = bool(re.fullmatch(r"docker@sha256:[0-9a-f]{64}", step.get("name", "")))
    if buildx:
        script = (step.get("args") or ["", ""])[1] if step.get("entrypoint") == "sh" else ""
        line = next((ln for ln in script.splitlines() if ln.strip().startswith("docker buildx build")), "")
        args = shlex.split(line)[3:] if line else []
        if not line or "--push" not in args:
            problems.append(f"{name}: the step does not run docker buildx build --push")
        if not re.search(r"--driver docker-container --driver-opt image=moby/buildkit@sha256:[0-9a-f]{64}", script):
            problems.append(f"{name}: the BuildKit builder is not a pinned moby/buildkit (docker-container driver)")
    else:
        if not re.fullmatch(r"gcr\.io/cloud-builders/docker@sha256:[0-9a-f]{64}", step.get("name", "")):
            problems.append(f"{name}: the builder is not pinned by digest")
        args = step.get("args") or []
        if not args or args[0] != "build":
            problems.append(f"{name}: the step does not run docker build")
    dockerfile, target, tag = _arg(args, "file"), _arg(args, "target"), _arg(args, "tag")
    context = args[-1] if args else None
    if not dockerfile or not (ROOT / dockerfile).is_file():
        problems.append(f"{name}: Dockerfile {dockerfile!r} not found")
    elif not target or not re.search(rf"^FROM .* AS {re.escape(target)}$", (ROOT / dockerfile).read_text(), re.M):
        problems.append(f"{name}: target {target!r} is not a stage of {dockerfile}")
    if context is None or not (ROOT / context).is_dir():
        problems.append(f"{name}: build context {context!r} is not a folder")
    if not tag or not REGISTRY.match(tag):
        expected = "<region>-docker.pkg.dev/$PROJECT_ID/<repo>/<name>:<tag>-${_GIT_SHA}"
        problems.append(f"{name}: tag {tag!r} is not {expected}")
    if buildx and "images" in config:
        problems.append(f"{name}: no images: list with buildx (BuildKit pushes the tag itself)")
    elif not buildx and config.get("images") != [tag]:
        problems.append(f"{name}: images: must list exactly the built tag (Cloud Build pushes it)")
    declared = set(config.get("substitutions") or {})
    # $$NAME is a shell variable escaped from Cloud Build, not a substitution
    used = set(SUBST.findall(re.sub(r"^\s*#.*$", "", text, flags=re.M).replace("$$", "")))
    if used - declared - BUILT_IN:
        problems.append(f"{name}: substitutions used but not declared: {sorted(used - declared - BUILT_IN)}")
    options = config.get("options") or {}
    if options.get("logging") != "CLOUD_LOGGING_ONLY":
        problems.append(f"{name}: options.logging must be CLOUD_LOGGING_ONLY")
    if options.get("substitutionOption") != "MUST_MATCH":
        problems.append(f"{name}: options.substitutionOption must be MUST_MATCH")
    if not re.fullmatch(r"\d+s", str(config.get("timeout", ""))):
        problems.append(f"{name}: timeout must be given in seconds, e.g. 1800s")
    return problems


def main() -> int:
    found = {p.stem: p for p in sorted(CONFIG_DIR.glob("*.yaml"))}
    problems = [f"missing config for {image}" for image in sorted(IMAGES - set(found))]
    for path in found.values():
        problems += check_config(path)
    for line in problems:
        print(line)
    if not problems:
        print(f"cloud build configs: {len(found)} checked, no problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
