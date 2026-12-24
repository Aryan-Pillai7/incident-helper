# Lambda entry point: connects the main flow to AWS and handles each alarm in the event.

import os
from functools import cache

from .alarm import parse_sns_event
from .aws import CloudWatchLogs, DynamoTable, gemini_from_ssm, metrics_logger, sns_notifier
from .gemini import DEFAULT_MODEL
from .helper import IncidentHelper


@cache
def _helper():
    env = os.environ
    return IncidentHelper(
        CloudWatchLogs(),
        DynamoTable(env["TABLE_NAME"]),
        gemini_from_ssm(env["GEMINI_KEY_PARAMETER"], env.get("GEMINI_MODEL") or DEFAULT_MODEL),
        sns_notifier(env["REPORT_TOPIC"]),
        metrics_logger(env["STAGE"]),
    )


def handler(event, context):
    return {"incidents": [_helper().handle(alarm).id for alarm in parse_sns_event(event)]}
