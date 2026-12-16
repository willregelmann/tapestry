"""The judges the benchmarks ask about a pair of memories (bench.judge)."""

from __future__ import annotations

import json

import pytest

from bench import judge
from tapestry.claude import ClaudeCode

PINK = "Sam's favorite color is pink."
BLUE = "Sam's favorite color is blue."


# -- Jev ---------------------------------------------------------------------

def jev_response(ps, provider="typesafe-ai", attempts=1):
    return {"model": judge.MODEL,
            "provider_metadata": {"gateway": {"routing": {"finalProvider": provider,
                                                          "modelAttempts": [{}] * attempts}}},
            "answers": {f"c:{i}": {"type": "noul", "noul": p} for i, p in enumerate(ps)}}


def make_jev(tmp_path, ps, **kw):
    key = tmp_path / "key"
    key.write_text("secret\n")
    sent = []
    return judge.JevJudge(key, send=lambda body: sent.append(body) or jev_response(ps, **kw)), sent


def test_jev_is_asked_only_the_pair_and_only_of_typesafe(tmp_path):
    j, sent = make_jev(tmp_path, [0.95, 0.6, 0.1])
    got = j.conflicts(BLUE, [(1, PINK), (2, "Sam likes pink hats."), (3, "Atlas deploys to Fly.")])
    assert got == {1: "conflict", 2: "maybe", 3: "no conflict"}
    body = sent[0]
    assert body["model"] == "typesafe-ai/jev-1.13.0" and body["providerOptions"]["gateway"]["only"] == ["typesafe-ai"]
    assert json.dumps(body).count("Sam's favorite color is blue.") == 1 and "secret" not in json.dumps(body)


@pytest.mark.parametrize("kw", [{"provider": "openai"}, {"attempts": 2}])
def test_an_answer_from_anyone_but_a_single_typesafe_attempt_is_refused(tmp_path, kw):
    j, _ = make_jev(tmp_path, [0.99], **kw)
    with pytest.raises(RuntimeError):
        j.conflicts(BLUE, [(1, PINK)])


def test_an_answer_that_is_not_a_probability_is_not_read_as_no_conflict(tmp_path):
    j, _ = make_jev(tmp_path, [1.7])
    with pytest.raises(RuntimeError, match="no usable answer"):
        j.conflicts(BLUE, [(1, PINK)])


# -- Claude as the judge -------------------------------------------------------

def claude_out(verdicts, **extra):
    return json.dumps({"is_error": False, "total_cost_usd": 0.0005, "duration_api_ms": 2500,
                       "modelUsage": {"claude-haiku-5-5": {}},
                       "structured_output": {"answers": [{"id": i, "verdict": v} for i, v in verdicts]}, **extra})


def test_claude_judges_with_every_customization_off_so_it_cannot_trigger_tapestrys_own_hooks():
    seen = {}
    def run(argv, message):
        seen["argv"], seen["message"] = argv, message
        return claude_out([(1, "conflict"), (2, "no conflict")])
    j = judge.ClaudeJudge(ClaudeCode("haiku", run=run))
    assert j.conflicts(BLUE, [(7, PINK), (9, "Atlas deploys to Fly.")]) == {7: "conflict", 9: "no conflict"}
    assert "--safe-mode" in seen["argv"] and seen["argv"][seen["argv"].index("--tools") + 1] == ""
    assert BLUE in seen["message"] and PINK in seen["message"] and "Atlas deploys to Fly." in seen["message"]
    assert j.model == "claude:claude-haiku-5-5" and j.last["cost_usd"] == 0.0005


def test_a_verdict_claude_did_not_give_is_not_read_as_no_conflict():
    j = judge.ClaudeJudge(ClaudeCode(run=lambda argv, m: claude_out([(1, "conflict")])))
    with pytest.raises(RuntimeError, match="no usable verdict"):
        j.conflicts(BLUE, [(7, PINK), (9, "Sam likes tea.")])


def test_an_error_from_claude_is_a_failure_not_an_answer():
    j = judge.ClaudeJudge(ClaudeCode(run=lambda argv, m: json.dumps({"is_error": True, "result": "overloaded"})))
    with pytest.raises(RuntimeError, match="overloaded"):
        j.conflicts(BLUE, [(7, PINK)])
