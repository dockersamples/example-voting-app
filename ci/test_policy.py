import unittest

from policy import credential_markers, image_checks, vulnerability_blocks


def scan(severity, fix):
    return {"runs": [{"tool": {"driver": {"name": "Docker Scout", "rules": [
        {"id": "CVE-TEST", "properties": {"cvssV3_severity": severity,
                                         "fixed_version": fix, "purls": ["pkg:test/demo@1"]}}
    ]}}, "results": [{"ruleId": "CVE-TEST", "ruleIndex": 0}]}]}


class PolicyTests(unittest.TestCase):
    def test_critical_without_patch_blocks(self):
        self.assertTrue(vulnerability_blocks(scan("CRITICAL", "not fixed")))

    def test_fixable_high_blocks(self):
        self.assertTrue(vulnerability_blocks(scan("HIGH", "2.0")))
        self.assertFalse(vulnerability_blocks(scan("HIGH", "not fixed")))

    def test_missing_scan_fails_closed(self):
        with self.assertRaises(ValueError):
            vulnerability_blocks({"runs": []})

    def test_root_and_wrong_arch_block(self):
        image = {"Os": "linux", "Architecture": "amd64", "Config": {"User": "0"}}
        self.assertEqual(len(image_checks(image, "linux/arm64", True)), 2)

    def test_synthetic_password_blocks(self):
        self.assertTrue(credential_markers("fixture.yml", b'POSTGRES_PASSWORD: "fixture-value"'))
        self.assertFalse(credential_markers("fixture.yml", b'POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}'))


if __name__ == "__main__":
    unittest.main()
