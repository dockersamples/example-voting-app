"""Fail-closed digest and vulnerability policy for local build outputs."""

import re

DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
SECRET = re.compile(
    rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    rb"|(?:AKIA|ASIA)[A-Z0-9]{16}"
    rb"|(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"
    rb"|xox[baprs]-[A-Za-z0-9-]{12,}"
    rb"|(?:postgres(?:ql)?|redis|mysql)://[^\s:/]+:[^\s@/]+@"
    rb"|(?i:POSTGRES_PASSWORD:-[A-Za-z0-9]|Password[ \t]*=[ \t]*[A-Za-z0-9._-]+;)"
)
PASSWORD_YAML = re.compile(rb'(?m)^[ \t]*POSTGRES_PASSWORD[ \t]*:[ \t]*["\x27]?[A-Za-z0-9]')


def credential_markers(path, data):
    if SECRET.search(data):
        return True
    if path == "k8s-specifications/db-deployment.yaml":
        setting = re.compile(rb"(?m)^([ \t]*-[ \t]*name:[ \t]*POSTGRES_PASSWORD[ \t]*\n[ \t]*value:[ \t]*)([^\n]+)")
        return any(value.strip() != b"postgres" for _, value in setting.findall(data))
    if path == "docker-stack.yml":
        data = data.replace(b'POSTGRES_PASSWORD: "postgres"', b"", 1)
    return bool(PASSWORD_YAML.search(data))


def vulnerability_blocks(scan):
    runs = scan["runs"]
    if not runs:
        raise ValueError("Scanner returned no runs")
    blockers = set()
    for run in runs:
        if run["tool"]["driver"]["name"].lower() not in {"docker scout", "docker-scout"}:
            raise ValueError("Unexpected scanner")
        if any(item.get("executionSuccessful") is False for item in run.get("invocations", [])):
            raise ValueError("Scanner invocation failed")
        rules = {item["id"]: item["properties"] for item in run["tool"]["driver"].get("rules", [])}
        for result in run["results"]:
            # Rule IDs can repeat for different packages, so prefer the referenced index.
            index = result.get("ruleIndex")
            rule = run["tool"]["driver"]["rules"][index]["properties"] if index is not None else rules[result["ruleId"]]
            severity = rule["cvssV3_severity"].upper()
            fixed = rule["fixed_version"]
            if severity == "CRITICAL" or (severity == "HIGH" and fixed.strip().lower() not in
                                          {"not fixed", "unfixed", "unknown", "n/a", ""}):
                blockers.add((result["ruleId"], rule["purls"][0], severity))
    return sorted(blockers)


def image_checks(image, platform, app):
    failures = []
    os_name, arch = platform.split("/")
    if (image["Os"], image["Architecture"]) != (os_name, arch):
        failures.append("image platform differs from requested platform")
    user = image["Config"].get("User", "").split(":")[0]
    if app and (not user.isdecimal() or int(user) == 0):
        failures.append("application image must declare a numeric non-root USER")
    for entry in image["Config"].get("Env", []):
        name, _, value = entry.partition("=")
        if value and re.search(r"PASSWORD$|TOKEN$|SECRET$|PRIVATE_KEY$|ACCESS_KEY", name, re.I):
            failures.append(f"sensitive image configuration key: {name}")
        if SECRET.search(value.encode()):
            failures.append(f"credential-shaped value in image configuration: {name}")
    return failures
