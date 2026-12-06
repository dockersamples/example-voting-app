#!/usr/bin/env python3
"""Shared CI stages. Run from a trusted checkout or an isolated hosted runner."""

import argparse
import datetime
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

from policy import DIGEST, credential_markers, image_checks, vulnerability_blocks

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
REPORTS = Path(os.environ.get("CI_REPORTS", "ci-artifacts")).resolve()
APP = ("vote", "result", "worker")
CONTEXTS = dict(vote="vote", result="result", worker="worker", db="postgres", redis="redis", seed="seed-data")
DOCKER = ("docker",)


def run(*command, capture=False, **options):
    if capture:
        options["stdout"] = subprocess.PIPE
    result = subprocess.run(command, check=True, text=True, **options)
    return result.stdout.strip() if capture else None


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def info():
    return read(REPORTS / "run.json")


def platforms():
    return run(*DOCKER, "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}", capture=True)


def tag(service):
    current = info()
    return f"{current['project']}-{service}:{current['commit']}-{current['platform'].split('/')[1]}"


def seed_enabled():
    return info()["seed"]


def env_stage():
    REPORTS.mkdir(parents=True, exist_ok=True)
    if (REPORTS / "run.json").exists():
        raise ValueError("Use a fresh CI_REPORTS directory for each run")
    native = platforms()
    platform = os.environ.get("CI_PLATFORM", native)
    if platform not in ("linux/arm64", "linux/amd64"):
        raise ValueError("CI_PLATFORM must be linux/arm64 or linux/amd64")
    if platform != native and os.environ.get("CI_ALLOW_EMULATION") != "1":
        raise ValueError(f"{native} engine cannot natively validate {platform}")
    scanner = os.environ.get("CI_SCANNER", "scout")
    if scanner not in {"scout", "trivy"}:
        raise ValueError("CI_SCANNER must be scout or trivy")
    for params in (("compose", "version"), ("buildx", "version")):
        run(*DOCKER, *params)
    if scanner == "scout":
        run(*DOCKER, "scout", "version")
    else:
        run("trivy", "--version")
    write(REPORTS / "run.json", {
        "commit": run("git", "rev-parse", "HEAD", capture=True),
        "dirty": bool(run("git", "status", "--porcelain", capture=True)),
        "platform": platform,
        "engine_platform": native,
        "execution": "native" if native == platform else "emulated",
        "project": "voting-ci-" + secrets.token_hex(6),
        "seed": os.environ.get("CI_SEED") == "1",
        "scanner": scanner,
    })
    print((REPORTS / "run.json").read_text(), end="")


def bases(context):
    aliases = set()
    result = []
    allow = read(ROOT / "ci/base-policy.json")
    today = datetime.datetime.now(datetime.timezone.utc).date()
    for line in (ROOT / context / "Dockerfile").read_text().splitlines():
        if not line.strip().upper().startswith("FROM "):
            continue
        tokens = line.split()[1:]
        if tokens[0].startswith("--platform="):
            tokens.pop(0)
        ref = tokens[0]
        if ref not in aliases:
            if ref not in allow or datetime.date.fromisoformat(allow[ref]) <= today:
                raise ValueError(f"{context}: missing or expired pinned base approval for {ref}")
            if not DIGEST.fullmatch(ref.rpartition("@")[2]):
                raise ValueError(f"{context}: invalid base digest")
            result.append(ref)
        if len(tokens) == 3 and tokens[1].upper() == "AS":
            aliases.add(tokens[2])
    if not result:
        raise ValueError(f"{context}: no approved base image")
    return result


def source_stage():
    run("git", "diff", "--check")
    run("git", "diff", "--cached", "--check")
    files = run("git", "ls-files", "-co", "--exclude-standard", "-z", capture=True).rstrip("\0").split("\0")
    blocked = []
    for file in files:
        path = Path(file)
        if not path.is_file() or path.is_symlink():
            continue
        if re.search(r"(^|/)(\.secrets|\.aws|\.env(?:\..*)?|\.pgpass)(/|$)", file) or (
                path.suffix in {".pem", ".key", ".p12", ".pfx"}):
            blocked.append(file)
        elif credential_markers(file, path.read_bytes()):
            blocked.append(file)
    if blocked:
        raise ValueError("Credential scan rejected filenames: " + ", ".join(sorted(set(blocked))))
    write(REPORTS / "source-secrets.json", {"files_checked": len(files), "findings": []})
    for context in CONTEXTS.values():
        bases(context)
        run(*DOCKER, "buildx", "build", "--check", "--platform", info()["platform"], context)
    run(sys.executable, "-m", "unittest", "discover", "-s", "ci", "-p", "test_policy.py", "-v")
    run("sh", "-n", "seed-data/generate-votes.sh")


def application_stage():
    platform = info()["platform"]
    bind = f"type=bind,source={ROOT},target=/source,readonly"
    commands = {
        "python": (bases("vote")[0],
                   "pip install --no-cache-dir -r /source/vote/requirements.txt && pip check && "
                   "PYTHONPATH=/source/vote PYTHONDONTWRITEBYTECODE=1 python /source/ci/test_vote.py"),
        "node": (bases("result")[0],
                 "mkdir /tmp/check && cp /source/result/package*.json /tmp/check/ && cd /tmp/check && "
                 "npm ci --ignore-scripts --omit=dev && npm audit --omit=dev --audit-level=high && "
                 "cd /source/result && node --check server.js && node --check views/app.js && "
                 "node /source/ci/test_result.cjs"),
        "dotnet": (bases("worker")[0],
                   "mkdir /tmp/check && cp /source/worker/Worker.csproj /source/worker/Program.cs "
                   "/source/worker/packages.lock.json /tmp/check/ && cd /tmp/check && "
                   "dotnet restore --locked-mode -p:UseAppHost=false && "
                   "dotnet list package --vulnerable --include-transitive --no-restore && "
                   "dotnet build -c Release --no-restore -p:UseAppHost=false"),
    }
    for language, (image, command) in commands.items():
        test_platform = info()["engine_platform"] if language == "dotnet" else platform
        with (REPORTS / f"test-{language}.log").open("w") as log:
            try:
                run(*DOCKER, "run", "--rm", "--platform", test_platform, "--mount", bind,
                    "--entrypoint", "sh", image, "-ec", command, stdout=log, stderr=subprocess.STDOUT)
            finally:
                print((REPORTS / f"test-{language}.log").read_text(), end="")


def compose_stage():
    env = {**os.environ, "POSTGRES_PASSWORD": "ci-config-only-placeholder"}
    commands = [
        (), ("--profile", "seed"),
        ("-f", "docker-compose.yml", "-f", "docker-compose.dev.yml"),
        ("-f", "docker-compose.yml", "-f", "docker-compose.dev.yml", "--profile", "seed"),
        ("-f", "docker-compose.images.yml"),
        ("-f", "docker-stack.yml"),
    ]
    for args in commands:
        run(*DOCKER, "compose", *args, "config", "--quiet", env=env)
    with tempfile.TemporaryDirectory() as temp:
        invalid = Path(temp) / "invalid.yml"
        invalid.write_text("services:\n  invalid:\n    image: [invalid]\n")
        bad = subprocess.run((*DOCKER, "compose", "-f", str(invalid), "config", "--quiet"),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if bad.returncode == 0 or "image" not in bad.stdout:
            raise ValueError("Invalid Compose fixture was accepted")
    print("Compose configuration passed; invalid fixture rejected")


def build_stage():
    current = info()
    for service, context in CONTEXTS.items():
        meta = REPORTS / f"{service}-build.json"
        run(*DOCKER, "buildx", "build", "--platform", current["platform"], "--load",
            "--label", f"org.opencontainers.image.revision={current['commit']}",
            "--provenance=false", "--sbom=false", "--metadata-file", str(meta), "-t", tag(service), context)
        image = read_image(service)
        metadata = read(meta)
        index = metadata.get("containerimage.digest", "")
        config = metadata.get("containerimage.config.digest", "")
        known_digests = {image["Id"], (image.get("Descriptor") or {}).get("digest")}
        known_digests.update(ref.rpartition("@")[2] for ref in image.get("RepoDigests", []))
        if not DIGEST.fullmatch(index) or (index not in known_digests and
                                           (not DIGEST.fullmatch(config) or config != image["Id"])):
            raise ValueError(f"{service}: local image cannot be traced to Buildx output")
        summary = {
            "tag": tag(service), "id": image["Id"], "manifest": index, "config": config or None,
            "size": image["Size"], "platform": f"{image['Os']}/{image['Architecture']}",
            "bases": bases(context), "provenance": metadata.get("buildx.build.provenance"),
        }
        write(REPORTS / f"{service}-image.json", summary)
        print(f"{service}: {summary['platform']} {image['Size']} bytes {index}")


def read_image(service):
    return json.loads(run(*DOCKER, "image", "inspect", tag(service), capture=True))[0]


def current_image(service):
    image = read_image(service)
    if image["Id"] != read(REPORTS / f"{service}-image.json")["id"]:
        raise ValueError(f"{service}: image changed after build")
    return image


def use_scout():
    return info().get("scanner", "scout") == "scout"


def trivy_report(service):
    report = read(REPORTS / f"{service}-trivy.json")
    if report["SchemaVersion"] != 2 or report["ArtifactType"] != "container_image":
        raise ValueError(f"{service}: invalid Trivy image report")
    return report


def scan_stage():
    for service in CONTEXTS:
        current_image(service)
        if use_scout():
            with (REPORTS / f"{service}-scout.sarif").open("w") as stream:
                run(*DOCKER, "scout", "cves", "--format", "sarif", f"local://{tag(service)}", stdout=stream)
            vulnerability_blocks(read(REPORTS / f"{service}-scout.sarif"))
        if not use_scout() or shutil.which("trivy"):
            with tempfile.TemporaryDirectory() as private:
                raw = Path(private) / "report.json"
                run("trivy", "image", "--disable-telemetry", "--image-src", "docker", "--scanners",
                    "vuln,secret", "--format", "json", "--output", str(raw), tag(service))
                report = read(raw)
                report.get("Metadata", {}).pop("ImageConfig", None)
                for result in report.get("Results") or []:
                    if result.get("Secrets"):
                        result["Secrets"] = [{"RuleID": item["RuleID"], "Severity": item["Severity"]}
                                             for item in result["Secrets"]]
                write(REPORTS / f"{service}-trivy.json", report)
            trivy_report(service)


def sbom_stage():
    for service in CONTEXTS:
        current_image(service)
        out = REPORTS / f"{service}.spdx.json"
        if use_scout():
            with out.open("w") as stream:
                run(*DOCKER, "scout", "sbom", "--format", "spdx", f"local://{tag(service)}", stdout=stream)
        else:
            run("trivy", "image", "--disable-telemetry", "--image-src", "docker", "--format", "spdx-json",
                "--output", str(out), tag(service))
        if not read(out)["spdxVersion"].startswith("SPDX-"):
            raise ValueError(f"{service}: invalid SPDX report")


def policy_stage():
    failures = []
    for service in CONTEXTS:
        image = current_image(service)
        failures.extend(f"{service}: {item}"
                        for item in image_checks(image, info()["platform"], service in APP or service == "seed"))
        if image["Config"].get("Labels", {}).get("org.opencontainers.image.revision") != info()["commit"]:
            failures.append(f"{service}: revision label missing or incorrect")
        bases(CONTEXTS[service])
        if use_scout():
            for advisory, package, severity in vulnerability_blocks(read(REPORTS / f"{service}-scout.sarif")):
                failures.append(f"{service}: {severity} {advisory} {package}")
        trivy = REPORTS / f"{service}-trivy.json"
        if not use_scout() or trivy.exists():
            for result in trivy_report(service).get("Results") or []:
                if result.get("Secrets"):
                    failures.append(f"{service}: Trivy detected a secret")
                for item in result.get("Vulnerabilities") or []:
                    if item["Severity"] == "CRITICAL" or (item["Severity"] == "HIGH" and item.get("FixedVersion")):
                        failures.append(f"{service}: Trivy {item['Severity']} {item['VulnerabilityID']}")
    if not (REPORTS / "integration.json").is_file() or not read(REPORTS / "integration.json")["passed"]:
        failures.append("integration or image payload secret checks did not pass")
    write(REPORTS / "gate.json", {"passed": not failures, "failures": sorted(set(failures)),
                                 "run": info()})
    if failures:
        raise ValueError("Security policy blocked the run. See gate.json.\n" + "\n".join(sorted(set(failures))))
    print("Security policy passed")


def publish_stage():
    current = info()
    gate = read(REPORTS / "gate.json")
    if (os.environ.get("CI_PUBLISH_APPROVED") != "1" or current["dirty"] or not use_scout() or
            not gate["passed"] or gate["run"] != current):
        raise ValueError("Publishing requires trusted explicit approval and a passing clean run")
    if run("git", "rev-parse", "HEAD", capture=True) != current["commit"] or run(
            "git", "status", "--porcelain", capture=True):
        raise ValueError("Checkout changed since validation")
    registry = os.environ["CI_REGISTRY"]
    namespace = os.environ["CI_REGISTRY_NAMESPACE"]
    if not ((registry == "ghcr.io" and namespace == "alfabarry29") or
            (registry == "docker.io" and re.fullmatch(r"[a-z0-9][a-z0-9_-]+", namespace))):
        raise ValueError("Unexpected registry destination")
    username = os.environ["CI_REGISTRY_USER"]
    token = os.environ["CI_REGISTRY_TOKEN"]
    endpoint = os.environ.get("DOCKER_HOST") or run(
        *DOCKER, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}", capture=True)
    with tempfile.TemporaryDirectory() as config:
        auth = {key: value for key, value in os.environ.items() if key != "DOCKER_CONTEXT"}
        auth.update(DOCKER_CONFIG=config, DOCKER_HOST=endpoint)
        run(*DOCKER, "login", registry, "-u", username, "--password-stdin", input=token + "\n", env=auth)
        targets = {}
        for service in APP:
            current_image(service)
            image = f"{registry}/{namespace}/voting-app-{service}:{current['commit']}-{current['platform'].split('/')[1]}"
            targets[service] = image
            existing = subprocess.run((*DOCKER, "buildx", "imagetools", "inspect", image),
                                      text=True, capture_output=True, env=auth)
            if existing.returncode == 0 or not re.search(r"manifest unknown|not found",
                                                        existing.stderr, re.I):
                raise ValueError(f"Cannot prove release tag is unused: {image}")
        for service, image in targets.items():
            run(*DOCKER, "image", "tag", tag(service), image, env=auth)
            run(*DOCKER, "image", "push", image, env=auth)


def integration_stage():
    from integration import validate
    validate(ROOT, REPORTS, info(), tag, run, current_image)


STAGES = {
    "environment": env_stage, "source": source_stage, "test": application_stage,
    "compose": compose_stage, "build": build_stage, "scan": scan_stage,
    "integration": integration_stage, "sbom": sbom_stage, "policy": policy_stage,
    "publish": publish_stage,
}


def main():
    args = argparse.ArgumentParser()
    args.add_argument("stage", choices=(*STAGES, "all"))
    stage = args.parse_args().stage
    try:
        if stage == "all":
            for name, action in STAGES.items():
                if name != "publish":
                    print(f"=== {name} ===", flush=True)
                    action()
        else:
            STAGES[stage]()
    except (ValueError, KeyError, subprocess.CalledProcessError, OSError) as error:
        print(f"CI failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
