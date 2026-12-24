# Plan

## Flow

```text
CloudWatch alarm -> SNS -> Lambda -> read recent logs
                                  -> group lines by error pattern
                                  -> known fix in DynamoDB?  yes -> answer, no model call
                                                             no  -> 50 best lines -> Gemini
                                  -> save the incident, notify
```

## Decisions

- **One code path.** The core only sees four small interfaces: logs, table, model, notifier. AWS and local versions plug into the same core, so the local run tests the real logic.
- **Local by default.** No AWS account or API key is needed. The local version uses replayed logs, a JSON file as the table and an offline stand-in for Gemini.
- **A pattern is a log line with its variable parts masked.** Its ID is a hash of that text, so it stays the same between incidents and can be looked up later.
- **A fix is reused only on strong evidence.** The pattern that identified the cause must be present, and the other error patterns must overlap. A wrong instant answer is worse than a slow one.
- **The model must cite patterns.** Causes that cite nothing we sent are dropped.
- **Failure is reported, not hidden.** If the model fails, the on-call engineer still gets the top error patterns.
- **Secrets are masked** before any log line leaves for the model.
- **Standard library only.** `boto3` is needed just for AWS, and Lambda already has it.

## Order of work

1. Plan and README
2. Log grouping, line selection, diagnosis, knowledge base
3. AWS adapters, SAM template, 30 replayed incidents, command line, CI

## Later

- Measure accuracy with the real Gemini
- Deploy to staging and production with GitHub Actions
