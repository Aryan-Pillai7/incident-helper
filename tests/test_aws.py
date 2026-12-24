# Runs the real Lambda handler against a simulated AWS. Skipped if boto3 and moto are not installed.

import json
import time

import pytest

pytest.importorskip("moto")
boto3 = pytest.importorskip("boto3")
from moto import mock_aws

from incident_helper.local import offline_model
from incident_helper.replay import build, load


@pytest.fixture
def aws(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    with mock_aws():
        sns, sqs = boto3.client("sns"), boto3.client("sqs")
        topic = sns.create_topic(Name="reports")["TopicArn"]
        queue = sqs.create_queue(QueueName="inbox")["QueueUrl"]
        sns.subscribe(TopicArn=topic, Protocol="sqs", Endpoint="arn:aws:sqs:ap-south-1:123456789012:inbox")
        boto3.client("ssm").put_parameter(Name="/key", Value="secret", Type="SecureString")
        keys = [("pk", "HASH"), ("sk", "RANGE")]
        boto3.client("dynamodb").create_table(
            TableName="helper",
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": n, "KeyType": t} for n, t in keys],
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n, _ in keys],
        )
        for name, value in {
            "TABLE_NAME": "helper", "REPORT_TOPIC": topic, "GEMINI_KEY_PARAMETER": "/key", "STAGE": "staging"
        }.items():
            monkeypatch.setenv(name, value)
        prompts = []

        class FakeGemini:
            def __init__(self, key, model):
                assert key == "secret"

            def __call__(self, prompt):
                prompts.append(prompt)
                return offline_model(prompt)

        monkeypatch.setattr("incident_helper.aws.Gemini", FakeGemini)
        from incident_helper import lambda_handler

        lambda_handler._helper.cache_clear()

        def inbox():
            found = sqs.receive_message(QueueUrl=queue, MaxNumberOfMessages=10).get("Messages", [])
            return [json.loads(m["Body"]) for m in found]

        yield lambda_handler.handler, prompts, inbox
        lambda_handler._helper.cache_clear()


def fire(handler, number, fired, write_logs=True):
    incident = next(i for i in load() if i["id"] == number)
    event, lines = build(incident, fired)
    if write_logs:
        logs, group = boto3.client("logs"), incident["service"]
        if not logs.describe_log_groups(logGroupNamePrefix=group)["logGroups"]:
            logs.create_log_group(logGroupName=group)
        logs.create_log_stream(logGroupName=group, logStreamName=str(fired))
        logs.put_log_events(
            logGroupName=group,
            logStreamName=str(fired),
            logEvents=[{"timestamp": int(line.time * 1000), "message": line.text} for line in lines],
        )
    return handler(event, None)["incidents"][0]


def test_alarm_to_report_to_instant_repeat(aws, capsys):
    handler, prompts, inbox = aws
    now = int(time.time())
    incident = fire(handler, "08", now - 7200)
    report = inbox()[0]
    assert report["Subject"] == "[tls certificate] payments 5xx errors"
    assert "certificate has expired" in report["Message"] and len(prompts) == 1

    metrics = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert metrics["Stage"] == "staging" and metrics["DiagnosisSeconds"] < 60
    assert {m["Name"] for m in metrics["_aws"]["CloudWatchMetrics"][0]["Metrics"]} < set(metrics)

    from incident_helper.cli import main

    assert not main(["resolve", incident, "--fix", "Renew it", "--table", "helper"])
    fire(handler, "08", now)
    assert "What fixed it: Renew it" in inbox()[0]["Message"] and len(prompts) == 1


def test_missing_logs_or_key_still_send_a_report(aws):
    handler, prompts, inbox = aws
    now = int(time.time())
    fire(handler, "01", now, write_logs=False)
    assert "logs could not be read" in inbox()[0]["Message"]

    boto3.client("ssm").delete_parameter(Name="/key")
    fire(handler, "08", now)
    message = inbox()[0]["Message"]
    assert "key could not be read" in message and "certificate has expired" in message and not prompts
