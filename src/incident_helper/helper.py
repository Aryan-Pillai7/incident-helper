# Main flow: alarm, logs, patterns, known fix or model, report.
# If the logs or the model are unavailable, the report still goes out and says so.
# A retry after a failed notification sends the saved answer instead of asking the model again.

import time

from .diagnosis import Cause, ModelError, build_prompt, parse_answer
from .knowledge import Incident, KnowledgeBase, signature_of
from .patterns import group
from .report import subject_of, text_of

MAX_LINES_SENT = 50
INCIDENT_WINDOW = 10 * 60
BASELINE_WINDOW = 20 * 60
MAX_LINES_READ = 10_000


class LogsError(Exception):
    pass


class IncidentHelper:
    def __init__(self, logs, table, model, notify, metrics, clock=time.time):
        self.logs, self.model, self.notify, self.metrics, self.clock = logs, model, notify, metrics, clock
        self.knowledge = KnowledgeBase(table)

    def handle(self, alarm):
        incident = self.knowledge.get_incident(alarm.id)
        if incident is None:
            started = self.clock()
            incident = self._diagnose(alarm)
            self.knowledge.save_incident(incident)
            now = self.clock()
            self.metrics(
                {
                    "DiagnosisSeconds": now - started,
                    "SecondsSinceAlarm": max(now - alarm.time, 0),
                    "KnowledgeBaseHits": int(incident.source == "knowledge base"),
                    "Undiagnosed": int(incident.source == "none"),
                }
            )
        if not incident.notified:
            self.notify(subject_of(incident), text_of(incident))
            incident.notified = True
            self.knowledge.save_incident(incident)
        return incident

    def _diagnose(self, alarm):
        incident = Incident(alarm.id, alarm.name, alarm.log_group or "", alarm.time, "none", [], [], [])
        if alarm.log_group is None:
            incident.note = "No log group is known for this alarm. Add 'logs: <log group>' to its description."
            return incident

        split = alarm.time - INCIDENT_WINDOW
        try:
            lines, cut = self.logs.read(alarm.log_group, split, alarm.time, MAX_LINES_READ)
            baseline, _ = self.logs.read(alarm.log_group, split - BASELINE_WINDOW, split, MAX_LINES_READ)
        except LogsError as error:
            incident.note = str(error)
            return incident
        patterns = group(lines, baseline)
        sent = patterns[:MAX_LINES_SENT]
        incident.lines_read = len(lines) + len(baseline)
        incident.signature = signature_of(patterns)
        incident.patterns = [
            {"id": p.id, "level": p.level, "count": p.count, "example": p.example} for p in sent
        ]
        if cut:
            incident.note = f"There were too many logs, so only the first {len(lines)} lines were used."
        if not patterns:
            incident.note = "The log group had no lines in the 10 minutes before the alarm."
            return incident

        if fix := self.knowledge.find_fix(alarm.log_group, patterns):
            incident.source = "knowledge base"
            incident.causes = [Cause(fix.category, fix.summary, [fix.pattern], fix.fix)]
            incident.note = f"Same errors as incident {fix.incident}. {incident.note}".strip()
            return incident
        try:
            incident.causes = parse_answer(self.model(build_prompt(alarm, sent)), sent)
            incident.source = "model"
        except ModelError as error:
            incident.note = f"{error} {incident.note}".strip()
        return incident
