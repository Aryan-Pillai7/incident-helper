# incident-helper

**Turns a CloudWatch alarm into a likely root cause, using grouped logs, Gemini and past fixes.**

When an alarm fires, the helper reads the last 30 minutes of logs, groups similar lines, and asks Gemini for the likely causes. Once you save what fixed an incident, the next one like it is answered at once, without the model.

> [!NOTE]
> This has not been deployed to AWS yet. It runs on your computer with example logs, a JSON file in place of DynamoDB and an offline stand-in for Gemini. The Lambda code is tested against a simulated AWS.

## Quick start

Needs Python 3.11 or later. No AWS account, API key or other packages.

```bash
git clone https://github.com/Aryan-Pillai7/incident-helper
cd incident-helper
pip install -e .
incident-helper simulate 02
```

```text
Incident b1af49fc69e4: orders 5xx errors
Logs: /ecs/orders

Likely causes, best first. Check before acting:
1. Looks like db contention: Deadlock found when trying to get lock; try restarting transaction [db_contention]
   Evidence: ERROR x25 Deadlock found when trying to get lock; ...

2434 log lines read, 50 kept. Answer from: offline stand-in for Gemini.
```

Save the fix, then run the same incident again:

```bash
incident-helper resolve b1af49fc69e4 --fix "Lock rows in ID order"
incident-helper simulate 02
```

```text
Seen before.
What fixed it: Lock rows in ID order
```

| Command | Does |
|---|---|
| `incident-helper list` | Shows the 30 example incidents |
| `incident-helper simulate 02` | Fires one alarm and prints the report |
| `incident-helper resolve ID --fix "..."` | Saves what fixed an incident |
| `incident-helper replay` | Runs all 30 and scores the answers |

To use the real Gemini, set `GEMINI_API_KEY` and add `--model gemini` to `simulate` or `replay`. With a rate-limited key, use `replay --pause 10`.

## How it works

```mermaid
flowchart LR
    A[CloudWatch alarm] --> B[SNS] --> C[Lambda]
    C --> D[Group logs<br>by pattern]
    D --> E{Known fix in<br>DynamoDB?}
    E -- yes --> H[Report]
    E -- no --> F[50 best<br>lines] --> G[Gemini] --> H
```

1. **Group.** IDs, numbers and addresses are masked, so `order 12 failed` and `order 99 failed` are one pattern.
2. **Rank.** Severe patterns that are new or more frequent than in the 20 minutes before score highest. Errors that are always there score low.
3. **Look up.** A saved fix is reused only if the log pattern that showed the cause is rising again and at least half of the other errors match. A shared symptom such as a 500 is not enough.
4. **Ask.** Gemini gets one line for each of the 50 best patterns, with passwords, tokens and emails masked. Every cause must cite the lines behind it, or it is dropped.
5. **Report.** If Gemini or the logs are unavailable, the report says so and lists what is known.

## Results

`incident-helper replay` on 30 made-up incidents with 15 kinds of cause:

| | |
|---|--:|
| Root cause line among the 50 sent | 30/30 |
| Repeats answered with the saved fix | 30/30 |
| New incidents wrongly given an old fix | 0/30 |
| Correct cause in the top 3, **offline stand-in** | 23/30 |
| Correct cause in the top 3, **Gemini** | not measured yet |

Each incident has 82 to 111 different log patterns, so the limit of 50 always applies. The stand-in only matches keywords, so its score says nothing about Gemini. The incidents are also simpler than real ones. Taking just the latest 50 lines would keep the root cause in 28 of 30, so on these examples the ranking helps only a little.

## AWS

[`template.yaml`](template.yaml) is an AWS SAM template with the topics, Lambda, table, dashboard and a role limited to what the helper uses. It takes a `Stage` of `staging` or `production`. CI checks that it is valid, but it has never been deployed.

Before a first deployment, store the Gemini key in SSM as `/incident-helper/<stage>/gemini-key`. Alarms on anything other than a Lambda function need `logs: <log group>` in their description.

## Testing

```bash
pip install -e ".[dev]"
pytest
```

Six tests, each running the whole system from alarm to report:

- The Lambda handler on a simulated AWS, from first diagnosis to instant repeat, and with logs, Gemini or its key unavailable
- Gemini over HTTP against a fake server, checking the 50 line limit and that no secret is sent
- Failed and duplicate alarm deliveries
- All 30 replays, and a full command line session

Without `boto3` and `moto`, the two AWS tests are skipped.

## Limitations

- Two different faults that log the same errors look the same to the knowledge base.
- Only one log group is read for each alarm.
- Masking covers common kinds of secrets, not every possible one.
