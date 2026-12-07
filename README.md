
# Vote Application – Pull Request CI

## Purpose

This repository contains a GitHub Actions check for the Docker Voting App's `vote` application.

The check verifies that the application image can build, start, and serve an HTTP request successfully.

## CI workflow

Workflow: `.github/workflows/vote-smoke-test.yml`

The workflow:

1. Runs on pull request creation, updates, and reopening.
2. Uses a GitHub-hosted `ubuntu-24.04` runner.
3. Checks out the proposed pull request code.
4. Builds `./vote/Dockerfile` using `./vote` as its build context.
5. Starts a container from the default final image stage.
6. Publishes container port 80 to host port 18080.
7. Retries HTTP GET requests to `/` for up to 60 seconds.
8. Requires HTTP 200 to pass.
9. Prints container logs on failure and removes the test container.

## Reproduce locally

From the repository root:

```bash
docker build -t vote-assessment:test -f ./vote/Dockerfile ./vote

docker run -d \
  --name vote-assessment \
  -p 18080:80 \
  vote-assessment:test

curl -i http://localhost:18080/

docker logs vote-assessment

docker rm -f vote-assessment
```

Expected response: `HTTP 200 OK`.

## Assessment baseline

`63e9150ca17af4ed05880d4245e486481f73fcb4`

## Tool versions

Local development environment:

- Ubuntu 24.04.4 LTS (WSL2)
- Docker Engine 29.8.0
- Docker Buildx 0.37.0
- Docker Compose 5.5.1

GitHub Actions runner and Docker versions are printed in the workflow logs.

The tested pull request commit SHA is also printed in the workflow logs.

## Limitation

This smoke test verifies only that the vote application starts and serves its root page. It does not test vote submission, Redis connectivity, or the complete multi-service application.
