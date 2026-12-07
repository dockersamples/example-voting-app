# Example Voting App

A simple distributed application running across multiple Docker containers.

## Getting started

Download [Docker Desktop](https://www.docker.com/products/docker-desktop) for Mac or Windows. [Docker Compose](https://docs.docker.com/compose) will be automatically installed. On Linux, make sure you have the latest version of [Compose](https://docs.docker.com/compose/install/).

This solution uses Python, Node.js, .NET, with Redis for messaging and Postgres for storage.

Run in this directory to build and run the app:

```shell
docker compose up
```

The `vote` app will be running at [http://localhost:8080](http://localhost:8080), and the `results` will be at [http://localhost:8081](http://localhost:8081).

Alternately, if you want to run it on a [Docker Swarm](https://docs.docker.com/engine/swarm/), first make sure you have a swarm. If you don't, run:

```shell
docker swarm init
```

Once you have your swarm, in this directory run:

```shell
docker stack deploy --compose-file docker-stack.yml vote
```

## Run the app in Kubernetes

The folder k8s-specifications contains the YAML specifications of the Voting App's services.

Run the following command to create the deployments and services. Note it will create these resources in your current namespace (`default` if you haven't changed it.)

```shell
kubectl create -f k8s-specifications/
```

The `vote` web app is then available on port 31000 on each host of the cluster, the `result` web app is available on port 31001.

To remove them, run:

```shell
kubectl delete -f k8s-specifications/
```

## Architecture

![Architecture diagram](architecture.excalidraw.png)

* A front-end web app in [Python](/vote) which lets you vote between two options
* A [Redis](https://hub.docker.com/_/redis/) which collects new votes
* A [.NET](/worker/) worker which consumes votes and stores them in…
* A [Postgres](https://hub.docker.com/_/postgres/) database backed by a Docker volume
* A [Node.js](/result) web app which shows the results of the voting in real time

## Notes

The voting application only accepts one vote per client browser. It does not register additional votes if a vote has already been submitted from a client.

This isn't an example of a properly architected perfectly designed distributed app... it's just a simple
example of the various types of pieces and languages you might see (queues, persistent data, etc), and how to
deal with them in Docker at a basic level.



---

# Pull Request CI Assessment

## Purpose

A GitHub Actions pull-request check that verifies the Docker vote application builds, starts, and successfully serves HTTP 200.

## Workflow

**File:** `.github/workflows/vote-smoke-test.yml`

The workflow:

1. Runs on pull request creation, updates, and reopening.
2. Uses a GitHub-hosted `ubuntu-24.04` runner.
3. Checks out the proposed pull-request code.
4. Builds the existing `./vote/Dockerfile` using `./vote` as the build context.
5. Builds the default final application image.
6. Starts a container from the newly built image.
7. Maps container port 80 to host port 18080.
8. Retries HTTP GET requests to `/` for up to 60 seconds.
9. Requires HTTP 200 for a successful check.
10. Captures container logs on failure and removes the test container.

## Local Verification

The following commands reproduce the smoke test locally:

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

**Verified result:** HTTP 200 OK from the vote application root endpoint.

## Assessment Baseline

`63e9150ca17af4ed05880d4245e486481f73fcb4`

## Implementation Commit

`11daf7a45af42d431fd890c1a2656d2c874b0762`

## Local Tool Versions

| Tool | Version |
|---|---|
| Ubuntu | 24.04.4 LTS (WSL2) |
| Docker Engine | 29.8.0 |
| Docker Buildx | 0.37.0 |
| Docker Compose | 5.5.1 |

GitHub Actions runner, Docker, Buildx, and curl versions are recorded in the workflow logs. The tested commit SHA is also printed.

## Limitation

This smoke test verifies application startup and the root HTTP endpoint only. It does not test vote submission, Redis connectivity, or the complete multi-service application stack.
