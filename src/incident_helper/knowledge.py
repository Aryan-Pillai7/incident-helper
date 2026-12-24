# Remembers incidents and the fixes that worked.

import json
from dataclasses import asdict, dataclass, field

from .diagnosis import Cause

MIN_OVERLAP = 0.5
SIGNATURE_SIZE = 10
KEEP_INCIDENTS = 90 * 24 * 3600


@dataclass
class Incident:
    id: str
    alarm: str
    log_group: str
    time: float
    source: str  # "knowledge base", "model" or "none"
    causes: list[Cause]
    patterns: list[dict]
    signature: list[str]
    lines_read: int = 0
    note: str = ""
    notified: bool = False


@dataclass
class Fix:
    log_group: str
    pattern: str
    category: str
    summary: str
    fix: str
    incident: str
    signature: list[str] = field(default_factory=list)


def signature_of(patterns):
    """The top new or rising errors, which together identify an incident."""
    return [p.id for p in patterns if p.is_rising_error][:SIGNATURE_SIZE]


class KnowledgeBase:
    """Works on any table with get, put and query, so DynamoDB and the local file behave the same."""

    def __init__(self, table):
        self.table = table

    def get_incident(self, incident_id):
        item = self.table.get(f"incident#{incident_id}", "incident")
        if item is None:
            return None
        data = json.loads(item["body"])
        return Incident(**{**data, "causes": [Cause(**cause) for cause in data["causes"]]})

    def save_incident(self, incident):
        self.table.put(
            {
                "pk": f"incident#{incident.id}",
                "sk": "incident",
                "body": json.dumps(asdict(incident)),
                "expires": int(incident.time + KEEP_INCIDENTS),
            }
        )

    def find_fix(self, log_group, patterns):
        """The best saved fix whose key pattern is rising here and whose other errors overlap enough."""
        rising = {p.id for p in patterns if p.is_rising}
        current = set(signature_of(patterns))
        best, best_overlap = None, 0
        for item in self.table.query(f"fixes#{log_group}"):
            fix = Fix(**json.loads(item["body"]))
            if fix.pattern not in rising:
                continue
            saved = set(fix.signature)
            overlap = len(saved & current) / len(saved | current) if saved | current else 1
            if overlap >= MIN_OVERLAP and overlap > best_overlap:
                best, best_overlap = fix, overlap
        return best

    def save_fix(self, incident, fix, cause=1, summary=None, category=None, pattern=None):
        """Saves what fixed an incident. `cause` is the diagnosis that was right, counting from 1."""
        chosen = incident.causes[cause - 1] if 0 < cause <= len(incident.causes) else None
        if chosen is None and not (summary and pattern):
            raise ValueError("That incident has no such cause. Give a summary and a pattern ID instead.")
        known = [p["id"] for p in incident.patterns]
        key = pattern or chosen.evidence[0]
        if key not in known:
            raise ValueError(f"Pattern {key} is not part of incident {incident.id}.")
        saved = Fix(
            log_group=incident.log_group,
            pattern=key,
            category=category or (chosen.category if chosen else "other"),
            summary=summary or chosen.summary,
            fix=fix,
            incident=incident.id,
            signature=incident.signature,
        )
        self.table.put({"pk": f"fixes#{saved.log_group}", "sk": saved.pattern, "body": json.dumps(asdict(saved))})
        return saved
