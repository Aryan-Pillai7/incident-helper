# The AWS side: CloudWatch Logs, DynamoDB, SNS, SSM and metrics.

import json
import time

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .diagnosis import ModelError
from .gemini import Gemini
from .helper import LogsError
from .patterns import LogLine

CONFIG = Config(connect_timeout=3, read_timeout=8, retries={"mode": "standard", "max_attempts": 3})
NAMESPACE = "IncidentHelper"


class CloudWatchLogs:
    def __init__(self, budget=8):
        self.client, self.budget = boto3.client("logs", config=CONFIG), budget

    def read(self, log_group, start, end, limit):
        """Lines in time order, and whether some were left out to stay within the limits."""
        lines, token, deadline = [], {}, time.monotonic() + self.budget
        window = {"startTime": int(start * 1000), "endTime": int(end * 1000) - 1}
        while True:
            try:
                page = self.client.filter_log_events(logGroupName=log_group, **window, **token)
            except (ClientError, BotoCoreError) as error:
                raise LogsError(f"The logs could not be read: {error}") from error
            lines += [LogLine(event["timestamp"] / 1000, event["message"]) for event in page["events"]]
            more = page.get("nextToken")
            if not more or len(lines) >= limit or time.monotonic() > deadline:
                return sorted(lines, key=lambda line: line.time)[:limit], bool(more) or len(lines) > limit
            token = {"nextToken": more}


class DynamoTable:
    def __init__(self, name):
        self.table = boto3.resource("dynamodb", config=CONFIG).Table(name)

    def get(self, pk, sk):
        return self.table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")

    def put(self, item):
        self.table.put_item(Item=item)

    def query(self, pk):
        request = {"KeyConditionExpression": "pk = :pk", "ExpressionAttributeValues": {":pk": pk}}
        items = []
        while True:
            page = self.table.query(**request)
            items += page["Items"]
            if "LastEvaluatedKey" not in page:
                return items
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def sns_notifier(topic):
    client = boto3.client("sns", config=CONFIG)
    return lambda subject, text: client.publish(TopicArn=topic, Subject=subject, Message=text)


def gemini_from_ssm(parameter, model):
    """Fetches the API key on first use, so a missing key still leaves a report without a diagnosis."""
    client, ready = boto3.client("ssm", config=CONFIG), []

    def ask(prompt):
        if not ready:
            try:
                key = client.get_parameter(Name=parameter, WithDecryption=True)["Parameter"]["Value"]
            except (ClientError, BotoCoreError) as error:
                raise ModelError("The Gemini API key could not be read from SSM.") from error
            ready.append(Gemini(key, model))
        return ready[0](prompt)

    return ask


def metrics_logger(stage):
    """CloudWatch turns these log lines into metrics, so no extra call or permission is needed."""

    def emit(values):
        metrics = [{"Name": n, "Unit": "Seconds" if "Seconds" in n else "Count"} for n in values]
        directive = {"Namespace": NAMESPACE, "Dimensions": [["Stage"]], "Metrics": metrics}
        meta = {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [directive]}
        print(json.dumps({"_aws": meta, "Stage": stage, **values}))

    return emit
