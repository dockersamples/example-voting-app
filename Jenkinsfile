pipeline {
    agent none
    options {
        skipDefaultCheckout()
        disableConcurrentBuilds()
        timeout(time: 50, unit: 'MINUTES')
    }
    parameters {
        choice(name: 'TARGET_PLATFORM', choices: ['linux/arm64', 'linux/amd64'], description: 'Use a matching native trusted agent')
        string(name: 'IPAM_PREFIX', defaultValue: '', description: 'Optional unused IPv4 prefix, e.g. 10.203.120')
        booleanParam(name: 'SEED', defaultValue: false, description: 'Run the isolated 3,000-vote seed check')
        booleanParam(name: 'PUBLISH', defaultValue: false, description: 'Request a separately approved registry publication')
        choice(name: 'REGISTRY', choices: ['ghcr.io', 'docker.io'], description: 'Approved publishing destination')
        string(name: 'DOCKERHUB_NAMESPACE', defaultValue: '', description: 'Authorized Docker Hub account or organization')
    }
    stages {
        stage('Trusted branch validation') {
            when {
                beforeAgent true
                not { changeRequest() }
            }
            agent { label "trusted-voting-docker && ${params.TARGET_PLATFORM == 'linux/arm64' ? 'arm64' : 'amd64'}" }
            environment {
                CI_PLATFORM = "${params.TARGET_PLATFORM}"
                CI_IPAM_PREFIX = "${params.IPAM_PREFIX}"
                CI_REPORTS = "ci-artifacts/${BUILD_NUMBER}"
                CI_SEED = "${params.SEED ? '1' : '0'}"
            }
            stages {
                stage('Checkout') { steps { checkout scm } }
                stage('Environment validation') {
                    steps {
                        sh 'bash ci/install-scout.sh'
                        sh 'python3 ci/run.py environment'
                    }
                }
                stage('Source code validation') { steps { sh 'python3 ci/run.py source' } }
                stage('Application testing') { steps { sh 'python3 ci/run.py test' } }
                stage('Docker Compose validation') { steps { sh 'python3 ci/run.py compose' } }
                stage('Docker image builds') { steps { sh 'python3 ci/run.py build' } }
                stage('Security scanning') { steps { sh 'python3 ci/run.py scan' } }
                stage('Integration testing') { steps { sh 'python3 ci/run.py integration' } }
                stage('SBOM generation') { steps { sh 'python3 ci/run.py sbom' } }
                stage('Security policy evaluation') { steps { sh 'python3 ci/run.py policy' } }
                stage('Optional image publishing') {
                    when {
                        beforeInput true
                        expression { params.PUBLISH }
                    }
                    input {
                        message 'Publish the validated commit to the selected registry?'
                        submitter 'voting-release-approvers'
                    }
                    steps {
                        script {
                            def credentialId = params.REGISTRY == 'ghcr.io' ? 'voting-app-ghcr' : 'voting-app-dockerhub'
                            def namespace = params.REGISTRY == 'ghcr.io' ? 'alfabarry29' : params.DOCKERHUB_NAMESPACE
                            withEnv(["CI_REGISTRY=${params.REGISTRY}", "CI_REGISTRY_NAMESPACE=${namespace}", 'CI_PUBLISH_APPROVED=1']) {
                                withCredentials([usernamePassword(credentialsId: credentialId, usernameVariable: 'CI_REGISTRY_USER', passwordVariable: 'CI_REGISTRY_TOKEN')]) {
                                    sh 'set +x; python3 ci/run.py publish'
                                }
                            }
                        }
                    }
                }
                stage('Test and security report archiving') {
                    steps { echo 'The stage post action archives evidence even when a check fails.' }
                }
            }
            post {
                always {
                    archiveArtifacts append: false, allowEmptyArchive: true, fingerprint: true, artifacts: "ci-artifacts/${BUILD_NUMBER}/**/*"
                }
            }
        }
    }
}
