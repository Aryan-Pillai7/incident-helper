# Command line: list and simulate incidents, save a fix, or replay them all.

import argparse
import os
import sys
import time

from .gemini import DEFAULT_MODEL, Gemini
from .knowledge import KnowledgeBase
from .local import FileTable, offline_model
from .replay import load, replay, run_one, summary
from .report import text_of

LOCAL_TABLE = ".incident-helper/table.json"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="incident-helper", description="Turns an alarm into a likely root cause.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="show the 30 example incidents")

    simulate = commands.add_parser("simulate", help="fire the alarm of an example incident")
    simulate.add_argument("incident", help="number from the list, such as 04")
    scoring = commands.add_parser("replay", help="run every example incident and score the answers")
    scoring.add_argument("--pause", type=float, default=0, help="seconds between model calls, for rate limits")
    for command in (simulate, scoring):
        command.add_argument("--model", choices=["offline", "gemini"], default="offline")

    resolve = commands.add_parser("resolve", help="save what fixed an incident")
    resolve.add_argument("incident", help="incident ID from the report")
    resolve.add_argument("--fix", required=True, help="what you did")
    resolve.add_argument("--cause", type=int, default=1, help="which listed cause was right (default: 1)")
    resolve.add_argument("--summary", help="the real cause, if the listed ones were wrong")
    resolve.add_argument("--pattern", help="ID of the log pattern that shows the real cause")
    resolve.add_argument("--table", help="DynamoDB table to use instead of the local file")
    args = parser.parse_args(argv)
    try:
        return {"list": _list, "simulate": _simulate, "replay": _replay, "resolve": _resolve}[args.command](args)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


def _list(args):
    for incident in load():
        print(f"{incident['id']}  {incident['alarm']:<24} {incident['title']}")


def _simulate(args):
    incident = next((i for i in load() if i["id"] == args.incident.zfill(2)), None)
    if incident is None:
        raise ValueError("No such incident. See 'incident-helper list'.")
    fired = int(time.time())
    _, result, _ = run_one(incident, _model(args.model), FileTable(LOCAL_TABLE), fired, seed=fired)
    print(text_of(result))
    print(f"\n{result.lines_read} log lines read, {len(result.patterns)} kept. Answer from: {_source(result, args)}.")
    if result.source != "knowledge base":
        print(f'To save the fix: incident-helper resolve {result.id} --fix "what you did"')


def _source(result, args):
    if result.source == "model" and args.model == "offline":
        return "offline stand-in for Gemini"
    return "nobody" if result.source == "none" else result.source


def _replay(args):
    rows = replay(_model(args.model), load(), args.pause)
    for row in rows:
        mark = f"#{row['rank']}" if row["rank"] else "miss"
        print(f"{row['id']}  {mark:<5} {row['title']:<48} {row['note']}".rstrip())
    name = "Gemini" if args.model == "gemini" else "offline stand-in, NOT Gemini"
    print(f"\nModel: {name}\n{summary(rows)}")


def _resolve(args):
    if args.table:
        from .aws import DynamoTable

        table = DynamoTable(args.table)
    else:
        table = FileTable(LOCAL_TABLE)
    knowledge = KnowledgeBase(table)
    incident = knowledge.get_incident(args.incident)
    if incident is None:
        raise ValueError(f"No incident {args.incident} is saved.")
    if args.summary and not args.pattern:
        raise ValueError("With --summary, also give --pattern, so the fix is tied to the right log line.")
    category = "other" if args.summary else None
    saved = knowledge.save_fix(incident, args.fix, args.cause, args.summary, category, args.pattern)
    print(f"Saved. The next time pattern {saved.pattern} shows up like this, the answer is instant.")


def _model(name):
    if name == "offline":
        return offline_model
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise ValueError("Set GEMINI_API_KEY first.")
    return Gemini(key, os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL)


if __name__ == "__main__":
    sys.exit(main())
