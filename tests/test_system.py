# Whole-system tests: every test goes from an alarm to the report an engineer would get.
# The Lambda tests use a simulated AWS and are skipped if boto3 and moto are not installed.

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from incident_helper.alarm import parse_sns_event
from incident_helper.cli import main
from incident_helper.gemini import Gemini
from incident_helper.helper import IncidentHelper
from incident_helper.local import FileTable, MemoryLogs, offline_model
from incident_helper.patterns import LogLine
from incident_helper.replay import build, load, replay

SECRETS = ["hunter2", "AKIAABCDEFGHIJKLMNOP", "asha@example.com", "4111 1111 1111 1111", "pgpass"]


@pytest.fixture
def gemini_server(monkeypatch):
    replies, prompts = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompts.append(body["contents"][0]["parts"][0]["text"])
            status = replies.pop(0)
            answer = {"candidates": [{"content": {"parts": [{"text": offline_model(prompts[-1])}]}}]}
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(answer if status == 200 else {}).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/{{model}}"
    monkeypatch.setattr("incident_helper.gemini.time.sleep", lambda _: None)
    yield Gemini("key", budget=10, url=url), replies, prompts
    server.shutdown()


@pytest.fixture
def aws(monkeypatch, gemini_server):
    pytest.importorskip("moto")
    boto3 = pytest.importorskip("boto3")
    from moto import mock_aws

    gemini, replies, prompts = gemini_server
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    with mock_aws():
        sns, sqs = boto3.client("sns"), boto3.client("sqs")
        topic = sns.create_topic(Name="reports")["TopicArn"]
        queue = sqs.create_queue(QueueName="inbox")["QueueUrl"]
        sns.subscribe(TopicArn=topic, Protocol="sqs", Endpoint="arn:aws:sqs:ap-south-1:123456789012:inbox")
        boto3.client("ssm").put_parameter(Name="/key", Value="secret", Type="SecureString")
        boto3.client("dynamodb").create_table(
            TableName="helper",
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": name, "AttributeType": "S"} for name in ("pk", "sk")],
        )
        monkeypatch.setenv("TABLE_NAME", "helper")
        monkeypatch.setenv("REPORT_TOPIC", topic)
        monkeypatch.setenv("GEMINI_KEY_PARAMETER", "/key")
        monkeypatch.setenv("STAGE", "staging")
        monkeypatch.setattr("incident_helper.aws.Gemini", lambda key, model: gemini)
        from incident_helper import lambda_handler

        lambda_handler._helper.cache_clear()

        def fire(number, fired, with_logs=True):
            incident = next(i for i in load() if i["id"] == number)
            event, lines = build(incident, fired)
            if with_logs:
                logs, group, stream = boto3.client("logs"), incident["service"], str(fired)
                if not logs.describe_log_groups(logGroupNamePrefix=group)["logGroups"]:
                    logs.create_log_group(logGroupName=group)
                logs.create_log_stream(logGroupName=group, logStreamName=stream)
                events = [{"timestamp": int(line.time * 1000), "message": line.text} for line in lines]
                logs.put_log_events(logGroupName=group, logStreamName=stream, logEvents=events)
            incident_id = lambda_handler.handler(event, None)["incidents"][0]
            sent = sqs.receive_message(QueueUrl=queue).get("Messages", [])
            return incident_id, json.loads(sent[0]["Body"])["Message"]

        yield fire, replies, prompts, boto3
        lambda_handler._helper.cache_clear()


def test_lambda_diagnoses_then_answers_the_repeat_from_the_saved_fix(aws, capsys):
    fire, replies, prompts, _ = aws
    now = int(time.time())
    replies.append(200)
    incident, report = fire("08", now - 7200)
    assert "certificate has expired" in report and "[tls_certificate]" in report
    metrics = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert metrics["Stage"] == "staging" and metrics["DiagnosisSeconds"] < 60

    assert not main(["resolve", incident, "--fix", "Renew it", "--table", "helper"])
    _, report = fire("08", now)
    assert "What fixed it: Renew it" in report and len(prompts) == 1


def test_lambda_still_reports_when_logs_model_or_key_are_unavailable(aws):
    fire, replies, _, boto3 = aws
    now = int(time.time())
    assert "logs could not be read" in fire("01", now, with_logs=False)[1]
    replies += [503, 503]
    report = fire("08", now - 7200)[1]
    assert "HTTP 503" in report and "certificate has expired" in report

    from incident_helper import lambda_handler

    lambda_handler._helper.cache_clear()
    boto3.client("ssm").delete_parameter(Name="/key")
    report = fire("12", now)[1]
    assert "key could not be read" in report and "No space left on device" in report


def test_gemini_gets_at_most_50_lines_and_no_secrets(gemini_server):
    gemini, replies, prompts = gemini_server
    incident = next(i for i in load() if i["id"] == "02")
    event, lines = build(incident, 1_800_000_000)
    leak = (
        "ERROR login password=hunter2 key AKIAABCDEFGHIJKLMNOP for asha@example.com "
        "card 4111 1111 1111 1111 via postgres://app:pgpass@db/orders"
    )
    logs = MemoryLogs({incident["service"]: [*lines, LogLine(1_799_999_990, leak)]})
    replies += [503, 200]
    helper = IncidentHelper(logs, FileTable(), gemini, lambda *_: None, lambda _: None)
    result = helper.handle(parse_sns_event(event)[0])
    assert result.source == "model" and result.causes[0].category == "db_contention"
    assert sum(row.startswith("P") for row in prompts[-1].splitlines()) == 50
    assert "ERROR | x1 |" in prompts[-1] and "login password=" in prompts[-1]
    assert not [secret for secret in SECRETS if secret in prompts[-1]]


def test_failed_and_duplicate_deliveries_send_one_report_and_ask_once():
    event, lines = build(load()[0], 1_800_000_000)
    prompts, reports = [], []

    def model(prompt):
        prompts.append(prompt)
        return offline_model(prompt)

    def broken(*message):
        raise RuntimeError("SNS is down")

    helper = IncidentHelper(MemoryLogs({"/ecs/orders": lines}), FileTable(), model, broken, lambda _: None)
    alarm = parse_sns_event(event)[0]
    with pytest.raises(RuntimeError):
        helper.handle(alarm)
    helper.notify = lambda *message: reports.append(message)
    helper.handle(alarm)
    helper.handle(alarm)
    assert len(prompts) == len(reports) == 1


def test_all_30_incidents_keep_the_root_cause_and_reuse_only_the_right_fix():
    rows = replay(offline_model, load())
    assert len(rows) == 30
    assert all(row["root_sent"] and row["repeat_solved"] and not row["wrong_reuse"] for row in rows)


def test_command_line_session(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert not main(["simulate", "02"])
    report = capsys.readouterr().out
    assert "Deadlock found" in report
    incident = report.split("Incident ")[1].split(":")[0]
    assert not main(["resolve", incident, "--fix", "Lock rows in ID order"])
    monkeypatch.setattr("incident_helper.cli.time.time", lambda: 1_900_000_000)
    assert not main(["simulate", "02"])
    assert "What fixed it: Lock rows in ID order" in capsys.readouterr().out
