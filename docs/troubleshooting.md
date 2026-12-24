# Troubleshooting

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.

Common problems with the [Compose stack](compose-stack.md) on Ubuntu. Jenkins has its own list of pitfalls in
[ci/README.md](../ci/README.md#known-pitfalls-and-limitations), and the GKE test has its own in
[deploy/README.md](../deploy/README.md#quotas-and-other-risks).

| Problem | Check | What to look for |
|---|---|---|
| `make up` fails with "port is already allocated" | `ss -tlnp` | Something else listens on 127.0.0.1 port 8000, 9090, 3000 or 16686 (8081 for Jenkins; 8080 for nginx in the Compose profiles `proxy` and `lb`). Processes of other users, such as `docker-proxy`, are only named with `sudo` |
| `permission denied` on `/var/run/docker.sock` | `id -nG` | `docker` is missing: see [Docker without sudo](install-ubuntu.md#docker-without-sudo), then log in again |
| A container restarts or is unhealthy | `docker compose ps`, then `docker compose logs api` | The API waits for its model package; `/ready` explains a failed load |
| The Docker daemon misbehaves | `journalctl -u docker --since '-10 min' --no-pager` | Errors from `dockerd` (readable for members of the `adm` group or with `sudo`) |
| Out of memory, the machine slows down | `free -h`, `top -bn1 \| head -12` | `available` must leave room for the stack (about 2.4 GiB); otherwise close applications before `make up` ([memory-budget.md](memory-budget.md)) |
| Out of disk | `df -h /`, `docker system df` | Images and build cache take several GB. Remove only this project's images (`docker image ls milk10k-api`) |
