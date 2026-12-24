# Local stand-ins for AWS and Gemini. Nothing here uses the network.

import json
import re
from pathlib import Path

from .diagnosis import MAX_CAUSES


class MemoryLogs:
    def __init__(self, groups):
        self.groups = groups

    def read(self, log_group, start, end, limit):
        found = [line for line in self.groups.get(log_group, []) if start <= line.time < end]
        return found[:limit], len(found) > limit


class FileTable:
    """A tiny DynamoDB: same keys and calls, kept in a JSON file, or in memory without a path."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.items = json.loads(self.path.read_text("utf-8")) if self.path and self.path.exists() else []

    def get(self, pk, sk):
        return next((i for i in self.items if (i["pk"], i["sk"]) == (pk, sk)), None)

    def query(self, pk):
        return [i for i in self.items if i["pk"] == pk]

    def put(self, item):
        self.items = [i for i in self.items if (i["pk"], i["sk"]) != (item["pk"], item["sk"])] + [item]
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.items, indent=1), "utf-8")


# Generic keywords only. This is a stand-in to run the pipeline offline, not a measure of Gemini.
KEYWORDS = {
    "db_connections": r"connection pool|too many (clients|connections)|connection slots",
    "db_contention": r"deadlock|lock wait|lock timeout|slow query",
    "schema_mismatch": r"column .* does not exist|unknown column|unknown field|no such table|incompatible schema",
    "memory": r"out of ?memory|heap space|oomkilled|memoryerror|cannot allocate memory",
    "disk_full": r"no space left|disk full|too many open files",
    "dependency_down": r"connection refused|bad gateway|service unavailable|circuit .*open|read timed out",
    "rate_limited": r"rate limit|too many requests|throttl|quota",
    "credentials": r"expired ?token|invalid credentials|authentication failed|token (is|has) expired",
    "permissions": r"access ?denied|not authorized|permission denied|forbidden",
    "tls_certificate": r"certificate|ssl|x509",
    "dns": r"name or service not known|nxdomain|getaddrinfo|could not resolve",
    "configuration": r"missing (required )?(setting|environment|config)|invalid config|keyerror: '[A-Z_]+'",
    "code_bug": r"nullpointer|nonetype|typeerror|indexerror|undefined is not|division by zero",
    "capacity": r"queue (is )?full|backlog|cpu .*100|task rejected",
    "bad_input": r"malformed|unexpected token|invalid json|could not parse|unsupported (format|encoding)",
}


def offline_model(prompt):
    """Answers like the model would, using keywords on the lines in the prompt."""
    scores, evidence = {}, {}
    for row in prompt.splitlines():
        found = re.match(r"(P\d+) \| (\w+) \| x\d+ \| [^|]+ \| (\w+) \| (.*)", row)
        if not found:
            continue
        ref, level, trend, text = found.groups()
        weight = {"new": 3, "rising": 2}.get(trend, 0.2) * {"FATAL": 3, "ERROR": 2}.get(level, 1)
        for category, words in KEYWORDS.items():
            if re.search(words, text, re.I):
                scores[category] = scores.get(category, 0) + weight
                evidence.setdefault(category, []).append((weight, ref, text))
    causes = []
    for category in sorted(scores, key=scores.get, reverse=True)[:MAX_CAUSES]:
        hits = sorted(evidence[category], key=lambda hit: -hit[0])
        causes.append(
            {
                "category": category,
                "summary": f"Looks like {category.replace('_', ' ')}: {hits[0][2][:120]}",
                "evidence": [ref for _, ref, _ in hits],
                "next_step": "Check the evidence below (offline stand-in, no real advice).",
            }
        )
    return json.dumps({"causes": causes})
