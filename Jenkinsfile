// MILK10k pipeline: test → build → deploy → smoke → parity → kubernetes (P1-CI-03..08, P1-CI-10). Research model, not a medical
// device. Runs on the Jenkins controller (ci/README.md). Triggers: pollSCM H/5 on main (P1-DEC-15) and a daily
// scheduled build (cron), declared below and in the job definition (ci/jenkins/jobs.groovy). Docker commands go to the
// host daemon and touch milk10k resources only.
// A failed deploy is not rolled back automatically (CI-D7): see ci/README.md for the manual rollback.
// Terraform checks (stage Terraform, scripts/ci_tf_check.sh) run after the tests: fmt, validate, tflint, never plan or apply.
// Then the same image goes to the local Kubernetes cluster with Helm (stage Kubernetes, scripts/k8s_deploy.sh): rolled
// back by Helm if it fails; skipped as UNSTABLE when the cluster is not running.
// Only when the build is started with DEPLOY_GKE=true: stage GKE deploy waits for an approval (the owner first writes a
// 1-hour token on the host), then pushes to the registry and deploys to the GKE test cluster (scripts/gke_ci.sh;
// deploy/README.md). Polling builds never wait and never touch GKE.
pipeline {
    agent any

    options {
        // The whole build, including the GKE stage's approval wait (each stage has its own, shorter timeout).
        timeout(time: 90, unit: 'MINUTES')
        timestamps()
        buildDiscarder(logRotator(numToKeepStr: '10'))
        disableConcurrentBuilds()
    }

    // A scheduled full build (tests, deploy, smoke test, parity, Kubernetes) once a day between 02:00 and 02:59 on
    // Jenkins' clock (UTC in this container). It runs only when the machine and Jenkins are on: a scheduled check, not
    // continuous monitoring. Both triggers are declared here and in ci/jenkins/jobs.groovy with the same specs: Job DSL
    // rewrites the job at every `make ci-up` from jobs.groovy, and a build then sets the job's triggers from this
    // block, so listing both in each place keeps the job the same whichever of the two wrote it last.
    triggers {
        pollSCM('H/5 * * * *')
        cron('H 2 * * *')
    }

    // Also declared in ci/jenkins/jobs.groovy, so the parameter exists from the first build after a restart.
    parameters {
        booleanParam(name: 'DEPLOY_GKE', defaultValue: false,
            description: 'Also deploy this build to the GKE test cluster, after an approval. Off for every normal build; see deploy/README.md.')
    }

    environment {
        // A fresh serving venv every build; packages come from the uv cache under JENKINS_HOME (ci/compose.yaml).
        UV_VENV_CLEAR = '1'
        // The one Python of this pipeline: the serving venv built by `make setup` (uv-managed CPython 3.12; the
        // Jenkins image has no python3). Every `python3` below (fetch_model.sh, smoke test, hygiene) is this one.
        PATH = "${env.WORKSPACE}/serving/.venv/bin:${env.PATH}"
        // The deployed API as seen from Jenkins once it is attached to the stack network (CI-D13).
        API_BASE_URL = 'http://api:8000'
        STACK_NETWORK = 'milk10k_default'
        // Containers of the deployed stack by label: `docker compose ps` would need the Grafana password to parse
        // compose.yaml, so read-only checks use plain docker with Compose's labels.
        STACK_LABEL = 'com.docker.compose.project=milk10k'
    }

    stages {
        stage('Setup') {
            options { timeout(time: 10, unit: 'MINUTES') }
            steps {
                sh '''
                    rm -rf reports training/sample/images training/sample/sample_metadata.csv
                    mkdir -p reports
                    env -u MILK10K_DATA_DIR make setup
                    echo "python3 for this build: $(command -v python3) ($(python3 --version))"
                '''
            }
        }

        stage('Test') {
            options { timeout(time: 15, unit: 'MINUTES') }
            parallel {
                stage('Unit tests') {
                    steps {
                        // Fast tests only (no model package, no dataset); fails below 90 % coverage (COV_MIN).
                        sh 'env -u MILK10K_DATA_DIR make test-report'
                    }
                    post {
                        always { junit testResults: 'reports/junit.xml' }
                    }
                }
                stage('Lint') {
                    steps { sh 'make lint' }
                }
                stage('Hygiene') {
                    // P1-CI-08: no data, images, weights or secrets in the index or among untracked files.
                    steps { sh 'make hygiene' }
                }
            }
        }

        stage('Terraform') {
            // Static checks of deploy/terraform (scripts/ci_tf_check.sh): fmt -check, init without a backend and with the
            // committed lock file, validate, tflint. Never plan or apply; no credential is bound here.
            options { timeout(time: 5, unit: 'MINUTES') }
            steps {
                script {
                    def rc = sh(returnStatus: true, script: 'scripts/ci_tf_check.sh')
                    if (rc == 3) {
                        unstable('Terraform: the checks could not run (tool missing or download host unreachable); not a pass')
                    } else if (rc != 0) {
                        error("Terraform: checks failed (exit ${rc}, see the log)")
                    }
                }
            }
        }

        stage('Build') {
            options { timeout(time: 15, unit: 'MINUTES') }
            steps {
                script {
                    def sha = sh(returnStdout: true, script: 'git rev-parse --short=7 HEAD').trim()
                    env.API_IMAGE_TAG = "${env.BUILD_NUMBER}-${sha}"
                }
                // No registry (CI-D3): the image stays local as milk10k-api:<build>-<sha7>.
                sh '''
                    start=$(date +%s)
                    docker build -t "milk10k-api:${API_IMAGE_TAG}" serving
                    echo "build: milk10k-api:${API_IMAGE_TAG} in $(( $(date +%s) - start )) s"
                    docker image inspect "milk10k-api:${API_IMAGE_TAG}" --format 'image {{.Id}} size {{.Size}} bytes'
                '''
            }
        }

        stage('Deploy') {
            options { timeout(time: 10, unit: 'MINUTES') }
            steps {
                // The model package: the read-only CI copy, verified, never downloaded (CI-D4).
                sh 'scripts/fetch_model.sh --check "$MODEL_HOST_DIR"'
                // Compose project milk10k from this workspace; the Grafana password from the Jenkins credential, the
                // same at every deploy (CI-D18); ports stay on 127.0.0.1 (compose.yaml).
                withCredentials([string(credentialsId: 'grafana-admin-password', variable: 'GRAFANA_ADMIN_PASSWORD')]) {
                    sh 'docker compose up -d --no-build --wait --wait-timeout 180'
                }
                // Attach Jenkins to the stack network (skipped if already attached), then wait for /ready.
                sh '''
                    self=$(cat /etc/hostname)
                    if docker inspect "$self" --format '{{json .NetworkSettings.Networks}}' | grep -q "\\"$STACK_NETWORK\\""; then
                        echo "already attached to $STACK_NETWORK"
                    else
                        docker network connect "$STACK_NETWORK" "$self" && echo "attached to $STACK_NETWORK"
                    fi
                    timeout 120 sh -c 'until curl -fsS "$API_BASE_URL/ready"; do sleep 2; done'; echo
                    api=$(docker ps -q --filter label="$STACK_LABEL" --filter label=com.docker.compose.service=api)
                    docker inspect "$api" --format 'api container image: {{.Config.Image}}'
                    docker ps --filter label="$STACK_LABEL" --format 'table {{.Names}}\\t{{.Image}}\\t{{.Status}}' | tee reports/deploy-ps.log
                '''
            }
        }

        stage('Smoke') {
            options { timeout(time: 5, unit: 'MINUTES') }
            steps {
                sh '''#!/bin/bash -e
                    set -o pipefail
                    make smoke 2>&1 | tee reports/smoke.log
                '''
            }
        }

        stage('Parity') {
            options { timeout(time: 15, unit: 'MINUTES') }
            steps {
                // The 6 sample lesions from the read-only dataset mount (P1-BSH-03; files gitignored, deleted below,
                // never archived), then the HTTP parity test against the deployed image with the tolerance 0.002;
                // MILK10K_DATA_DIR unset and the 479-lesion test deselected (in `make test-container`, API-D10).
                sh 'make sample SAMPLE_DATA_DIR="$CI_DATASET_DIR"'
                sh 'REQUIRE_MODEL_PACKAGE=1 PYTEST_ADDOPTS=-rP make test-container'
            }
            post {
                always { junit testResults: 'reports/junit-parity.xml' }
            }
        }

        stage('Kubernetes') {
            options { timeout(time: 15, unit: 'MINUTES') }
            environment {
                // 1 replica with a surge rollout next to the Compose stack (k8s/values-ci.yaml); the cluster's own
                // network, joined only for this stage.
                K8S_VALUES = 'k8s/values-ci.yaml'
                K8S_NETWORK = 'milk10k'
            }
            steps {
                // Kubeconfig of the ci-deployer ServiceAccount (one namespace), only inside this block.
                withCredentials([file(credentialsId: 'milk10k-kubeconfig', variable: 'KUBECONFIG')]) {
                    script {
                        sh '''
                            self=$(cat /etc/hostname)
                            if ! docker network inspect "$K8S_NETWORK" >/dev/null 2>&1; then
                                echo "no Docker network $K8S_NETWORK (cluster not created)"
                            elif docker inspect "$self" --format '{{json .NetworkSettings.Networks}}' | grep -q "\\"$K8S_NETWORK\\""; then
                                echo "already attached to $K8S_NETWORK"
                            else
                                docker network connect "$K8S_NETWORK" "$self" && echo "attached to $K8S_NETWORK"
                            fi
                        '''
                        // A stopped cluster is not a failed deploy: the build turns UNSTABLE, never silently green.
                        def reachable = sh(returnStatus: true, script: 'scripts/k8s_deploy.sh check')
                        if (reachable == 3) {
                            unstable('Kubernetes: the local cluster is not running, so this build was not deployed to it')
                        } else if (reachable != 0) {
                            error("Kubernetes: cluster check failed (exit ${reachable})")
                        } else {
                            sh 'scripts/k8s_deploy.sh load "$API_IMAGE_TAG"'
                            // Rolls back to the previous release if the new one does not become ready (red build).
                            sh 'scripts/k8s_deploy.sh deploy "$API_IMAGE_TAG"'
                            sh 'scripts/k8s_deploy.sh test "$API_IMAGE_TAG"'
                            sh 'scripts/k8s_deploy.sh cleanup'
                        }
                    }
                }
            }
            post {
                always { junit allowEmptyResults: true, testResults: 'reports/junit-parity-k8s.xml' }
            }
        }

        stage('GKE deploy') {
            // Opt-in. Runs also when the Kubernetes stage above was UNSTABLE (minikube stopped on purpose).
            when { expression { return params.DEPLOY_GKE == true } }
            // The approval wait (at most 15 min) holds this build's only executor; builds run one at a time anyway.
            options { timeout(time: 45, unit: 'MINUTES') }
            environment {
                // ca, token and minted_at, mounted read-only from ci/secrets/gke (ci/compose.yaml).
                GKE_CI_DIR = '/run/secrets/gke'
            }
            steps {
                // Static values only (masked in the console); the token never becomes a Jenkins credential.
                withCredentials([
                    string(credentialsId: 'gke-project', variable: 'GKE_PROJECT'),
                    string(credentialsId: 'gke-endpoint', variable: 'GKE_ENDPOINT'),
                    string(credentialsId: 'gke-image-repo', variable: 'GKE_IMAGE_REPO'),
                    string(credentialsId: 'gke-model-bucket', variable: 'GKE_MODEL_BUCKET'),
                ]) {
                    script {
                        // Empty static values (no GKE session prepared): stop before anyone is asked to approve.
                        sh 'scripts/gke_ci.sh check-static'
                        def promptEpoch = sh(returnStdout: true, script: 'date -u +%s').trim()
                        timeout(time: 15, unit: 'MINUTES') {
                            input message: "Deploy milk10k-api:${env.API_IMAGE_TAG} to GKE? First run make gke-ci-token on the host.",
                                ok: 'Deploy to GKE', submitter: 'admin'
                        }
                        // The token written after the prompt appeared, at most 10 minutes old.
                        sh "scripts/gke_ci.sh check-token ${promptEpoch}"
                        sh 'scripts/gke_ci.sh push "$API_IMAGE_TAG"'
                        sh 'scripts/gke_ci.sh deploy "$API_IMAGE_TAG"'
                        sh 'scripts/gke_ci.sh verify "$API_IMAGE_TAG"'
                    }
                }
            }
            post {
                always {
                    sh 'scripts/gke_ci.sh cleanup'
                    junit allowEmptyResults: true, testResults: 'reports/junit-parity-gke.xml'
                }
            }
        }
    }

    post {
        always {
            sh '''
                self=$(cat /etc/hostname)
                if docker inspect "$self" --format '{{json .NetworkSettings.Networks}}' | grep -q "\\"$STACK_NETWORK\\""; then
                    docker network disconnect "$STACK_NETWORK" "$self" && echo "detached from $STACK_NETWORK"
                else
                    echo "not attached to $STACK_NETWORK"
                fi
                if docker inspect "$self" --format '{{json .NetworkSettings.Networks}}' | grep -q '"milk10k"'; then
                    docker network disconnect milk10k "$self" && echo "detached from milk10k"
                fi
                api=$(docker ps -q --filter label="$STACK_LABEL" --filter label=com.docker.compose.service=api)
                if [ -n "$api" ]; then docker logs --tail 300 "$api" > reports/api.log 2>&1 || true; fi
                # Dataset licence: the sample lesion images never stay in the workspace and are never archived.
                rm -rf training/sample/images training/sample/sample_metadata.csv
                # Keep the 3 newest pipeline images; only milk10k-api:<build>-<sha7> tags, an image in use is kept.
                docker image ls milk10k-api --format '{{.Tag}}' | grep -E '^[0-9]+-[0-9a-f]{7}$' | sort -t- -k1,1nr \\
                    | tail -n +4 | while read -r tag; do
                        docker image rm "milk10k-api:$tag" || echo "kept milk10k-api:$tag (in use)"
                    done
            '''
            archiveArtifacts artifacts: 'reports/*.xml, reports/*.log', allowEmptyArchive: true
        }
    }
}
