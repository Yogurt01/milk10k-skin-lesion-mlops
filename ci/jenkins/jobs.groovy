// The one pipeline job (Job DSL, run by JCasC at every start; CI-D1, CI-D11, P1-DEC-15).
// Public HTTPS repository, branch main only, no pull-request or fork discovery (a plain Pipeline job, not
// multibranch). The triggers (poll every 5 minutes, one scheduled build a day) are declared here and in the
// Jenkinsfile: Job DSL rewrites the job at every `make ci-up`, so without them here the job would have no timer
// after a start until a build had run the Jenkinsfile's `triggers` block.
pipelineJob('milk10k') {
    description('MILK10k pipeline: the Jenkinsfile of the main branch. Defined in ci/jenkins/jobs.groovy.')
    // Also declared in the Jenkinsfile; here so that it exists right after every Jenkins start (Job DSL rewrites the job).
    parameters {
        booleanParam('DEPLOY_GKE', false, 'Also deploy this build to the GKE test cluster, after an approval. Off for every normal build; see deploy/README.md.')
    }
    properties {
        disableConcurrentBuilds()
        pipelineTriggers {
            triggers {
                pollSCM {
                    scmpoll_spec('H/5 * * * *')
                }
                cron {
                    spec('H 2 * * *')
                }
            }
        }
    }
    definition {
        cpsScm {
            scm {
                git {
                    remote {
                        url('https://github.com/Yogurt01/milk10k-skin-lesion-mlops.git')
                    }
                    branch('*/main')
                }
            }
            scriptPath('Jenkinsfile')
            lightweight(true)
        }
    }
}
