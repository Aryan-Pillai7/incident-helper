# Reads the CloudWatch alarm inside an SNS event.

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime

LOG_GROUP = re.compile(r"\blogs?:\s*([\w./#-]+)")


@dataclass(frozen=True)
class Alarm:
    id: str
    name: str
    reason: str
    metric: str
    time: float
    log_group: str | None


def parse_sns_event(event):
    """Alarms that are firing. Recoveries and unrelated messages are skipped."""
    alarms = []
    for record in event.get("Records", []):
        try:
            message = json.loads(record["Sns"]["Message"])
        except (KeyError, TypeError, json.JSONDecodeError):
            continue
        if isinstance(message, dict) and "AlarmName" in message and message.get("NewStateValue") == "ALARM":
            alarms.append(_parse(message))
    return alarms


def _parse(message):
    trigger = message.get("Trigger") or {}
    changed = message["StateChangeTime"]
    # SNS can deliver a message twice, so the ID depends only on the alarm and when it fired.
    key = f"{message.get('AlarmArn', message['AlarmName'])}|{changed}"
    return Alarm(
        id=hashlib.sha256(key.encode()).hexdigest()[:12],
        name=message["AlarmName"],
        reason=message.get("NewStateReason", ""),
        metric=trigger.get("MetricName", ""),
        time=datetime.fromisoformat(changed).timestamp(),
        log_group=_log_group(message.get("AlarmDescription") or "", trigger),
    )


def _log_group(description, trigger):
    """'logs: <group>' in the alarm description wins. Lambda alarms work without it."""
    if found := LOG_GROUP.search(description):
        return found[1].rstrip(".")
    for dimension in trigger.get("Dimensions") or []:
        if dimension.get("name") == "FunctionName":
            return f"/aws/lambda/{dimension['value']}"
    return None
