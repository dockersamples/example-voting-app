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

## Pull request smoke test

The workflow [`.github/workflows/vote-smoke-test.yml`](.github/workflows/vote-smoke-test.yml) runs one check on every pull request. It builds the `vote` image from the pull request's code and verifies that the container actually starts and serves its root page, which a successful `docker build` alone does not prove.

The check:

* Builds `./vote/Dockerfile` with `./vote` as the build context, using the default final stage
* Starts a container from the new image, publishing container port 80 to host port 8080
* Sends `GET /` with curl, retrying up to 30 times, 2 seconds apart (5 seconds per request), and passes only on HTTP 200
* Fails if there is still no connection or no HTTP 200 after the last retry (about 3.5 minutes at most)
* Prints the container's state and logs on failure, and always removes the container

It uses the `pull_request` trigger on a GitHub-hosted `ubuntu-24.04` runner with `contents: read` permission. It needs no secrets and does not push the image or deploy anything.

To rerun it, open the pull request's Checks tab and choose **Re-run jobs**, or push a new commit to the branch. To run the same test locally:

```shell
docker build -t vote-smoke:local -f ./vote/Dockerfile ./vote
docker run -d --name vote-smoke -p 127.0.0.1:8080:80 vote-smoke:local
curl -s -o /dev/null -w '%{http_code}\n' --retry 15 --retry-all-errors --retry-delay 2 http://127.0.0.1:8080/
docker rm -f vote-smoke
```

The `curl` command should print `200`.

Limitation: the check runs the `vote` container on its own, without Redis, and only requests `GET /`. It does not prove that casting a vote (`POST /`, which writes to Redis) or the rest of the stack works.

During development, the first local `curl` command used `--retry-connrefused` and printed `000`. Docker Desktop's port proxy accepts the connection before gunicorn is listening and then drops it, so curl did not retry. This was a problem in the check, not the app, and switching to `--retry-all-errors` fixed it. Running the workflow steps against a container that crashes on start failed as expected, with the startup error shown in the printed logs. No application change was needed.

Tested against baseline commit `63e9150ca17af4ed05880d4245e486481f73fcb4`; the final tested commit is the head of the `assessment-ci` pull request. Local run on macOS (arm64) with Docker 29.8.0, Buildx 0.37.0, curl 8.7.1 and git 2.50.1; the image runs Python 3.11.18 and gunicorn 27.0.1. In CI, the "Show tool versions" step prints the Docker and curl versions for each run.

## Notes

The voting application only accepts one vote per client browser. It does not register additional votes if a vote has already been submitted from a client.

This isn't an example of a properly architected perfectly designed distributed app... it's just a simple
example of the various types of pieces and languages you might see (queues, persistent data, etc), and how to
deal with them in Docker at a basic level.
