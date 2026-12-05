# Example Voting App

A simple distributed application running across multiple Docker containers.

## Getting started

Download [Docker Desktop](https://www.docker.com/products/docker-desktop) for Mac or Windows. [Docker Compose](https://docs.docker.com/compose) will be automatically installed. On Linux, make sure you have the latest version of [Compose](https://docs.docker.com/compose/install/).

This solution uses Python, Node.js, .NET, with Redis for messaging and Postgres for storage.

Create the local PostgreSQL secret before starting the stack. Store only the password and an optional trailing newline. For an existing volume, use its current password. PostgreSQL applies the file to a new database during initialization and keeps the existing role password on subsequent starts.

```sh
mkdir -m 700 .secrets
```

Enter the password at the prompt. Bash and Zsh suppress terminal echo.

```sh
printf 'PostgreSQL password: '
read -rs pg_password
[ -n "$pg_password" ] && (umask 077; set -C; printf '%s\n' "$pg_password" > .secrets/postgres_password)
unset pg_password
test -s .secrets/postgres_password && chmod 0444 .secrets/postgres_password
```

The directory is Git-ignored and accessible only to its owner. Local Compose bind-mounts the file read-only, so the file needs read permission for the containers’ different non-root UIDs. Set `POSTGRES_PASSWORD_PATH` to use a file elsewhere with equivalent access controls.

```sh
docker compose up -d --build --wait
```

Vote is available at [localhost:8080](http://localhost:8080) and Result at [localhost:8081](http://localhost:8081). For source reloads and the Node inspector on loopback, use `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build --wait`. Add `--profile seed` only when you intend to populate that project's database. The separate prebuilt-image and Swarm examples use upstream demo images and their legacy credential setup. For the standalone prebuilt Compose file, set `POSTGRES_PASSWORD` in the calling environment. Use the existing database password when reusing a volume. The upstream prebuilt application images expect their demo password.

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

## Continuous integration

GitHub Actions validates pull requests on hosted Linux AMD64 and ARM64 runners.
Jenkins uses a trusted Docker agent. Both run the same checks. To run them locally
with Docker Compose, Buildx, Docker Scout, Python 3 and Git installed:

```sh
python3 ci/run.py all
```

Each run writes reports under `ci-artifacts/`. Set `CI_REPORTS` to a fresh directory
for another run. The integration test creates its own project, binds ephemeral
ports to loopback, and stops its containers when done. Set `CI_SEED=1` to exercise
the optional seed profile.
