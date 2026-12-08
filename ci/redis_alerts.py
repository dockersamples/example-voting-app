"""Read-only Redis stream sampling and alert transitions for the isolated rehearsal."""
import json
import subprocess
from dataclasses import dataclass

# One snapshot keeps the group's pending count and oldest ID consistent.
SNAPSHOT = """
local groups = redis.call('XINFO', 'GROUPS', KEYS[1])
for _, fields in ipairs(groups) do
  local info = {}
  for i = 1, #fields, 2 do info[fields[i]] = fields[i+1] end
  if info.name == ARGV[1] then
    local p = redis.call('XPENDING', KEYS[1], ARGV[1])
    local now = redis.call('TIME')
    local age = 0
    if p[1] > 0 then
      local milliseconds = tonumber(string.match(p[2], '^(%d+)-'))
      age = math.max(0, now[1] * 1000 + math.floor(now[2] / 1000) - milliseconds)
    end
    return {info.lag or false, p[1], age}
  end
end
return redis.error_reply('Requested group not found')
"""

@dataclass(frozen=True)
class Sample:
    lag: int | None
    pending: int
    oldest_ms: int


def collect(container, stream, group):
    if not container.startswith("voting-ci-redis-"):
        raise ValueError("Collector is restricted to the disposable alert rehearsal")
    result = subprocess.check_output(
        ["docker", "exec", container, "redis-cli", "--json", "EVAL_RO", SNAPSHOT,
         "1", stream, group],
        text=True, timeout=10,
    )
    return Sample(*json.loads(result))


class Alerts:
    def __init__(self):
        self.since = {}
        self.last_sample = None
        self.last_state = "ok"

    def evaluate(self, now, sample):
        if self.last_sample is not None:
            gap = now - self.last_sample
            if gap <= 0 or gap > 15:
                self.since.clear()
        self.last_sample = now

        def held(key, condition, seconds):
            if not condition:
                self.since.pop(key, None)
                return False
            return now - self.since.setdefault(key, now) >= seconds

        warning = False
        critical = False
        for metric, value in (("lag", sample.lag), ("pending", sample.pending)):
            warning |= held(metric + "_warning", value is not None and value >= 25, 60)
            critical |= held(metric + "_critical", value is not None and value >= 100, 120)
        warning |= held("age_warning", sample.oldest_ms >= 30_000, 10)
        critical |= sample.oldest_ms >= 120_000

        state = ("critical" if critical else "warning" if warning else
                 "telemetry_degraded" if sample.lag is None else "ok")
        if state == self.last_state:
            return None
        self.last_state = state
        actions = {
            "ok": "Confirm lag and pending recover and close the incident",
            "telemetry_degraded": "Inspect group metadata and restore lag sampling",
            "warning": "Inspect Worker, PostgreSQL, Redis health and oldest delivery",
            "critical": "Page the operator, check persistence/capacity and consider approved ingress fencing",
        }
        return {"severity": state, "action": actions[state], "lag": sample.lag,
                "pending": sample.pending, "oldest_pending_ms": sample.oldest_ms}
