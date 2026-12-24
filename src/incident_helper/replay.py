# Replays made-up incidents through the real flow and scores the answers.

import json
import random
import time
from datetime import datetime, timezone
from pathlib import Path

from .alarm import parse_sns_event
from .diagnosis import ModelError
from .helper import INCIDENT_WINDOW, MAX_LINES_SENT, IncidentHelper
from .local import FileTable, MemoryLogs
from .patterns import LogLine, parse_line, pattern_id, template_of

INCIDENTS = Path(__file__).parents[2] / "replays" / "incidents.json"

# What every service logs all day, including errors nobody has fixed.
USUAL = [
    ("INFO", "GET /health status=200", 180),
    ("INFO", "request {id} done in {n}ms status=200", 1500),
    ("INFO", "cache hit ratio {n}", 60),
    ("WARN", "cache miss for key {id}", 120),
    ("WARN", "response took {n}ms", 60),
    ("ERROR", "metrics agent flush failed: connection refused {ip}", 40),
    ("ERROR", "recommendations timed out, using default", 45),
]
# One-off lines, so the 50 line limit has something to cut.
AREAS = "account basket billing catalog courier currency invoice locale menu profile promo refund region stock tax".split()
ACTIONS = "archived checked cleaned compacted exported indexed loaded merged moved opened refreshed synced".split()


def load(path=INCIDENTS):
    return json.loads(Path(path).read_text("utf-8"))


def build(incident, fired, seed=0):
    """The SNS event and 30 minutes of logs for one incident."""
    rng = random.Random(f"{incident['id']}-{seed}")
    lines = []

    def log(level, text, second):
        text = text.replace("{n}", str(rng.randint(2, 9000))).replace("{id}", f"{rng.getrandbits(48):012x}")
        text = text.replace("{ip}", f"10.0.{rng.randint(0, 9)}.{rng.randint(1, 254)}")
        stamp = datetime.fromtimestamp(second, timezone.utc).isoformat(timespec="milliseconds")
        lines.append(LogLine(second, f"{stamp} {level} {text}"))

    for level, text, count in USUAL:
        for _ in range(count):
            log(level, text, fired - rng.uniform(0.1, 1799))
    for area in AREAS:
        for action in ACTIONS:
            if rng.random() < 0.7:
                log("INFO", f"{area} data {action}", fired - rng.uniform(0.1, 1799))
    for level, text, count, start in incident["root"] + incident["symptoms"]:
        log(level, text, fired - start)
        for _ in range(count - 1):
            log(level, text, fired - rng.uniform(0.1, start - 0.1))

    message = {
        "AlarmName": incident["alarm"],
        "AlarmArn": f"arn:aws:cloudwatch:local:000000000000:alarm:{incident['alarm']}",
        "AlarmDescription": f"logs: {incident['service']}",
        "NewStateValue": "ALARM",
        "NewStateReason": "Threshold Crossed: 3 datapoints were greater than the threshold (5.0).",
        "StateChangeTime": datetime.fromtimestamp(fired, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000"),
        "Trigger": {"MetricName": incident["alarm"], "Dimensions": []},
    }
    event = {"Records": [{"Sns": {"Message": json.dumps(message)}}]}
    return event, sorted(lines, key=lambda line: line.time)


def run_one(incident, model, table, fired, notify=lambda *_: None, seed=0):
    event, lines = build(incident, fired, seed)
    logs = MemoryLogs({incident["service"]: lines})
    helper = IncidentHelper(logs, table, model, notify, lambda _: None)
    return helper, helper.handle(parse_sns_event(event)[0]), lines


def replay(model, incidents, pause=0, seed=0):
    """First sight of every incident, then a repeat of each with its fix saved."""
    table, rows = FileTable(), []
    for number, incident in enumerate(incidents):
        if number and pause:
            time.sleep(pause)
        fired = 1_750_000_000 + number * 86_400
        started = time.perf_counter()
        # A fresh table, so no answer can come from an earlier incident.
        _, result, lines = run_one(incident, model, FileTable(), fired, seed=seed)
        seconds = time.perf_counter() - started
        root = pattern_of(incident["root"][0])
        ranked = [cause.category for cause in result.causes]
        latest = [line for line in lines if line.time >= fired - INCIDENT_WINDOW][-MAX_LINES_SENT:]
        rows.append(
            {
                "id": incident["id"],
                "title": incident["title"],
                "cause": incident["cause"],
                "ranked": ranked,
                "rank": ranked.index(incident["cause"]) + 1 if incident["cause"] in ranked else None,
                "note": result.note,
                "seconds": seconds,
                "root_sent": root in {p["id"] for p in result.patterns},
                "root_in_latest": root in {pattern_id(template_of(parse_line(line.text)[1])) for line in latest},
            }
        )
    for number, (incident, row) in enumerate(zip(incidents, rows)):
        # Every fix saved so far is in the table, so a wrong match is possible and would be counted.
        fired = 1_760_000_000 + number * 86_400
        helper, first, _ = run_one(incident, _silent_model, table, fired, seed=seed + 1)
        row["wrong_reuse"] = first.source == "knowledge base"
        helper.knowledge.save_fix(
            first, f"fix {incident['id']}", summary=incident["title"], category=incident["cause"], pattern=pattern_of(incident["root"][0])
        )
    for number, (incident, row) in enumerate(zip(incidents, rows)):
        _, again, _ = run_one(incident, _silent_model, table, 1_770_000_000 + number * 86_400, seed=seed + 2)
        row["repeat_solved"] = bool(again.causes) and again.causes[0].next_step == f"fix {incident['id']}"
    return rows


def pattern_of(root):
    level, text, *_ = root
    filled = text.replace("{n}", "42").replace("{id}", "0a1b2c3d4e5f").replace("{ip}", "10.0.0.1")
    return pattern_id(template_of(parse_line(f"{level} {filled}")[1]))


def _silent_model(prompt):
    raise ModelError("The model is off in this step.")


def summary(rows):
    count = lambda test: sum(map(bool, map(test, rows)))
    total = len(rows)
    return "\n".join(
        [
            f"Correct cause first:            {count(lambda r: r['rank'] == 1)}/{total}",
            f"Correct cause in the top 3:     {count(lambda r: r['rank'])}/{total}",
            f"Slowest diagnosis:              {max(r['seconds'] for r in rows):.1f} s",
            f"Root cause line among the 50:   {count(lambda r: r['root_sent'])}/{total}"
            f"  (just taking the latest 50: {count(lambda r: r['root_in_latest'])}/{total})",
            f"Repeats answered with the fix:  {count(lambda r: r['repeat_solved'])}/{total}  (no model call)",
            f"New incidents given an old fix: {count(lambda r: r['wrong_reuse'])}/{total}",
        ]
    )
