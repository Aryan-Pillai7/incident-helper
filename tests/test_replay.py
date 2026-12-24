# Replays all 30 incidents, and uses the command line like a person would.

import pytest

from incident_helper.cli import main
from incident_helper.local import offline_model
from incident_helper.replay import load, replay


@pytest.mark.parametrize("seed", range(3))
def test_replays(seed):
    incidents = load()
    rows = replay(offline_model, incidents, seed=seed)
    assert len(rows) == 30 and len({i["cause"] for i in incidents}) == 15
    assert all(row["root_sent"] and row["repeat_solved"] and not row["wrong_reuse"] for row in rows)


def test_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert not main(["list"]) and "Inventory service is down" in capsys.readouterr().out

    assert not main(["simulate", "2"])
    first = capsys.readouterr().out
    incident = first.split("Incident ")[1].split(":")[0]
    assert "Deadlock" in first and "offline stand-in" in first

    assert not main(["resolve", incident, "--fix", "Lock rows in ID order"])
    monkeypatch.setattr("time.time", lambda: 1_800_000_000)
    capsys.readouterr()
    assert not main(["simulate", "2"]) and "What fixed it: Lock rows in ID order" in capsys.readouterr().out

    for wrong in (["simulate", "99"], ["resolve", "nope", "--fix", "x"], ["simulate", "1", "--model", "gemini"]):
        assert main(wrong) == 1
    assert main(["resolve", incident, "--fix", "x", "--summary", "y"]) == 1
