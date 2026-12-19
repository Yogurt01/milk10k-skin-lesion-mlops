# CI/CD with Jenkins

> **Research model, not a medical device.** Its output is not a diagnosis and must not be used for clinical decisions.

A local Jenkins runs the [Jenkinsfile](../Jenkinsfile) on every push to `main`. It has its own Compose project,
`milk10k-ci`, with the UI on http://127.0.0.1:8081. It is configured as code (plugins, Configuration as Code, the
job), so it is recreated from the repository alone. This page summarises what the pipeline does and what was seen
running. Setup (`make ci-up`), the stages in detail, security notes and pitfalls are in
[ci/README.md](../ci/README.md).

## The pipeline

Jenkins polls `main` every 5 minutes. Each build goes through these stages:

1. Setup: the serving venv with uv.
2. Unit tests ‖ lint ‖ hygiene, in parallel. Coverage must be at least 90 %.
3. Terraform checks: format, validate and tflint, with no plan and no credential.
4. Build the API image, tagged `<build>-<sha7>`, with no registry.
5. Deploy it with Compose.
6. Smoke test.
7. Parity on the deployed API.
8. Kubernetes: the same image on the local minikube cluster, 1 replica. A deploy that does not become ready is
   rolled back by Helm. A stopped cluster makes the build UNSTABLE, not red.
9. GKE deploy: only in a build started with `DEPLOY_GKE=true`, and only after an approval.

Any failure skips every later stage. The `post` block cleans up anyway. The stage diagram is in
[architecture.md](architecture.md#3-cicd-and-deployment-flow); each stage's command and failure condition are in
[ci/README.md](../ci/README.md#the-pipeline).

A failed Compose deploy is not rolled back automatically. The pipeline keeps the newest 3 image tags, and the
rollback is one command ([ci/README.md](../ci/README.md#known-pitfalls-and-limitations)).

## Daily build

Besides polling, `cron('H 2 * * *')` in the `triggers` of the Jenkinsfile and of the job definition
[ci/jenkins/jobs.groovy](../ci/jenkins/jobs.groovy) starts one full build a day between 02:00 and 02:59 UTC
(Jenkins' clock), only while Jenkins is running. Build 31 was started by the timer at 02:51:02 UTC and took 59 s. It
ended unstable only because the local cluster was stopped; the tests had no failures.

## The GKE stage

The opt-in stage pushes the build's image to Artifact Registry and upgrades the Helm chart on GKE. It uses a 1-hour
token of a CI service account, minted while the build waits at the approval prompt; there is no key file. It ran once
for real, in build 22. That build went through approval, push, deploy, smoke and parity on a GKE Pod, and ended
UNSTABLE only because minikube was stopped on purpose. More in [cloud-gke.md](cloud-gke.md#second-run-jenkins-deploys-to-gke).

## Screenshots

| | |
|---|---|
| <a href="images/jenkins-pipeline.png"><img src="images/jenkins-pipeline.png" alt="Jenkins build 11 started by an SCM change: checkout, setup, test, build, deploy, smoke, parity, all green" width="240"></a> | Build 11, started by an SCM change: every stage green |
| <a href="images/jenkins-k8s-stage.png"><img src="images/jenkins-k8s-stage.png" alt="Jenkins build 15 started by an SCM change: every stage green including Kubernetes, whose steps check, load, deploy, test and cleanup all passed in 22 seconds" width="240"></a> | Build 15: the Kubernetes stage green in 22 s |
| <a href="images/ci-terraform-stage.png"><img src="images/ci-terraform-stage.png" alt="Jenkins build 26 started by an SCM change (polling): the Terraform stage green between Test and Build in 3 seconds; Kubernetes unstable because minikube was stopped, GKE deploy skipped" width="240"></a> | Build 26: the Terraform stage green in 3 s; Kubernetes unstable (minikube stopped), GKE skipped |
| <a href="images/ci-scheduled-build.png"><img src="images/ci-scheduled-build.png" alt="Jenkins build 31 started by timer at 02:51:02 UTC: took 59 seconds, tests with no failures; unstable only because the local cluster was stopped" width="240"></a> | Build 31, started by the timer |

The test report of a build is in [testing.md](testing.md#screenshot). The Kubernetes deploy, its rollback drill and
the GKE stage have their screenshots in [kubernetes.md](kubernetes.md#screenshots) and
[cloud-gke.md](cloud-gke.md#screenshots).
