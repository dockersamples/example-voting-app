
pipeline {
    agent {
        label 'docker-buildkit'
    }

    environment {
        APP_NAME = 'voting-app'
    }

    parameters {
        choice(
            name: 'ENVIRONMENT',
            choices: ['development', 'testing', 'production'],
            description: 'Select deployment environment'
        )

        string(
            name: 'IMAGE_TAG',
            defaultValue: 'latest',
            description: 'Docker image tag'
        )
    }

    stages {
        stage('Check Agent Tools') {
            steps {
                sh '''
                    echo "Checking available tools..."
                    java -version
                    python3 --version
                    pip3 --version
                '''
            }
        }

        stage('Checkout') {
            steps {
                echo "Building branch: ${env.BRANCH_NAME}"
                sh '''
                    pwd
                    ls -la
                '''
            }
        }

        stage('Show Build Configuration') {
            steps {
                echo "Selected environment: ${params.ENVIRONMENT}"
                echo "Docker image tag: ${params.IMAGE_TAG}"
            }
        }

        stage('Inspect Repository') {
            steps {
                sh '''
                    echo "Repository structure:"
                    ls -la
                    echo "Dockerfiles:"
                    find . -name Dockerfile
                '''
            }
        }

        stage('Parallel Checks') {
            parallel {
                stage('Unit Tests') {
                    steps {
                        echo 'Running unit tests...'
                        sh 'python3 -m compileall -q vote'
                    }
                }

                stage('Lint') {
                    steps {
                        echo 'Running lint checks...'
                        sh 'python3 -m py_compile vote/*.py'
                    }
                }
            }
        }

        stage('Build and Push Vote Image') {
            when {
                branch 'main'
            }
            steps {
                withCredentials([
                    usernamePassword(
                        credentialsId: 'dockerhub-credentials',
                        usernameVariable: 'DOCKERHUB_USER',
                        passwordVariable: 'DOCKERHUB_TOKEN'
                    )
                ]) {
                    sh '''
                        set +x

                        export DOCKER_CONFIG="$WORKSPACE/.docker"
                        mkdir -p "$DOCKER_CONFIG"

                        AUTH=$(printf '%s' "$DOCKERHUB_USER:$DOCKERHUB_TOKEN" | base64 | tr -d '\\n')

                        printf '{"auths":{"https://index.docker.io/v1/":{"auth":"%s"}}}\\n' "$AUTH" \
                            > "$DOCKER_CONFIG/config.json"

                        trap 'rm -rf "$DOCKER_CONFIG"' EXIT

                        buildctl \
                          --addr unix:///run/user/1000/buildkit/buildkitd.sock \
                          build \
                          --frontend dockerfile.v0 \
                          --local context=vote \
                          --local dockerfile=vote \
                          --output type=image,name=docker.io/anuragk7/vote:${params.IMAGE_TAG},push=true
                    '''
                }
            }
        }

        stage('Approval') {
            when {
                branch 'main'
            }
            steps {
                input message: "Deploy to ${params.ENVIRONMENT}?",
                    ok: 'Approve'
            }
        }

        stage('Feature Branch Check') {
            when {
                not {
                    branch 'main'
                }
            }
            steps {
                echo "Running feature branch pipeline for ${env.BRANCH_NAME}"
                echo "Docker image push is skipped for feature branches."
            }
        }

        stage('Test') {
            steps {
                echo 'Running basic tests'
                sh '''
                    test -d vote
                    test -d result
                    test -d worker
                '''
                echo 'Project directory checks passed'
            }
        }

        stage('Archive') {
            steps {
                archiveArtifacts artifacts: 'README.md', fingerprint: true
            }
        }
    }

    post {
        success {
            echo 'Pipeline completed successfully!'
        }

        failure {
            echo 'Pipeline failed. Check the console output.'
        }

        always {
            echo 'Pipeline execution finished.'
        }
    }
}
