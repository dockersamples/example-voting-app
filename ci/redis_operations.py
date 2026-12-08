"""Redis vote recovery rehearsal using exact native CI images on a disposable Compose stack."""

import ipaddress
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
import time

from redis_alerts import Alerts, Sample, collect
from run import REPORTS, ROOT, current_image, info, platforms, run, tag, write

LEGACY_SHA = "c60aee6361b4853229a361a9461e66c3f581d1dd"
STREAM = "votes-stream"
GROUP = "vote-workers"


def docker(*args):
    return subprocess.run(("docker", *args), check=True, capture_output=True, text=True,
                          timeout=65).stdout.strip()


def wait(condition, label, limit=45):
    deadline = time.monotonic() + limit
    last_error = None
    while time.monotonic() < deadline:
        try:
            if condition():
                return
        except subprocess.CalledProcessError as error:
            last_error = error.stderr.strip()
        time.sleep(0.2)
    raise RuntimeError(f"{label}: {last_error}" if last_error else label)


def payload(voter, selected):
    return json.dumps({"voter_id": voter, "vote": selected})


def image_identity(reference, platform):
    image, = json.loads(docker("image", "inspect", reference))
    if f"{image['Os']}/{image['Architecture']}" != platform:
        raise ValueError(f"{reference}: image platform does not match {platform}")
    return image["Id"]


def unused_subnet():
    ids = docker("network", "ls", "-q").split()
    subnets = docker("network", "inspect", "--format",
                     "{{range .IPAM.Config}}{{.Subnet}} {{end}}", *ids).split()
    occupied = [ipaddress.ip_network(subnet) for subnet in subnets if ":" not in subnet]
    for i in range(145, 255):
        candidate = ipaddress.ip_network(f"10.203.{i}.0/28")
        if not any(candidate.overlaps(other) for other in occupied):
            return str(candidate)
    raise ValueError("No unused rehearsal subnet")


class Rehearsal:
    def __init__(self, project, private, platform, images, identities):
        self.project = project
        self.identities = identities
        self.containers = {}
        self.file = private / "compose.json"
        password = private / "password"
        password.write_text(secrets.token_hex(20) + "\n")
        password.chmod(0o444)
        data = {"db": ("postgres-data", "/var/lib/postgresql/data"),
                "redis": ("streams-data", "/data"), "legacy-redis": ("legacy-data", "/data")}
        self.data = data
        services = {}
        for service, image in images.items():
            alias = "redis" if service == "legacy-redis" else service
            config = {
                "image": image, "platform": platform, "pull_policy": "never",
                "networks": {"isolated": {"aliases": [alias]}},
            }
            mounts = []
            if service in ("db", "worker", "legacy-worker"):
                mounts.append({"type": "bind", "source": str(password),
                               "target": "/run/secrets/pg", "read_only": True})
                config["environment"] = {"POSTGRES_PASSWORD_FILE": "/run/secrets/pg"}
            if service in data:
                volume, path = data[service]
                mounts.append({"type": "volume", "source": volume, "target": path})
            if mounts:
                config["volumes"] = mounts
            if service in ("redis", "legacy-redis"):
                config["command"] = ["redis-server", "--appendonly", "yes", "--appendfsync", "always"]
            services[service] = config
        self.file.write_text(json.dumps({
            "services": services, "volumes": {volume: {} for volume, _ in data.values()},
            "networks": {"isolated": {"internal": True, "ipam": {"config": [{"subnet": unused_subnet()}]}}},
        }))

    def compose(self, *args):
        return docker("compose", "-p", self.project, "-f", str(self.file), *args)

    def container(self, service):
        return self.containers[service]

    def inspect(self, service):
        item, = json.loads(docker("inspect", self.container(service)))
        labels = item["Config"]["Labels"]
        if labels["com.docker.compose.project"] != self.project or labels["com.docker.compose.service"] != service:
            raise ValueError("Refusing to operate on an unrelated container")
        return item

    def start(self, service):
        self.compose("up", "-d", "--no-build", "--no-recreate", "--pull", "never", service)
        container = self.compose("ps", "-a", "-q", service)
        if not container or "\n" in container:
            raise ValueError(f"{service}: expected a single rehearsal container")
        self.containers[service] = container
        item = self.inspect(service)
        if item["Image"] != self.identities[service]:
            raise ValueError(f"{service}: container is not using the verified image ID")
        if service in self.data:
            volume, target = self.data[service]
            matches = [m for m in item["Mounts"] if m["Destination"] == target]
            if len(matches) != 1 or matches[0].get("Name") != f"{self.project}_{volume}":
                raise ValueError(f"{service}: unexpected data volume")

    def control(self, action, *services):
        docker(action, *(self.inspect(service)["Id"] for service in services))

    def exec(self, service, *args):
        return docker("exec", self.container(service), *args)

    def status(self, service):
        return self.inspect(service)["State"]["Status"]

    def sql(self, statement):
        return docker("exec", "-u", "postgres", self.container("db"), "psql", "-U", "postgres",
                      "-d", "postgres", "-Atq", "-v", "ON_ERROR_STOP=1", "-c", statement)

    def current(self, voter):
        return self.sql(f"SELECT vote FROM votes WHERE id='{voter}'")

    def redis_cmd(self, *args):
        return self.exec("redis", "redis-cli", "--raw", *args)

    def json_redis(self, *args):
        return json.loads(self.exec("redis", "redis-cli", "--json", *args))

    def pending(self):
        return self.json_redis("XPENDING", STREAM, GROUP)[0]

    def snapshot(self, label):
        sample = collect(self.inspect("redis")["Name"].lstrip("/"), STREAM, GROUP)
        print(f"{label}: {sample}", flush=True)
        return sample

    def active_consumer(self, name):
        consumers = self.json_redis("XINFO", "CONSUMERS", STREAM, GROUP)
        return any((item.get("name") if isinstance(item, dict) else item[item.index("name") + 1]) == name
                   for item in consumers)

    def retire_fenced_consumer(self, name):
        if self.json_redis("XPENDING", STREAM, GROUP, "-", "+", "1", name):
            return False
        assert self.redis_cmd("XGROUP", "DELCONSUMER", STREAM, GROUP, name) == "0"
        return not self.active_consumer(name)

    def send(self, voter, selected, service="vote"):
        script = (
            'import sys,urllib.request; v,c=sys.argv[1:]; '
            'r=urllib.request.Request("http://127.0.0.1/",("vote="+c).encode(),{"Cookie":"voter_id="+v}); '
            'assert urllib.request.urlopen(r,timeout=5).status==200'
        )
        self.exec(service, "python", "-c", script, voter, selected)

    def test_recovery(self):
        self.send('normal', 'a')
        wait(lambda: self.current('normal') == 'a' and self.pending() == 0, 'normal vote')
        self.send('normal', 'b')
        wait(lambda: self.current('normal') == 'b' and self.pending() == 0, 'repeat vote')
        assert self.sql("SELECT count(*) FROM votes WHERE id='normal'") == '1'
        print('PASS normal submission and repeated voter update', flush=True)

        self.sql("""CREATE FUNCTION delay_vote() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN IF NEW.id = 'before' THEN PERFORM pg_sleep(20); END IF; RETURN NEW; END $$;
               CREATE TRIGGER delay_vote BEFORE INSERT ON votes FOR EACH ROW EXECUTE FUNCTION delay_vote()""")
        self.send('before', 'a')
        wait(lambda: self.pending() == 1 and self.sql("SELECT count(*) FROM pg_stat_activity WHERE wait_event='PgSleep'") == '1',
             'in-flight INSERT before commit', 8)
        self.control('kill', 'worker')
        assert self.current('before') == '' and self.pending() == 1
        self.sql('DROP TRIGGER delay_vote ON votes')
        self.control('start', 'worker')
        wait(lambda: self.current('before') == 'a' and self.pending() == 0, 'pending recovery before commit')
        print('PASS SIGKILL before commit leaves pending entry; restart commits and acknowledges', flush=True)

        self.sql("""CREATE TABLE vote_write_audit (voter text);
               CREATE FUNCTION audit_vote() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN INSERT INTO vote_write_audit VALUES (NEW.id); RETURN NEW; END $$;
               CREATE TRIGGER audit_vote AFTER INSERT OR UPDATE ON votes FOR EACH ROW EXECUTE FUNCTION audit_vote()""")
        assert self.redis_cmd('ACL', 'SETUSER', 'default', '-xackdel') == 'OK'
        self.send('after', 'b')
        wait(lambda: self.status('worker') == 'exited', 'worker exits when acknowledgment is denied')
        assert self.inspect('worker')['State']['ExitCode'] == 1
        assert self.current('after') == 'b' and self.pending() == 1
        assert self.sql("SELECT count(*) FROM vote_write_audit WHERE voter='after'") == '1'
        assert self.redis_cmd('ACL', 'SETUSER', 'default', '+xackdel') == 'OK'
        self.control('start', 'worker')
        wait(lambda: self.pending() == 0, 'pending recovery after commit')
        assert self.current('after') == 'b'
        assert self.sql("SELECT count(*) FROM vote_write_audit WHERE voter='after'") == '1'
        print('PASS post-commit ACK rejection and Worker exit; redelivery makes no duplicate DB update', flush=True)

        self.control('stop', 'worker')
        self.send('ordered', 'a')
        claimed = self.redis_cmd('XREADGROUP', 'GROUP', GROUP, 'synthetic-dead-consumer', 'COUNT', '1', 'STREAMS', STREAM, '>')
        assert 'ordered' in claimed and self.pending() == 1
        self.send('ordered', 'b')
        self.control('start', 'worker')
        wait(lambda: self.current('ordered') == 'b' and self.pending() == 1, 'newer vote commits before old reclaim', 8)
        wait(lambda: self.pending() == 0, 'old vote reclaimed')
        assert self.current('ordered') == 'b'
        assert self.sql("SELECT count(*) FROM vote_write_audit WHERE voter='ordered'") == '1'
        print('PASS reclaimed older vote cannot overwrite newer vote', flush=True)

        self.control('stop', 'db')
        self.send('db-outage', 'a')
        time.sleep(2)
        assert self.status('worker') == 'running' and self.redis_cmd('XLEN', STREAM) == '1'
        self.control('start', 'db')
        wait(lambda: self.current('db-outage') == 'a' and self.pending() == 0, 'database outage recovery')
        print('PASS PostgreSQL outage preserves vote until database recovers', flush=True)

        self.control('stop', 'worker')
        self.send('redis-outage', 'b')
        assert self.redis_cmd('XLEN', STREAM) == '1'
        self.control('kill', 'redis')
        self.control('start', 'worker')
        time.sleep(2)
        assert self.status('worker') == 'running'
        self.control('start', 'redis')
        wait(lambda: self.current('redis-outage') == 'b' and self.pending() == 0, 'Redis AOF recovery')
        print('PASS Redis SIGKILL with queued vote; AOF and Worker reconnect recover it', flush=True)
        assert self.redis_cmd('XLEN', STREAM) == '0'

    def test_cutover_and_rollback(self):
        wait(lambda: self.sql('SELECT 1') == '1' and self.exec('legacy-redis', 'redis-cli', 'PING') == 'PONG',
             'legacy datastore readiness')
        self.start('legacy-vote')
        wait(lambda: self.exec('legacy-vote', 'python', '-c',
                            'from urllib.request import urlopen; assert urlopen("http://127.0.0.1/", timeout=3).status==200') == '',
             'legacy Vote readiness')
        self.send('carry', 'a', 'legacy-vote')
        self.send('legacy-only', 'b', 'legacy-vote')
        self.control('stop', 'legacy-vote')
        assert self.exec('legacy-redis', 'redis-cli', 'LLEN', 'votes') == '2'
        self.start('legacy-worker')
        wait(lambda: self.current('carry') == 'a' and self.current('legacy-only') == 'b' and
             self.exec('legacy-redis', 'redis-cli', 'LLEN', 'votes') == '0', 'legacy queue drain')
        self.control('stop', 'legacy-worker', 'legacy-redis')
        print('PASS legacy ingress stopped and two queued votes committed before cutover', flush=True)

        self.start('redis')
        wait(lambda: self.redis_cmd('PING') == 'PONG', 'new Redis readiness')
        assert self.redis_cmd('XGROUP', 'CREATE', STREAM, GROUP, '0-0', 'MKSTREAM') == 'OK'
        seconds, micros = map(int, self.json_redis('TIME'))
        old_id = f'{seconds * 1000 + micros // 1000 - 31000}-0'
        assert self.redis_cmd('XADD', STREAM, old_id, 'payload', payload('reclaimed', 'b')) == old_id
        self.json_redis('XREADGROUP', 'GROUP', GROUP, 'fenced-test-consumer', 'COUNT', '1', 'STREAMS', STREAM, '>')
        self.redis_cmd('XADD', STREAM, '*', 'payload', payload('backlog', 'a'))
        first = self.snapshot('Fenced consumer with backlog')
        alerts = Alerts()
        assert alerts.evaluate(time.monotonic(), first) is None
        time.sleep(10)
        warning = alerts.evaluate(time.monotonic(), self.snapshot("Alert sample"))
        assert warning["severity"] == "warning"
        print("Live alert transition:", json.dumps(warning), flush=True)
        assert first.lag == 1 and first.pending == 1 and first.oldest_ms >= 30_000
        assert not self.retire_fenced_consumer('fenced-test-consumer') and self.active_consumer('fenced-test-consumer')
        print('PASS retirement refused while pending; 30s age and backlog signals observed', flush=True)
        self.start('worker')
        wait(lambda: self.current('reclaimed') == 'b' and self.current('backlog') == 'a' and self.pending() == 0,
             'pending reclaim and stream drain')
        assert self.retire_fenced_consumer('fenced-test-consumer')
        assert self.snapshot('After recovery and retirement') == Sample(0, 0, 0)
        recovered = alerts.evaluate(time.monotonic(), self.snapshot("Alert sample"))
        assert recovered["severity"] == "ok"
        print("Live alert transition:", json.dumps(recovered), flush=True)
        print('PASS pending work reclaimed and committed before zero-pending retirement', flush=True)

        self.start('vote')
        wait(lambda: self.exec('vote', 'python', '-c',
                            'from urllib.request import urlopen; assert urlopen("http://127.0.0.1/", timeout=3).status==200') == '',
             'stream Vote readiness')
        self.test_recovery()
        poison = self.redis_cmd('XADD', STREAM, '*', 'payload', 'malformed synthetic event')
        self.send('carry', 'b')
        wait(lambda: self.current('carry') == 'b' and self.pending() == 1, 'valid vote progresses past poison')
        assert self.json_redis('XPENDING', STREAM, GROUP, '-', '+', '1')[0][0] == poison
        self.control('stop', 'worker')
        entry = self.json_redis('XRANGE', STREAM, poison, poison)
        assert len(entry) == 1
        archived = self.redis_cmd('XADD', 'votes-quarantine', '*', 'source_id', poison, 'payload', entry[0][1][1])
        assert self.json_redis('XRANGE', 'votes-quarantine', archived, archived)[0][1] == [
            'source_id', poison, 'payload', 'malformed synthetic event']
        assert self.redis_cmd('XACKDEL', STREAM, GROUP, 'ACKED', 'IDS', '1', poison) == '1'
        assert self.pending() == 0 and self.redis_cmd('XLEN', STREAM) == '0'
        print('PASS poison isolated, archived and verified before operator acknowledgment', flush=True)

        self.send('pending-after-cutover', 'b')
        self.send('carry', 'a')
        self.control('stop', 'vote')
        assert self.snapshot('Rollback requested; ingress fenced') == Sample(2, 0, 0)
        assert self.current('carry') == 'b' and self.current('pending-after-cutover') == ''
        self.control('start', 'worker')
        wait(lambda: self.current('pending-after-cutover') == 'b' and self.current('carry') == 'a' and
             self.pending() == 0 and self.redis_cmd('XLEN', STREAM) == '0', 'reconcile stream before rollback')
        self.control('stop', 'worker', 'redis')
        self.control('start', 'legacy-redis')
        wait(lambda: self.exec('legacy-redis', 'redis-cli', 'PING') == 'PONG', 'legacy Redis recovery')
        assert self.exec('legacy-redis', 'redis-cli', 'LLEN', 'votes') == '0'
        self.control('start', 'legacy-worker', 'legacy-vote')
        assert self.current('carry') == 'a' and self.current('pending-after-cutover') == 'b' and self.current('legacy-only') == 'b'
        wait(lambda: self.exec('legacy-vote', 'python', '-c',
                            'from urllib.request import urlopen; assert urlopen("http://127.0.0.1/", timeout=3).status==200') == '',
             'rolled-back Vote readiness')
        self.send('carry', 'b', 'legacy-vote')
        wait(lambda: self.current('carry') == 'b', 'legacy writer/worker restored against same retained test database')
        assert self.current('pending-after-cutover') == 'b'
        print('PASS rollback drained new votes, preserved committed data and resumed legacy writes', flush=True)


def main():
    if not __debug__:
        raise RuntimeError("Redis rehearsal assertions must be enabled")
    report = REPORTS / "redis-operations.json"
    result = {"passed": False}
    REPORTS.mkdir(parents=True, exist_ok=True)
    try:
        current = info()
        platform = platforms()
        if (current["commit"] != run("git", "rev-parse", "HEAD", capture=True)
                or current["platform"] != platform or current["engine_platform"] != platform
                or current["execution"] != "native"):
            raise ValueError("Rehearsal requires the exact checked-out commit and a matching native engine")

        project = "voting-ci-redis-" + secrets.token_hex(6)
        images = {service: tag(service) for service in ("vote", "worker", "redis", "db")}
        identities = {service: current_image(service)["Id"] for service in images}
        for service, reference in images.items():
            if image_identity(reference, platform) != identities[service]:
                raise ValueError(f"{service}: candidate image changed")
        images["legacy-redis"] = images["redis"]
        identities["legacy-redis"] = identities["redis"]
        result.update(commit=current["commit"], platform=platform, project=project,
                      legacy_commit=LEGACY_SHA, image_ids=identities)
        with tempfile.TemporaryDirectory(prefix="voting-ci-redis-") as temp:
            private = Path(temp)
            legacy = private / "legacy"
            legacy.mkdir()
            run("git", "merge-base", "--is-ancestor", LEGACY_SHA, "HEAD")
            source = subprocess.check_output(("git", "archive", LEGACY_SHA, "vote", "worker"), cwd=ROOT)
            subprocess.run(("tar", "-xf", "-", "-C", str(legacy)), input=source, check=True)
            for service in ("vote", "worker"):
                name = "legacy-" + service
                reference = f"{project}-{name}:fixture"
                run("docker", "buildx", "build", "--load", "--platform", platform,
                    "--provenance=false", "--sbom=false", "--label",
                    f"org.opencontainers.image.revision={LEGACY_SHA}", "-t", reference, str(legacy / service))
                images[name] = reference
                identities[name] = image_identity(reference, platform)

            stack = Rehearsal(project, private, platform, images, identities)
            stack.compose("config", "--quiet")
            try:
                stack.start("db")
                stack.start("legacy-redis")
                stack.test_cutover_and_rollback()
            finally:
                # Persist synthetic logs before stopping; avoid reporting environment/secret contents.
                try:
                    logs = stack.compose("logs", "--no-color", "--tail", "150")
                    (REPORTS / "redis-compose.log").write_text(logs + "\n")
                finally:
                    stack.compose("stop")
        result["passed"] = True
    finally:
        write(report, result)


if __name__ == "__main__":
    main()
