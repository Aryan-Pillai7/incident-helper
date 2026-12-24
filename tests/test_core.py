# Runs the core flow end to end with local stand-ins.

import json

import pytest

from incident_helper.alarm import parse_sns_event
from incident_helper.diagnosis import ModelError, build_prompt, parse_answer
from incident_helper.helper import MAX_LINES_SENT, IncidentHelper
from incident_helper.local import FileTable, MemoryLogs, offline_model
from incident_helper.patterns import LogLine, group, parse_line, redact, template_of

GROUP = "/ecs/orders"
FIRED = 1_766_570_400  # 2025-12-24T10:00:00Z
POOL = "ERROR connection pool exhausted after {} ms"
CHECKOUT = "ERROR checkout failed for order {} status=500"


def sns(state="ALARM", minute=0, description=f"High errors. logs: {GROUP}", **trigger):
    message = {
        "AlarmName": "orders-5xx",
        "AlarmArn": "arn:aws:cloudwatch:ap-south-1:1:alarm:orders-5xx",
        "AlarmDescription": description,
        "NewStateValue": state,
        "NewStateReason": "Threshold crossed",
        "StateChangeTime": f"2025-12-24T10:{minute:02}:00.000+0000",
        "Trigger": {"MetricName": "5xx", **trigger},
    }
    return {"Records": [{"Sns": {"Message": json.dumps(message)}}]}


def incident_logs(errors, minute=0):
    fired = FIRED + minute * 60
    quiet = [LogLine(fired - 1800 + i, f"INFO served request {i} status=200") for i in range(1800)]
    chronic = [LogLine(fired - 1790 + i * 30, f"ERROR metrics agent failed, retry {i}") for i in range(59)]
    trouble = [LogLine(fired - 300 + i, text.format(i)) for i in range(40) for text in errors]
    return sorted(quiet + chronic + trouble, key=lambda line: line.time)


class World:
    def __init__(self, model=offline_model):
        self.logs, self.table, self.sent, self.metrics, self.prompts = MemoryLogs({}), FileTable(), [], [], []

        def spy(prompt):
            self.prompts.append(prompt)
            return model(prompt)

        self.helper = IncidentHelper(
            self.logs, self.table, spy, lambda *m: self.sent.append(m), self.metrics.append, lambda: FIRED + 5
        )

    def fire(self, errors, minute=0):
        self.logs.groups[GROUP] = incident_logs(errors, minute)
        return self.helper.handle(parse_sns_event(sns(minute=minute))[0])


def test_first_diagnosis_then_instant_repeat():
    world = World()
    first = world.fire([CHECKOUT, POOL])
    assert first.source == "model" and first.causes[0].category == "db_connections"
    assert "connection pool exhausted" in world.sent[0][1]

    world.helper.knowledge.save_fix(first, "Raise the pool size to 40")
    again = world.fire([CHECKOUT, POOL], minute=30)
    assert again.source == "knowledge base" and again.causes[0].next_step == "Raise the pool size to 40"
    assert len(world.prompts) == 1
    assert [m["KnowledgeBaseHits"] for m in world.metrics] == [0, 1]


def test_shared_symptom_does_not_reuse_the_wrong_fix():
    world = World()
    world.helper.knowledge.save_fix(world.fire([CHECKOUT, POOL]), "Raise the pool size")
    other = world.fire([CHECKOUT, "ERROR write failed: no space left on device {}"], minute=30)
    assert other.source == "model" and other.causes[0].category == "disk_full"


def test_duplicate_delivery_is_answered_once():
    world = World()
    world.fire([POOL])
    world.fire([POOL])
    assert len(world.prompts) == len(world.sent) == len(world.metrics) == 1


def test_failed_notification_is_retried_without_the_model():
    world, attempts = World(), []

    def flaky(*message):
        attempts.append(message)
        if len(attempts) == 1:
            raise RuntimeError("SNS is down")

    world.helper.notify = flaky
    with pytest.raises(RuntimeError):
        world.fire([POOL])
    assert world.fire([POOL]).notified and len(attempts) == 2 and len(world.prompts) == 1


def test_model_failure_still_reports_the_errors():
    def broken(prompt):
        raise ModelError("Gemini answered HTTP 503.")

    world = World(broken)
    incident = world.fire([POOL])
    assert incident.source == "none" and world.metrics[0]["Undiagnosed"] == 1
    assert "HTTP 503" in world.sent[0][1] and "connection pool exhausted" in world.sent[0][1]


def test_only_the_best_50_lines_are_sent():
    words = [a + b for a in "abcdefghij" for b in "klmnopqrst"]
    lines = [LogLine(i, f"INFO step {word} done") for i, word in enumerate(words)]
    patterns = group(lines + [LogLine(200, "ERROR the one that matters")])
    assert len(patterns) == 101 and patterns[0].template == "the one that matters"

    world = World()
    world.logs.groups[GROUP] = [LogLine(FIRED - 200 + i, line.text) for i, line in enumerate(lines)]
    world.helper.handle(parse_sns_event(sns())[0])
    assert sum(row.startswith("P") for row in world.prompts[0].splitlines()) == MAX_LINES_SENT


def test_usual_errors_rank_below_new_ones():
    logs = incident_logs([CHECKOUT, POOL])
    patterns = group([l for l in logs if l.time >= FIRED - 600], [l for l in logs if l.time < FIRED - 600])
    assert [p.template for p in patterns[:2]] == [
        "checkout failed for order <n> status=500",
        "connection pool exhausted after <n> ms",
    ]


@pytest.mark.parametrize(
    "a, b, same",
    [
        ("user 12 at 10.0.0.1:80", "user 9 at 10.2.0.7:443", True),
        ("order 9fK2x failed", "order 77aB1 failed", True),
        ("id 5f0c2d9e-1111-2222-3333-444455556666", "id aaaabbbb-1111-2222-3333-44445555ffff", True),
        ("GET /x status=404", "GET /x status=503", False),
        ("disk is full", "pool is full", False),
    ],
)
def test_similar_lines_share_a_pattern(a, b, same):
    assert (template_of(a) == template_of(b)) is same


def test_line_formats():
    assert parse_line("2025-12-24T10:00:00Z [CRITICAL] db - gone") == ("FATAL", "db - gone")
    assert parse_line('{"level":"warning","message":"slow","error":"5s"}') == ("WARN", "slow 5s")
    assert parse_line("Task timed out after 3.00 seconds")[0] == "ERROR"
    trace = "ERROR Boom\n  at A\nCaused by: SQLException: gone\n  at B"
    assert parse_line(trace) == ("ERROR", "Boom | Caused by: SQLException: gone")


def test_secrets_never_reach_the_model():
    secrets = ["hunter2", "AKIAABCDEFGHIJKLMNOP", "eyJhbGci.eyJzdWIi.c2ln", "asha@example.com", "4111 1111 1111 1111", "pgpass"]
    line = (
        "ERROR login password=hunter2 key AKIAABCDEFGHIJKLMNOP Authorization: Bearer eyJhbGci.eyJzdWIi.c2ln "
        "for asha@example.com card 4111 1111 1111 1111 via postgres://app:pgpass@db/orders"
    )
    alarm = parse_sns_event(sns())[0]
    prompt = build_prompt(alarm, group([LogLine(FIRED, line)]))
    assert "login" in prompt and not [s for s in secrets if s in prompt or s in redact(line)]


def test_answers_must_cite_the_logs():
    patterns = group([LogLine(1, "ERROR x")])
    cause = {"category": "memory", "summary": "s", "next_step": "n"}
    real, invented = {**cause, "evidence": ["P1", "P9"]}, {**cause, "evidence": ["P9"]}
    kept = parse_answer(json.dumps({"causes": [invented, real]}), patterns)
    assert [c.evidence for c in kept] == [[patterns[0].id]]
    for bad in ("not json", "[]", "{}", '{"causes": null}', json.dumps({"causes": [invented]})):
        with pytest.raises(ModelError):
            parse_answer(bad, patterns)


def test_alarm_messages():
    assert parse_sns_event(sns("OK")) == [] and parse_sns_event({"Records": [{"Sns": {"Message": "hi"}}]}) == []
    alarm = parse_sns_event(sns(description="", Dimensions=[{"name": "FunctionName", "value": "pay"}]))[0]
    assert (alarm.log_group, alarm.time) == ("/aws/lambda/pay", FIRED)
    unknown = parse_sns_event(sns(description=""))[0]
    assert "logs: <log group>" in World().helper.handle(unknown).note


def test_fixes_survive_a_restart(tmp_path):
    path = tmp_path / "table.json"
    world = World()
    world.helper.knowledge.table = FileTable(path)
    incident = world.fire([POOL])
    world.helper.knowledge.save_fix(incident, "Raise it")
    world.helper.knowledge.table = FileTable(path)
    assert world.fire([POOL], minute=30).source == "knowledge base"
    with pytest.raises(ValueError):
        world.helper.knowledge.save_fix(incident, "x", pattern="nope")
