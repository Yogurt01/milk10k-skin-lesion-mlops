#!/usr/bin/env bash
# Register and run the Jenkins job milk10k-phase2 through the Jenkins REST API (make jenkins-phase2-*).
#   ci/jenkins_job.sh lint | register | build | status
# Credentials: JENKINS_USER and JENKINS_API_TOKEN from dataplatform/.env, written to a temporary netrc file (mode 600,
# removed on exit) for curl; never on a command line, never printed. With an API token Jenkins needs no CSRF crumb.
# JENKINS_URL defaults to the local Jenkins of the repository (http://127.0.0.1:8081).
# JENKINS_NO_AUTH=1 (validation against a throw-away Jenkins without security only): no token, a crumb instead.
set -euo pipefail
cd "$(dirname "$0")/.."

JOB=milk10k-phase2
URL=${JENKINS_URL:-http://127.0.0.1:8081}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl_args=(-sS --fail-with-body)

if [ "${JENKINS_NO_AUTH:-}" = 1 ]; then
    crumb=$(curl -sS --fail -c "$tmp/cookies" "$URL/crumbIssuer/api/json" |
        python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["crumbRequestField"] + ":" + d["crumb"])')
    curl_args+=(-b "$tmp/cookies" -H "$crumb")
else
    value() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -1; }
    user=$(value JENKINS_USER)
    token=$(value JENKINS_API_TOKEN)
    if [ -z "$user" ] || [ -z "$token" ]; then
        echo "set JENKINS_USER and JENKINS_API_TOKEN in dataplatform/.env (see .env.example)" >&2
        exit 1
    fi
    host=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.urlparse(sys.argv[1]).hostname)' "$URL")
    (umask 077 && printf 'machine %s login %s password %s\n' "$host" "$user" "$token" >"$tmp/netrc")
    unset token
    curl_args+=(--netrc-file "$tmp/netrc")
fi

case "${1:-}" in
lint)
    curl "${curl_args[@]}" -X POST -F "jenkinsfile=<ci/Jenkinsfile" "$URL/pipeline-model-converter/validate"
    echo
    ;;
register)
    repo=$(git remote get-url origin)
    case "$repo" in
    https://*) ;;
    *) echo "origin is not an https URL; Jenkins reads the public repository over https" >&2; exit 1 ;;
    esac
    sed "s|@REPO_URL@|$repo|" ci/phase2-job.xml >"$tmp/job.xml"
    if curl "${curl_args[@]}" -o /dev/null "$URL/job/$JOB/api/json" 2>/dev/null; then
        curl "${curl_args[@]}" -X POST -H 'Content-Type: application/xml' --data-binary "@$tmp/job.xml" \
            "$URL/job/$JOB/config.xml"
        echo "updated job $JOB ($URL/job/$JOB/)"
    else
        curl "${curl_args[@]}" -X POST -H 'Content-Type: application/xml' --data-binary "@$tmp/job.xml" \
            "$URL/createItem?name=$JOB"
        echo "created job $JOB ($URL/job/$JOB/)"
    fi
    ;;
build)
    curl "${curl_args[@]}" -X POST "$URL/job/$JOB/build"
    echo "build of $JOB queued ($URL/job/$JOB/)"
    ;;
status)
    curl "${curl_args[@]}" "$URL/job/$JOB/lastBuild/api/json?tree=number,result,building,duration" |
        python3 -c 'import json,sys; d=json.load(sys.stdin); print("{}: {} ({} s)".format(d["number"], d["result"] or "RUNNING", d["duration"] // 1000))'
    ;;
*)
    echo "usage: $0 lint | register | build | status" >&2
    exit 2
    ;;
esac
