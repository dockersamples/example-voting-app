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

rsion
## Docker Vote Application Smoke Test

### What the check verifies

The GitHub Actions workflow at `.github/workflows/docker-smoke-test.yml` automatically runs when a pull request is opened or updated.

It uses a GitHub-hosted Ubuntu 24.04 runner to:

1. Check out the pull request code.
2. Build the Vote application using `vote/Dockerfile`.
3. Start the Docker container.
4. Map container port 80 to host port 8080.
5. Send an HTTP request to the application homepage.
6. Confirm that the application returns HTTP 200.
7. Collect container logs if the test fails and remove the container.

The workflow does not publish Docker images or deploy the application.

### How to run the test locally

From the repository root, run:

```bash
docker build -t vote-smoke-test -f vote/Dockerfile vote
docker run -d --name vote-smoke-test -p 8080:80 vote-smoke-test
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8080/
docker rm -f vote-smoke-test
```

The expected HTTP response is `200`.

### Limitation

This is a basic HTTP smoke test. It verifies that the Vote application image builds, starts and serves its homepage, but does not test voting functionality, Redis integration or the complete application stack.

### Assessment baseline and verification

- Required baseline commit: `63e9150ca17af4ed05880d4245e486481f73fcb4`
- Implementation commit: To be recorded after committing the changes.
- Tested pull request commit: To be recorded after the GitHub Actions run.

### Local tool versions

- Docker Desktop: 4.41.2
- Docker Engine: 28.1.1
- Docker Compose: v2.36.0-desktop.1
- Git: 2.51.0