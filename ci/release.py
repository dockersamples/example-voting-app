#!/usr/bin/env python3
"""Build and validate local attested OCI artifacts without registry writes."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tarfile
import tempfile

from integration import require
from policy import DIGEST, SECRET, image_checks, vulnerability_blocks
from run import APP, CONTEXTS, ROOT, bases, run, write

PLATFORMS = ("linux/arm64", "linux/amd64")
REVISION = "org.opencontainers.image.revision"
INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
ATTESTATIONS = {
    "https://slsa.dev/provenance/v1": "provenance",
    "https://spdx.dev/Document": "sbom",
}
PUBLICATION_ENABLED = False
CREDENTIAL_KEY = re.compile(r"(?i)(password|token|secret|credential|private[_-]?key|access[_-]?key)")
CREDENTIAL_URL = re.compile(rb"https?://[^/\s\"@]+:[^/\s\"@]+@")


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def validate_build_metadata(metadata):
    raw = json.dumps(metadata, sort_keys=True).encode()
    require(not SECRET.search(raw) and not CREDENTIAL_URL.search(raw),
            "Build metadata contains credential-shaped data")

    def check_keys(value):
        if isinstance(value, dict):
            for key, item in value.items():
                require(not CREDENTIAL_KEY.search(str(key)),
                        f"Sensitive key in Buildx metadata: {key}")
                check_keys(item)
        elif isinstance(value, list):
            for item in value:
                check_keys(item)

    check_keys(metadata)


def scanner_failures(scout, trivy):
    failures = [f"Scout {level} {cve} {package}"
                for cve, package, level in vulnerability_blocks(scout)]
    require(trivy.get("SchemaVersion") == 2 and trivy.get("ArtifactType") == "container_image" and
            trivy.get("Results"), "Incomplete Trivy image report")
    for result in trivy["Results"]:
        if result.get("Secrets"):
            failures.append("Trivy detected a secret")
        for item in result.get("Vulnerabilities") or []:
            if item["Severity"] == "CRITICAL" or (item["Severity"] == "HIGH" and item.get("FixedVersion")):
                failures.append(f"Trivy {item['Severity']} {item['VulnerabilityID']}")
    return failures


def verify_scanner_evidence(output, inventories):
    evidence = {}
    for platform in PLATFORMS:
        arch = platform.split("/")[1]
        reports = output / f"verify-{arch}"
        for service in CONTEXTS:
            child = inventories[service]["platforms"][platform]
            paths = {
                "scout": reports / f"{service}-scout.sarif",
                "trivy": reports / f"{service}-trivy.json",
                "sbom": reports / f"{service}.spdx.json",
            }
            require(all(path.is_file() and path.stat().st_size for path in paths.values()),
                    f"{service}/{platform}: missing scanner or SBOM evidence")
            scout = read(paths["scout"])
            trivy = read(paths["trivy"])
            require(trivy.get("Metadata", {}).get("ImageID") == child["config"]["digest"],
                    f"{service}/{platform}: Trivy report is not bound to the exact image config")
            failures = scanner_failures(scout, trivy)
            require(not failures, f"{service}/{platform}: security policy blocked: {'; '.join(failures)}")
            sbom = read(paths["sbom"])
            require(sbom.get("spdxVersion", "").startswith("SPDX-") and sbom.get("packages"),
                    f"{service}/{platform}: invalid standalone SPDX SBOM")
            for path in paths.values():
                evidence[str(path.relative_to(output))] = digest(path)
    return evidence


def verify(layout, metadata, revision, service):
    validate_build_metadata(metadata)
    verified = {}
    size_by_digest = {}

    def blob(descriptor):
        identity = descriptor["digest"]
        require(DIGEST.fullmatch(identity), "Invalid OCI digest")
        path = layout / "blobs" / "sha256" / identity.split(":")[1]
        if identity not in verified:
            require(path.is_file() and not path.is_symlink() and digest(path) == identity,
                    f"OCI blob digest mismatch: {identity}")
            verified[identity] = path
            size_by_digest[identity] = path.stat().st_size
        require(size_by_digest[identity] == descriptor["size"], f"OCI size mismatch: {identity}")
        return verified[identity]

    def document(descriptor):
        return read(blob(descriptor))

    require(read(layout / "oci-layout")["imageLayoutVersion"] == "1.0.0", "Invalid OCI layout")
    root, = read(layout / "index.json")["manifests"]
    require(root["digest"] == metadata["containerimage.digest"] and root["mediaType"] == INDEX,
            "OCI index does not match Buildx metadata")
    children = {}
    attestations = []
    index = document(root)
    require(index["schemaVersion"] == 2 and index["mediaType"] == INDEX, "Invalid release index")
    for descriptor in index["manifests"]:
        require(descriptor["mediaType"] == MANIFEST, "Expected an OCI image manifest")
        manifest = document(descriptor)
        require(manifest["schemaVersion"] == 2 and manifest["mediaType"] == MANIFEST,
                "Invalid OCI manifest")
        config = document(manifest["config"])
        for layer in manifest["layers"]:
            blob(layer)
        if manifest.get("artifactType") == "application/vnd.docker.attestation.manifest.v1+json":
            attestations.append((manifest, descriptor["digest"]))
            continue
        platform = descriptor["platform"]
        name = f"{platform['os']}/{platform['architecture']}"
        require(name in PLATFORMS and name not in children, "Unexpected or duplicate OCI platform")
        config_info = {"Os": config["os"], "Architecture": config["architecture"], "Config": config["config"]}
        failures = image_checks(config_info, name, service in (*APP, "db", "seed"))
        require(not failures, f"{service}/{name}: {', '.join(failures)}")
        require(config["config"]["Labels"][REVISION] == revision, "Incorrect release revision label")
        diff_ids = config["rootfs"]["diff_ids"]
        require(len(diff_ids) == len(manifest["layers"]) and all(DIGEST.fullmatch(item) for item in diff_ids),
                "Invalid release root filesystem")
        children[name] = {"descriptor": descriptor, "config": manifest["config"],
                          "layers": manifest["layers"], "diff_ids": diff_ids, "attestations": {}}
    require(set(children) == set(PLATFORMS), "Missing release image platform")
    by_digest = {child["descriptor"]["digest"]: child for child in children.values()}
    for manifest, identity in attestations:
        subject = manifest["subject"]
        child = by_digest[subject["digest"]]
        require(all(subject[field] == child["descriptor"][field]
                    for field in ("digest", "size", "mediaType")), "Invalid attestation manifest subject")
        for layer in manifest["layers"]:
            path = blob(layer)
            raw = path.read_bytes()
            require(not SECRET.search(raw) and not re.search(rb"https?://[^/\s\"@]+:[^/\s\"@]+@", raw),
                    f"Potential credential in attestation blob {layer['digest']}")
            statement = json.loads(raw)
            kind = ATTESTATIONS[statement["predicateType"]]
            require(layer["mediaType"] == "application/vnd.in-toto+json" and
                    kind not in child["attestations"] and
                    statement["_type"] in ("https://in-toto.io/Statement/v0.1", "https://in-toto.io/Statement/v1") and
                    statement["subject"] and
                    all(item["digest"].get("sha256") == subject["digest"].split(":")[1]
                        for item in statement["subject"]), "Invalid attestation predicate or subject")
            predicate = statement["predicate"]
            if kind == "provenance":
                request = predicate["buildDefinition"]["externalParameters"]["request"]
                require(request["args"]["label:" + REVISION] == revision, "Incorrect provenance revision label")
                require(request["root"]["request"]["args"]["vcs:revision"] == revision,
                        "Incorrect provenance source revision")
            else:
                require(predicate["spdxVersion"].startswith("SPDX-") and predicate["packages"],
                        "Incomplete SPDX attestation")
            child["attestations"][kind] = {"manifest": identity, "statement": layer["digest"]}
    require(all(set(child["attestations"]) == set(ATTESTATIONS.values()) for child in children.values()),
            "Missing platform provenance or SBOM")
    return {"index": root["digest"], "platforms": children}


def project_child(source, dest, child, tag):
    """Project the exact runnable child into a single-platform OCI layout."""
    dest.mkdir()
    (dest / "blobs" / "sha256").mkdir(parents=True)
    for descriptor in (child["descriptor"], child["config"], *child["layers"]):
        path = Path("blobs/sha256") / descriptor["digest"].split(":")[1]
        os.link(source / path, dest / path)
    name = tag if tag.startswith("docker.io/") else f"docker.io/library/{tag}"
    descriptor = dict(child["descriptor"], annotations={
        "org.opencontainers.image.ref.name": name,
        "io.containerd.image.name": name,
    })
    write(dest / "oci-layout", {"imageLayoutVersion": "1.0.0"})
    write(dest / "index.json", {"schemaVersion": 2, "mediaType": INDEX, "manifests": [descriptor]})


def scan_child(layout, reports, service, platform, child):
    failures = []
    scout = reports / f"{service}-scout.sarif"
    try:
        with scout.open("w") as output, (reports / f"{service}-scout.log").open("w") as error:
            run("docker", "scout", "cves", "--platform", platform, "--format", "sarif",
                f"oci-dir://{layout}", stdout=output, stderr=error)
        # Trivy is evaluated below; parsing the SARIF here also rejects malformed scanner output.
        vulnerability_blocks(read(scout))
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
        failures.append(f"{service}: Scout did not produce a complete exact-child report ({type(error).__name__})")

    trivy = reports / f"{service}-trivy.json"
    with tempfile.TemporaryDirectory() as private:
        raw = Path(private) / "trivy.json"
        run("trivy", "image", "--input", str(layout), "--platform", platform, "--disable-telemetry",
            "--scanners", "vuln,secret", "--format", "json", "--output", str(raw))
        report = read(raw)
        metadata = report["Metadata"]
        require(report["SchemaVersion"] == 2 and report["ArtifactType"] == "container_image" and
                report["Results"] and metadata["ImageID"] == child["config"]["digest"] and
                metadata["ImageConfig"]["architecture"] == platform.split("/")[1] and
                metadata["ImageConfig"]["os"] == "linux", "Incomplete or mismatched Trivy report")
        metadata.pop("ImageConfig")
        for result in report["Results"]:
            if result.get("Secrets"):
                failures.append(f"{service}: Trivy detected a secret")
                result["Secrets"] = [{"RuleID": item["RuleID"], "Severity": item["Severity"]}
                                     for item in result["Secrets"]]
        failures.extend(f"{service}: {failure}" for failure in scanner_failures(read(scout), report)
                        if failure.startswith("Scout ") or failure.startswith("Trivy "))
        write(trivy, report)
    sbom = reports / f"{service}.spdx.json"
    run("trivy", "image", "--input", str(layout), "--platform", platform, "--disable-telemetry",
        "--format", "spdx-json", "--output", str(sbom))
    require(read(sbom)["spdxVersion"].startswith("SPDX-"), "Missing standalone scanner SBOM")
    return failures


def build(output, revision):
    require(re.fullmatch(r"[0-9a-f]{40}", revision) is not None, "Revision must be a full Git commit SHA")
    require(not output.exists() or not any(output.iterdir()), "Release output directory must be empty")
    output.mkdir(parents=True, exist_ok=True)
    for service, context in CONTEXTS.items():
        bases(context)
        run("docker", "buildx", "build", "--platform", ",".join(PLATFORMS),
            "--provenance=mode=max", "--sbom=true", "--label", f"{REVISION}={revision}",
            "-t", f"ghcr.io/alfabarry29/voting-app-{service}:{revision}",
            "--output", f"type=oci,oci-artifact=true,tar=false,dest={output / service}",
            "--metadata-file", str(output / f"{service}-build.json"), context)


def validate(output, revision, clean):
    inventories = {service: verify(output / service, read(output / f"{service}-build.json"), revision, service)
                   for service in CONTEXTS}
    write(output / "verified-indexes.json", inventories)
    all_failures = {}
    from integration import validate as integration
    native = run("docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}", capture=True)
    for platform in PLATFORMS:
        arch = platform.split("/")[1]
        reports = output / f"verify-{arch}"
        reports.mkdir(exist_ok=False)
        project = f"voting-oci-{secrets.token_hex(5)}"
        info = {"platform": platform, "project": project, "seed": False}
        if prefix := os.environ.get(f"CI_RELEASE_IPAM_{arch.upper()}"):
            os.environ["CI_IPAM_PREFIX"] = prefix
        else:
            os.environ.pop("CI_IPAM_PREFIX", None)
        failures = []

        def tag(service):
            return f"docker.io/library/{project}-{service}:{revision}-{arch}"

        def current_image(service):
            child = inventories[service]["platforms"][platform]
            image, = json.loads(run("docker", "image", "inspect", tag(service), capture=True))
            require(image["Id"] in (child["config"]["digest"], child["descriptor"]["digest"]) and
                    image["RootFS"]["Layers"] == child["diff_ids"] and
                    f"{image['Os']}/{image['Architecture']}" == platform,
                    f"{service}: loaded runtime image differs from the verified OCI child")
            return image

        with tempfile.TemporaryDirectory(dir=output) as temporary:
            for service in CONTEXTS:
                child = inventories[service]["platforms"][platform]
                layout = Path(temporary) / service
                project_child(output / service, layout, child, tag(service))
                try:
                    failures.extend(scan_child(layout, reports, service, platform, child))
                except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
                    failures.append(f"{service}: incomplete exact-artifact scanner evidence ({error})")
                try:
                    archive_path = Path(temporary) / f"{service}.tar"
                    with tarfile.open(archive_path, "w") as archive:
                        for entry in layout.iterdir():
                            archive.add(entry, arcname=entry.name)
                    run("docker", "load", "-i", str(archive_path))
                    current_image(service)
                except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
                    failures.append(f"{service}: exact OCI image could not be loaded for integration ({error})")
        try:
            require(os.environ.get("CI_ALLOW_EMULATION") == "1" or platform == native,
                    f"No native engine for {platform}; emulation was not enabled")
            integration(ROOT, reports, info, tag, run, current_image)
        except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
            failures.append(f"Exact OCI integration failed ({error})")
        all_failures[platform] = sorted(set(failures))
    for service in CONTEXTS:
        require(verify(output / service, read(output / f"{service}-build.json"), revision, service)
                == inventories[service], f"{service}: release artifact changed during validation")
    evidence = verify_scanner_evidence(output, inventories)
    write(output / "release-gate.json", {"revision": revision, "source_clean": clean,
                                         "passed": not any(all_failures.values()),
                                         "images": inventories, "failures": all_failures,
                                         "scanner_evidence_sha256": evidence})
    require(not any(all_failures.values()), "Exact-artifact release gate blocked; see release-gate.json")


def promote(output, revision):
    require(PUBLICATION_ENABLED, "Registry publication is disabled")
    require(os.environ.get("GITHUB_ACTIONS") == "true" and
            os.environ.get("GITHUB_REF_PROTECTED") == "true" and
            os.environ.get("GITHUB_SHA") == revision and
            os.environ.get("GITHUB_REPOSITORY") == "alfabarry29/example-voting-app",
            "Publication requires the protected release workflow")
    event = read(Path(os.environ["GITHUB_EVENT_PATH"]))
    require(event["inputs"].get("approve_publish") in (True, "true") and
            os.environ.get("GITHUB_REF") == f"refs/heads/{event['repository']['default_branch']}",
            "Publication requires separate explicit approval on the default branch")
    gate = read(output / "release-gate.json")
    require(gate["revision"] == revision and gate["source_clean"] is True and gate["passed"] is True and
            set(gate["failures"]) == set(PLATFORMS) and not any(gate["failures"].values()),
            "Publication requires a clean, passing exact-artifact gate")
    for service in CONTEXTS:
        layout = output / service
        metadata = read(output / f"{service}-build.json")
        require(verify(layout, metadata, revision, service) == gate["images"][service],
                f"{service}: artifact differs from the passing gate")
    evidence = verify_scanner_evidence(output, gate["images"])
    require(evidence == gate["scanner_evidence_sha256"],
            "Scanner evidence is missing or changed after qualification")
    destinations = {service: f"docker://ghcr.io/alfabarry29/voting-app-{service}:{revision}"
                    for service in CONTEXTS}
    for destination in destinations.values():
        existing = subprocess.run(("skopeo", "inspect", "--raw", destination),
                                  capture_output=True, text=True)
        require(existing.returncode != 0 and "manifest unknown" in existing.stderr.lower(),
                "Cannot prove release tag is unused")
    for service, destination in destinations.items():
        layout = output / service
        run("skopeo", "copy", "--all", "--preserve-digests", f"oci:{layout}:{revision}", destination)
        with tempfile.TemporaryDirectory() as temporary:
            result = Path(temporary) / "destination"
            run("skopeo", "copy", "--all", "--preserve-digests", destination, f"oci:{result}:{revision}")
            metadata = read(output / f"{service}-build.json")
            require(verify(result, metadata, revision, service) == gate["images"][service],
                    f"{service}: destination OCI index or attestations differ")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("build", "validate", "promote"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--allow-dirty", action="store_true", help="local validation only")
    args = parser.parse_args()
    try:
        revision = run("git", "rev-parse", "HEAD", capture=True)
        require(revision == args.revision, "Checkout does not match the requested revision")
        clean = not run("git", "status", "--porcelain", capture=True)
        if not clean:
            require(args.allow_dirty and args.stage != "promote" and not os.environ.get("GITHUB_ACTIONS"),
                    "Release validation requires a clean checkout")
        if args.stage == "validate":
            validate(args.output.resolve(), revision, clean)
        else:
            {"build": build, "promote": promote}[args.stage](args.output.resolve(), revision)
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
        print(f"Release validation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
