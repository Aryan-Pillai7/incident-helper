# Groups log lines by error pattern and picks the most relevant ones.

import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass

SEVERITY = {"FATAL": 6, "ERROR": 5, "WARN": 3, "INFO": 1, "DEBUG": 0.5}
ALIASES = {"CRITICAL": "FATAL", "SEVERE": "ERROR", "WARNING": "WARN", "TRACE": "DEBUG"}
MAX_EXAMPLE = 400
# Usual errors drift up and down by chance. 0.5 means at least three times as frequent as before.
RISING = 0.5

_LEVEL = re.compile(r"\b(FATAL|CRITICAL|ERROR|SEVERE|WARNING|WARN|INFO|DEBUG|TRACE)\b")
_TROUBLE = re.compile(r"exception|error|fail|timed? ?out|denied|refused|panic|traceback|killed", re.I)
_TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?")
_PREFIX = re.compile(r"^[\s\[\]|:-]+")
_LAMBDA_NOISE = re.compile(r"^(START|END|INIT_START) ")

# Order matters: specific shapes first, bare numbers last.
_MASKS = [
    (re.compile(r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b", re.I), "<id>"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<email>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<ip>"),
    (re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{8,}\b", re.I), "<id>"),
    (re.compile(r"\b\w*\d+[A-Za-z]+\d\w*\b"), "<id>"),
]
# Keeps HTTP statuses, because a 404 and a 503 are different problems.
_NUMBER = re.compile(r"((?:status|HTTP|code)[\"' =:]{0,3}[1-5]\d\d\b)|\d+(?:\.\d+)?", re.I)

_SECRETS = [
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "<aws-key>"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]*"), "<token>"),
    (re.compile(r"\b(Bearer|Basic)\s+[\w.~+/=-]+", re.I), r"\1 <secret>"),
    (re.compile(r"(://[^:/\s]+:)[^@\s]+@"), r"\1<secret>@"),
    (
        re.compile(r"((?:password|passwd|secret|token|api[_-]?key|access[_-]?key)[\"']?\s*[=:]\s*[\"']?)[^\s\"',;&]+", re.I),
        r"\1<secret>",
    ),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<email>"),
    (re.compile(r"\b(?:\d[ -]?){13,16}\b"), "<number>"),
]


@dataclass(frozen=True)
class LogLine:
    time: float
    text: str


@dataclass
class Pattern:
    id: str
    level: str
    template: str
    example: str
    count: int
    first_seen: float
    novelty: float
    score: float

    @property
    def is_rising(self):
        return self.novelty >= RISING

    @property
    def is_rising_error(self):
        return self.is_rising and SEVERITY[self.level] >= SEVERITY["ERROR"]


def redact(text):
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


def parse_line(text):
    """Level and message of a plain or JSON log line."""
    text = text.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            message = data.get("message") or data.get("msg") or data.get("event")
            if message:
                extra = data.get("error") or data.get("exception") or ""
                body = f"{message} {extra}".strip()
                level = str(data.get("level") or data.get("severity") or "").upper()
                level = ALIASES.get(level, level)
                return (level if level in SEVERITY else _guess_level(body)), _one_line(body)
    body = _TIMESTAMP.sub("", text)
    found = _LEVEL.search(body[:80])
    if found:
        level = ALIASES.get(found[1], found[1])
        body = body[: found.start()] + body[found.end() :]
    else:
        level = _guess_level(body)
    return level, _PREFIX.sub("", _one_line(body))


def _guess_level(text):
    return "ERROR" if _TROUBLE.search(text) else "INFO"


def _one_line(text):
    """A stack trace says the most in its first and last lines."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return " ".join(lines)
    causes = [line for line in lines[1:] if line.startswith("Caused by")]
    return f"{lines[0]} | {causes[-1] if causes else lines[-1]}"


def template_of(message):
    for pattern, replacement in _MASKS:
        message = pattern.sub(replacement, message)
    message = _NUMBER.sub(lambda m: m[1] or "<n>", message)
    return re.sub(r"\s+", " ", message).strip()


def pattern_id(template):
    return hashlib.sha256(template.encode()).hexdigest()[:10]


def group(lines, baseline=()):
    """Patterns in `lines`, best first. `baseline` is what the service logged before the trouble."""
    before = Counter(template_of(message) for _, message in _parsed(baseline))
    groups = {}
    lines = _useful(lines)
    for line, (level, message) in zip(lines, _parsed(lines)):
        template = template_of(message)
        found = groups.get(template)
        if found is None:
            example = redact(message)[:MAX_EXAMPLE]
            groups[template] = Pattern(pattern_id(template), level, template, example, 1, line.time, 0, 0)
            continue
        found.count += 1
        found.first_seen = min(found.first_seen, line.time)
        if SEVERITY[level] > SEVERITY[found.level]:
            found.level = level
    total, total_before = max(len(lines), 1), max(before.total(), 1)
    for p in groups.values():
        now, then = p.count / total, before[p.template] / total_before
        p.novelty = (now - then) / (now + then)
        p.score = SEVERITY[p.level] * (1 + 0.5 * math.log10(p.count)) * max(p.novelty, 0.05)
    return sorted(groups.values(), key=lambda p: (-p.score, p.first_seen, p.id))


def _useful(lines):
    return [line for line in lines if line.text.strip() and not _LAMBDA_NOISE.match(line.text)]


def _parsed(lines):
    return [parse_line(line.text) for line in _useful(lines)]
