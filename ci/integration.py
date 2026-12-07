"""Black-box tests against a disposable Compose project and local build outputs."""

import http.cookiejar
import ipaddress
import json
import os
from pathlib import PurePosixPath, Path
import secrets
import subprocess
import tarfile
import tempfile
import time
from urllib.error import URLError, HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor

from policy import SECRET, image_checks


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def wait_for(test, description, duration=35):
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        try:
            if test():
                return
        except (OSError, subprocess.CalledProcessError):
            pass
        time.sleep(0.4)
    raise ValueError(f"Timed out waiting for {description}")


class Client:
    def __init__(self):
        self.opener = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(self, url, data=None, headers=None):
        with self.opener.open(Request(url, data, headers or {}), timeout=5) as response:
            return response.read()

    def http_status(self, url):
        try:
            self.request(url)
            return 200
        except HTTPError as error:
            return error.code
        except URLError:
            return 0


class Scores:
    def __init__(self, client, result):
        self.client = client
        self.url = result + "/socket.io/?EIO=4&transport=polling"
        handshake = client.request(self.url)
        require(handshake.startswith(b"0"), "missing Socket.IO handshake")
        self.url += "&sid=" + json.loads(handshake[1:])["sid"]
        self.send(b"40")

    def send(self, data):
        self.client.request(self.url, data, {"Content-Type": "text/plain"})

    def expect(self, a, b):
        def read():
            for frame in self.client.request(self.url).decode().split("\x1e"):
                if frame == "2":
                    self.send(b"3")
                elif frame.startswith("42"):
                    event, payload = json.loads(frame[2:])
                    if event == "scores" and json.loads(payload) == {"a": a, "b": b}:
                        return True
            return False
        wait_for(read, f"live scores {a}–{b}")


def scan_payload(container, location):
    base = PurePosixPath(location)
    process = subprocess.Popen(("docker", "export", container), stdout=subprocess.PIPE)
    failures = []
    with process.stdout, tarfile.open(fileobj=process.stdout, mode="r|*") as archive:
        for item in archive:
            name = PurePosixPath(item.name)
            if base not in name.parents or not item.isfile():
                continue
            if item.size > 100_000_000:
                failures.append(str(name))
                continue
            blob = archive.extractfile(item).read()
            if SECRET.search(blob) or SECRET.search(blob.replace(b"\0", b"")):
                failures.append(str(name))
    require(process.wait() == 0, "image filesystem export failed")
    require(not failures, "image payload rejected: " + ", ".join(failures))


def validate(root, reports, info, tag, run, current_image):
    apps = ("vote", "result", "worker")
    services = (*apps, "redis", "db")
    platform = info["platform"]
    with tempfile.TemporaryDirectory(prefix="voting-ci-secret-") as private:
        secret = Path(private) / "password"
        secret.write_text(secrets.token_urlsafe(32) + ":;=\n")
        secret.chmod(0o444)
        override = Path(private) / "compose.yml"
        config = {"services": {service: {"image": tag(service), "build": None,
                                          "platform": platform, "pull_policy": "never"}
                               for service in (*services, "seed")}}
        env = {**os.environ, "POSTGRES_PASSWORD_PATH": str(secret)}
        lines = ["services:"]
        for service, fields in config["services"].items():
            lines += [f"  {service}:", f"    image: {fields['image']}", "    build: !reset null",
                      f"    platform: {platform}", "    pull_policy: never"]
            if service in ("vote", "result"):
                lines += ['    ports: !override ["127.0.0.1::80"]']
        prefix = os.environ.get("CI_IPAM_PREFIX")
        if prefix:
            lines += ["networks:"]
            for name, start in (("front-tier", 0), ("redis-tier", 16), ("back-tier", 32)):
                subnet = ipaddress.IPv4Network(f"{prefix}.{start}/28")
                lines += [f"  {name}:", f'    ipam: {{config: [{{subnet: "{subnet}"}}]}}']
        override.write_text("\n".join(lines) + "\n")
        command = ("docker", "compose", "-p", info["project"], "-f", str(root / "docker-compose.yml"),
                   "-f", str(override))

        def compose(*flags, **options):
            return run(*command, *flags, env=env, **options)

        def endpoint(service):
            return "http://" + compose("port", service, "80", capture=True)

        def sql(query):
            return compose("exec", "-T", "db", "psql", "-U", "postgres", "-d", "postgres",
                           "-v", "ON_ERROR_STOP=1", "-Atqc", query, capture=True)

        def count():
            return int(sql("SELECT count(*) FROM votes"))

        client = Client()
        started = False
        passed = False
        try:
            for service in (*services, "seed"):
                current_image(service)
            compose("config", "--quiet")
            started = True
            compose("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "120", "db", "redis")
            compose("up", "-d", "--no-build", "--pull", "never", "--no-deps", "result")
            wait_for(lambda: client.http_status(endpoint("result") + "/healthz") == 503,
                     "Result waiting for schema")
            require(sql("SELECT to_regclass('public.votes') IS NULL") == "t", "test database already contains votes")
            compose("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "120")
            result = endpoint("result")
            vote = endpoint("vote")
            require(b"Cats" in client.request(vote + "/"), "Vote page unavailable")
            require(b"score-a" in client.request(result + "/"), "Result page unavailable")
            require(b"Socket.IO" in client.request(result + "/socket.io/socket.io.js")[:160],
                    "bundled client unavailable")

            ids = {name: compose("ps", "-q", name, capture=True) for name in services}
            actual = {name: json.loads(run("docker", "inspect", ids[name], capture=True))[0] for name in ids}
            db = actual["db"]
            require(db["Image"] == current_image("db")["Id"], "PostgreSQL is running the wrong image")
            data_mounts = [mount for mount in db["Mounts"]
                           if mount["Destination"] == "/var/lib/postgresql/data"]
            require(len(data_mounts) == 1 and data_mounts[0]["Type"] == "volume" and
                    data_mounts[0]["Name"] == f"{info['project']}_db-data-ubuntu",
                    "PostgreSQL must use the isolated Ubuntu data volume")
            require(compose("exec", "-T", "db", "id", "-u", capture=True) == "999" and
                    sql("SHOW server_version_num") == "150020",
                    "PostgreSQL must run as UID 999 on version 15.20")
            networks = {name: set(item["NetworkSettings"]["Networks"]) for name, item in actual.items()}
            require(not networks["vote"] & networks["db"], "Vote shares PostgreSQL network")
            require(not networks["result"] & networks["redis"], "Result shares Redis network")
            require(not actual["db"]["HostConfig"]["PortBindings"] and
                    not actual["redis"]["HostConfig"]["PortBindings"], "datastore host-port exposure")
            for name in apps:
                data = actual[name]
                image = current_image(name)
                require(image["Id"] == data["Image"] and not image_checks(image, platform, True),
                        f"{name}: wrong image or runtime user")
                host = data["HostConfig"]
                require(host["ReadonlyRootfs"] and "ALL" in host["CapDrop"] and
                        "no-new-privileges:true" in host["SecurityOpt"], f"{name}: missing hardening")
                status = run("docker", "run", "--rm", "--platform", platform, "--network", "none",
                             "--pid", f"container:{ids[name]}", "--cap-drop", "ALL",
                             "--security-opt", "no-new-privileges:true", "--entrypoint", "sh",
                             tag("redis"), "-c", "grep -E '^(Uid|CapEff|NoNewPrivs):' /proc/1/status", capture=True)
                fields = dict(line.split(":", 1) for line in status.splitlines())
                require(int(fields["Uid"].split()[0]) > 0 and int(fields["CapEff"], 16) == 0 and
                        fields["NoNewPrivs"].strip() == "1", f"{name}: live privileges differ")
                mounts = [x for x in data["Mounts"] if x["Destination"] == "/run/secrets/postgres_password"]
                require((len(mounts) == 1 and not mounts[0]["RW"]) if name != "vote" else not mounts,
                        f"{name}: incorrect secret mount")
                scan_payload(ids[name], "app" if name == "worker" else "usr/local/app")

            scores = Scores(client, result)
            scores.expect(0, 0)
            client.request(vote + "/", b"vote=a")
            scores.expect(1, 0)
            client.request(vote + "/", b"vote=b")
            scores.expect(0, 1)
            require(count() == 1, "same voter created multiple rows")

            run("docker", "stop", ids["db"])
            wait_for(lambda: client.http_status(result + "/healthz") == 503, "database outage readiness")
            client.request(vote + "/", b"vote=a", {"Cookie": "voter_id=ci-db-outage"})
            run("docker", "start", ids["db"])
            wait_for(lambda: client.http_status(result + "/healthz") == 200 and count() == 2,
                     "database recovery and queued vote", duration=90)
            run("docker", "restart", ids["redis"])
            wait_for(lambda: compose("exec", "-T", "redis", "redis-cli", "ping", capture=True) == "PONG",
                     "Redis recovery")
            client.request(vote + "/", b"vote=b", {"Cookie": "voter_id=ci-redis-restart"})
            wait_for(lambda: count() == 3, "vote after Redis recovery")
            require(run("docker", "inspect", "-f", "{{.RestartCount}}", ids["worker"], capture=True) == "0",
                    "worker restarted during dependency loss")
            compose("stop", *apps)
            for name in apps:
                require(run("docker", "inspect", "-f", "{{.State.ExitCode}}", ids[name], capture=True) == "0",
                        f"{name}: forced or unsuccessful shutdown")
            compose("up", "-d", "--no-deps", "--no-recreate", "--no-build", "--pull", "never",
                    "--wait", "--wait-timeout", "120", *apps)
            require(count() == 3, "database records lost during restart")
            Scores(client, endpoint("result")).expect(1, 2)
            if info["seed"]:
                compose("--profile", "seed", "up", "-d", "--no-deps", "--no-build", "seed")
                seed_id = compose("--profile", "seed", "ps", "-a", "-q", "seed", capture=True)
                require(run("docker", "wait", seed_id, capture=True) == "0", "seed job failed")
                wait_for(lambda: count() == 3003, "3,000 seed votes", duration=90)
            passed = True
            print("Integration passed: schema, live votes, recovery, persistence, graceful stop and runtime hardening")
        finally:
            (reports / "integration.json").write_text(json.dumps({"passed": passed, "project": info["project"]}) + "\n")
            if started:
                with (reports / "compose-integration.log").open("w") as log:
                    try:
                        compose("logs", "--no-color", stdout=log)
                    finally:
                        compose("stop")
