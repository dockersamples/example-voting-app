"""Fail-closed unit tests for the local OCI release verifier."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import release


REVISION = "1" * 40


class OciFixture:
    def __init__(self, root):
        self.root = Path(root)
        (self.root / "blobs" / "sha256").mkdir(parents=True)

    def blob(self, value, media_type):
        raw = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True).encode()
        identity = "sha256:" + hashlib.sha256(raw).hexdigest()
        (self.root / "blobs" / "sha256" / identity.split(":")[1]).write_bytes(raw)
        return {"mediaType": media_type, "digest": identity, "size": len(raw)}

    def build(self, *, drop=None, wrong_subject=False, wrong_platform=False, wrong_revision=False):
        empty = self.blob(b"{}", "application/vnd.oci.empty.v1+json")
        children = []
        attestations = []
        for platform in release.PLATFORMS:
            os_name, architecture = platform.split("/")
            config = self.blob({
                "architecture": architecture,
                "config": {"User": "1000", "Labels": {release.REVISION: REVISION}, "Env": []},
                "os": os_name,
                "rootfs": {"type": "layers", "diff_ids": ["sha256:" + "a" * 64]},
            }, "application/vnd.oci.image.config.v1+json")
            layer = self.blob(b"fixture-layer", "application/vnd.oci.image.layer.v1.tar+gzip")
            manifest = self.blob({"schemaVersion": 2, "mediaType": release.MANIFEST,
                                  "config": config, "layers": [layer]}, release.MANIFEST)
            descriptor = dict(manifest, platform={"os": os_name,
                                                   "architecture": "wrong" if wrong_platform and not children
                                                   else architecture})
            children.append(descriptor)
            for kind, predicate_type in release.ATTESTATIONS.items():
                kind_name = release.ATTESTATIONS[kind]
                if drop == kind_name:
                    continue
                statement_revision = "2" * 40 if wrong_revision and kind_name == "provenance" else REVISION
                subject_digest = "sha256:" + "f" * 64 if wrong_subject and kind_name == "sbom" else manifest["digest"]
                statement = {
                    "_type": "https://in-toto.io/Statement/v1",
                    "subject": [{"name": "fixture", "digest": {"sha256": subject_digest.split(":")[1]}}],
                    "predicateType": kind,
                    "predicate": ({
                        "buildDefinition": {"externalParameters": {"request": {
                            "args": {"label:" + release.REVISION: statement_revision},
                            "root": {"request": {"args": {"vcs:revision": statement_revision}}},
                        }}}
                    } if kind_name == "provenance" else {
                        "spdxVersion": "SPDX-2.3", "packages": [{"name": "fixture"}],
                    }),
                }
                statement_blob = self.blob(statement, "application/vnd.in-toto+json")
                attestation = self.blob({
                    "schemaVersion": 2,
                    "mediaType": release.MANIFEST,
                    "artifactType": "application/vnd.docker.attestation.manifest.v1+json",
                    "config": empty,
                    "layers": [statement_blob],
                    "subject": {key: manifest[key] for key in ("digest", "size", "mediaType")},
                }, release.MANIFEST)
                attestations.append(attestation)
        descriptors = children + attestations
        index = self.blob({"schemaVersion": 2, "mediaType": release.INDEX,
                           "manifests": descriptors}, release.INDEX)
        (self.root / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}\n')
        (self.root / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [index]}))
        return {"containerimage.digest": index["digest"]}


class ReleaseVerifierTests(unittest.TestCase):
    def fixture(self, **options):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        layout = Path(temp.name) / "layout"
        layout.mkdir()
        return layout, OciFixture(layout).build(**options)

    def test_valid_attested_multiarch_layout(self):
        layout, metadata = self.fixture()
        verified = release.verify(layout, metadata, REVISION, "vote")
        self.assertEqual(set(verified["platforms"]), set(release.PLATFORMS))
        for child in verified["platforms"].values():
            self.assertEqual(set(child["attestations"]), {"provenance", "sbom"})

    def test_missing_sbom_is_rejected(self):
        layout, metadata = self.fixture(drop="sbom")
        with self.assertRaisesRegex(ValueError, "Missing platform provenance or SBOM"):
            release.verify(layout, metadata, REVISION, "vote")

    def test_missing_provenance_is_rejected(self):
        layout, metadata = self.fixture(drop="provenance")
        with self.assertRaisesRegex(ValueError, "Missing platform provenance or SBOM"):
            release.verify(layout, metadata, REVISION, "vote")

    def test_wrong_attestation_subject_is_rejected(self):
        layout, metadata = self.fixture(wrong_subject=True)
        with self.assertRaises((KeyError, ValueError)):
            release.verify(layout, metadata, REVISION, "vote")

    def test_wrong_platform_is_rejected(self):
        layout, metadata = self.fixture(wrong_platform=True)
        with self.assertRaisesRegex(ValueError, "Unexpected or duplicate OCI platform"):
            release.verify(layout, metadata, REVISION, "vote")

    def test_wrong_provenance_revision_is_rejected(self):
        layout, metadata = self.fixture(wrong_revision=True)
        with self.assertRaisesRegex(ValueError, "Incorrect provenance"):
            release.verify(layout, metadata, REVISION, "vote")

    def test_credentials_in_build_metadata_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "credential-shaped"):
            release.validate_build_metadata({"provenance": "ghp_" + "x" * 40})
        with self.assertRaisesRegex(ValueError, "Sensitive key"):
            release.validate_build_metadata({"registry_password": "redacted"})

    def test_missing_scanner_evidence_is_rejected(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch.object(release, "PLATFORMS", ("linux/arm64",)), \
                patch.object(release, "CONTEXTS", {"vote": "vote"}):
            with self.assertRaisesRegex(ValueError, "missing scanner or SBOM evidence"):
                release.verify_scanner_evidence(Path(temp.name), {
                    "vote": {"platforms": {"linux/arm64": {"config": {"digest": "sha256:" + "a" * 64}}}}
                })

    def test_blocking_findings_are_rejected(self):
        scout = {"runs": [{"tool": {"driver": {"name": "Docker Scout", "rules": [{
            "id": "CVE-2099-0001", "properties": {"cvssV3_severity": "CRITICAL",
                "fixed_version": "1.2", "purls": ["pkg:generic/example@1"]},
        }]}}, "results": [{"ruleId": "CVE-2099-0001", "ruleIndex": 0}]}]}
        trivy = {"SchemaVersion": 2, "ArtifactType": "container_image", "Results": [{
            "Vulnerabilities": [{"Severity": "HIGH", "FixedVersion": "2.0", "VulnerabilityID": "CVE-2099-0002"}]
        }]}
        findings = release.scanner_failures(scout, trivy)
        self.assertTrue(any("CVE-2099-0001" in item for item in findings))
        self.assertTrue(any("CVE-2099-0002" in item for item in findings))

    def test_all_six_destinations_use_digest_preserving_copy_and_readback(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            event = output / "event.json"
            release.write(event, {"inputs": {"approve_publish": "true"},
                                  "repository": {"default_branch": "main"}})
            env = {
                "GITHUB_ACTIONS": "true", "GITHUB_REF_PROTECTED": "true",
                "GITHUB_SHA": REVISION, "GITHUB_REPOSITORY": "alfabarry29/example-voting-app",
                "GITHUB_EVENT_PATH": str(event), "GITHUB_REF": "refs/heads/main",
            }
            services = ("vote", "result", "worker", "db", "redis", "seed")
            images = {service: {"fixture": service} for service in services}
            release.write(output / "release-gate.json", {
                "revision": REVISION, "source_clean": True, "passed": True,
                "failures": {platform: [] for platform in release.PLATFORMS},
                "images": images, "scanner_evidence_sha256": {},
            })
            for service in services:
                release.write(output / f"{service}-build.json", {})
            with patch.object(release, "PUBLICATION_ENABLED", True), patch.dict(os.environ, env), \
                    patch.object(release, "verify", side_effect=lambda _, __, ___, service: images[service]) as verify, \
                    patch.object(release, "verify_scanner_evidence", return_value={}), \
                    patch.object(release.subprocess, "run") as inspect, patch.object(release, "run") as copy:
                inspect.return_value.returncode = 1
                inspect.return_value.stderr = "manifest unknown"
                release.promote(output, REVISION)

            destinations = [f"docker://ghcr.io/alfabarry29/voting-app-{service}:{REVISION}" for service in services]
            self.assertEqual([call.args[0][-1] for call in inspect.call_args_list], destinations)
            for i, destination in enumerate(destinations):
                upload, download = (call.args for call in copy.call_args_list[2 * i:2 * i + 2])
                self.assertEqual(upload[:4], ("skopeo", "copy", "--all", "--preserve-digests"))
                self.assertEqual(download[:4], upload[:4])
                self.assertEqual(upload[-1], destination)
                self.assertEqual(download[-2], destination)
            self.assertEqual(verify.call_count, 12)

    def test_publish_request_is_rejected_when_disabled(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(release, "PUBLICATION_ENABLED", False):
            with self.assertRaisesRegex(ValueError, "Registry publication is disabled"):
                release.promote(Path(temp), REVISION)


if __name__ == "__main__":
    unittest.main()
