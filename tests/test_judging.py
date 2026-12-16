"""A model's judgment of two memories, and what recall shows when they conflict
(docs/capabilities/RECALL.md, docs/primitives/MEMORY.md, docs/interfaces/JOBS.md)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tapestry import belief, draw, jobs, judge, render
from tapestry.claude import ClaudeApi, ClaudeCode
from tapestry.hosts import claude_code as cc
from tapestry.mind import Mind
from tapestry.state import State
from tests.test_mind import toy_encode

PINK = "Sam's favorite color is pink."
BLUE = "Sam's favorite color is blue."


class FakeJudge:
    """Says 'conflict' for the pairs it is told about, and records what it was shown."""
    prompt, model = "conflicts_test", "fake-judge-1"

    def __init__(self, conflicting=(), fail=None):
        self.conflicting, self.fail, self.seen = set(conflicting), fail, []

    def conflicts(self, statement, others):
        self.seen.append((statement, [t for _, t in others]))
        if self.fail:
            raise self.fail
        return {i: "conflict" if frozenset((statement, t)) in self.conflicting else "no conflict"
                for i, t in others}


def pair(*texts):
    return {frozenset(texts)}


@pytest.fixture
def mind(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    yield m
    m.close()


def test_a_conflict_a_model_found_is_kept_but_never_moves_belief_or_shows_as_one(mind):
    """belief.JUDGED_CONFLICT: the judgment stays in the record and counts for nothing."""
    now = time.time()
    pink = mind.remember(PINK, source="user", at=now - 7200)
    blue = mind.remember(BLUE, source="user", at=now - 3600)
    before = {i: mind.belief(i, now=now) for i in (pink, blue)}
    assert jobs.judge_pending(mind, FakeJudge(pair(PINK, BLUE))) == 2
    assert {e["kind"] for e in mind.evidence(pink)} >= {"contradict"}       # kept in the record
    hits = {h.id: h for h in mind.recall("favorite color", topics=[])}
    assert set(hits) == {pink, blue}
    for i, h in hits.items():
        assert h.conflicts == () and "CONFLICTS" not in render.line(h)
        assert not h.belief.contradicted and h.belief.p == pytest.approx(before[i].p, rel=1e-3)
    assert mind.superseded_by(pink) is None and mind.superseded_by(blue) is None


def test_a_conflict_with_a_memory_this_lookup_cannot_see_leaves_no_trace(mind):
    pink = mind.remember(PINK, source="user", at=1.0)
    mind.remember(BLUE, source="user", at=2.0, topics=["finance"])
    jobs.judge_pending(mind, FakeJudge(pair(PINK, BLUE)))
    [hit] = mind.recall("favorite color", topics=[])
    assert hit.id == pink and hit.conflicts == () and "CONFLICT" not in render.line(hit)
    assert len(mind.recall("favorite color", topics=["finance"])) == 2


def test_what_the_model_was_asked_and_who_answered_is_kept_with_the_evidence(mind):
    pink = mind.remember(PINK, source="user", at=1.0)
    mind.remember(BLUE, source="web", at=2.0)
    jobs.judge_pending(mind, FakeJudge(pair(PINK, BLUE)))
    row = mind.db.execute("SELECT kind, source, trigger, reasoner, note FROM evidence"
                          " WHERE memory_id=? AND kind='contradict'", (pink,)).fetchone()
    assert row[0] == "contradict" and row[1] == "web"          # from the other memory's source
    assert row[2] == "judge:conflicts_test" and row[3] == "fake-judge-1" and row[4].startswith("conflicts with #")
    assert mind.db.execute("SELECT category FROM judgments").fetchall() == [("conflict",)]


def test_memories_that_do_not_conflict_are_left_alone(mind):
    mind.remember(PINK, source="user", at=1.0)
    mind.remember("Sam's favorite color is pink and so is his hat.", source="user", at=2.0)
    jobs.judge_pending(mind, FakeJudge())
    assert all(not h.conflicts and not h.belief.contradicted for h in mind.recall("favorite color", topics=[]))


def test_running_the_job_again_over_the_same_material_changes_nothing(mind):
    mind.remember(PINK, source="user", at=1.0)
    mind.remember(BLUE, source="user", at=2.0)
    judge_ = FakeJudge(pair(PINK, BLUE))
    jobs.judge_pending(mind, judge_)
    before = mind.db.execute("SELECT count(*) FROM evidence").fetchone()[0], len(judge_.seen)
    assert jobs.judge_pending(mind, judge_) == 0
    assert (mind.db.execute("SELECT count(*) FROM evidence").fetchone()[0], len(judge_.seen)) == before


def test_each_pair_is_judged_once_whichever_memory_is_done_first(mind):
    mind.remember(PINK, source="user", at=1.0)
    mind.remember(BLUE, source="user", at=2.0)
    judge_ = FakeJudge()
    jobs.judge_pending(mind, judge_)
    assert len(judge_.seen) == 1                      # the second memory finds the pair already answered


def test_only_current_memories_are_compared_never_replaced_ones(mind):
    old = mind.remember(PINK, source="user", at=1.0)
    mind.remember("Sam's favorite color is teal.", source="user", at=2.0, supersedes=old)
    judge_ = FakeJudge()
    assert jobs.judge_pending(mind, judge_) == 1      # only the teal note
    assert judge_.seen == []                           # and it has no current neighbour


def test_with_no_model_chosen_the_job_draws_nothing_and_is_not_a_failure(tmp_path, monkeypatch, mind):
    monkeypatch.delenv(cc.JUDGE_OPTION, raising=False)
    state = State(mind.path)
    out = jobs.run(state, lambda: mind, lambda: _chosen(tmp_path))
    assert "no model chosen" in out and state.behind.take() == []


def test_forgetting_one_of_two_judged_memories_takes_the_judgment_with_it(mind):
    now = time.time()
    pink = mind.remember(PINK, source="user", at=now - 86400)
    blue = mind.remember(BLUE, source="user", at=now - 3600)
    jobs.judge_pending(mind, FakeJudge(pair(PINK, BLUE)))
    mind.forget(blue)
    assert "contradict" not in {e["kind"] for e in mind.evidence(pink)}
    assert mind.db.execute("SELECT count(*) FROM judgments").fetchone()[0] == 0


def test_a_conflict_ends_when_one_of_the_two_is_superseded(mind):
    pink = mind.remember(PINK, source="user", at=1.0)
    blue = mind.remember(BLUE, source="user", at=2.0)
    jobs.judge_pending(mind, FakeJudge(pair(PINK, BLUE)))
    mind.remember("Sam's favorite color is blue, he confirmed.", source="user", at=4.0, supersedes=pink)
    assert mind.conflicts(blue) == []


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


def test_belief_words_for_a_conflict_say_so():
    b = belief.read([{"id": 1, "kind": "observe", "source": "user", "episode": None, "strength": 1.0, "ts": 0},
                     {"id": 2, "kind": "contradict", "source": "user", "episode": None, "strength": 1.0, "ts": 1}], None, 2)
    assert "contradicted since" in belief.why(b, 2)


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


# -- who draws -----------------------------------------------------------------

def _chosen(home):
    """What draws facts for the minds on a machine whose owner's choice is kept at `home`."""
    return draw.drawer(draw.choice(home))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv(cc.JUDGE_OPTION, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(draw.shutil, "which", lambda name: "/bin/claude")
    monkeypatch.delenv(cc.SERVER_OPTION, raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("TAPESTRY_HOME", str(tmp_path))
    return tmp_path


def test_memories_leave_the_machine_only_by_the_owners_act(home):
    # Claude Code and an API key are both here, but with nothing chosen nothing is sent.
    assert _chosen(home) is None


def test_the_owners_choice_decides_whatever_else_is_on_the_machine(home):
    draw.choose(home, "none")
    assert _chosen(home) is None
    draw.choose(home, "claude")
    assert isinstance(_chosen(home).claude, ClaudeCode)
    draw.choose(home, "claude-api")
    assert isinstance(_chosen(home).claude, ClaudeApi)


def test_choosing_says_where_memories_will_go(home):
    assert "Claude" in draw.choose(home, "claude") and "Nothing is ever sent" in draw.choose(home, "none")
    assert "Each conversation" in draw.choose(home, "claude") and "billed" in draw.choose(home, "claude-api")
    with pytest.raises(ValueError):
        draw.choose(home, "gpt")


def test_a_model_the_owner_chose_but_this_machine_cannot_run_is_never_swapped_for_another(home, monkeypatch):
    draw.choose(home, "claude")
    monkeypatch.setattr(draw.shutil, "which", lambda name: None)   # an API key is there, but they chose Claude Code
    with pytest.raises(draw.Unavailable, match="claude command"):
        _chosen(home)


def test_a_config_that_cannot_be_read_is_not_taken_as_no_choice(home):
    (home / "config.json").write_text("{not json")
    with pytest.raises(draw.Unavailable, match="can't be read"):
        _chosen(home)


def test_a_chosen_model_that_cannot_run_is_reported_to_the_next_session(home, monkeypatch, mind):
    draw.choose(home, "claude")
    monkeypatch.setattr(draw.shutil, "which", lambda name: None)
    state = State(mind.path)
    out = jobs.run(state, lambda: mind, lambda: _chosen(home))
    assert out.startswith("failed") and "BACKGROUND WORK IS BEHIND" in jobs.behind_notice(state.behind.take())


def test_the_judge_command_records_the_choice_and_shows_where_memories_go(home, monkeypatch, capsys):
    from tapestry import cli
    monkeypatch.setenv("TAPESTRY_HOME", str(home))
    assert cli.main(["draw-with", "claude"]) == 0
    assert "Claude" in capsys.readouterr().out and draw.choice(home) == "claude"


def test_a_model_that_cannot_run_here_is_never_chosen(home, monkeypatch):
    """docs/interfaces/COMMANDS.md: choosing it says why, and changes nothing."""
    from tapestry import cli
    monkeypatch.setenv("TAPESTRY_HOME", str(home))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    draw.choose(home, "none")
    assert cli.main(["draw-with", "claude-api"]) == 1
    monkeypatch.setattr(draw.shutil, "which", lambda name: None)
    assert cli.main(["draw-with", "claude"]) == 1
    assert draw.choice(home) == "none"


def test_a_mind_on_a_server_is_drawn_with_the_servers_model_never_one_chosen_on_the_machine(home, monkeypatch, capsys):
    """docs/interfaces/JOBS.md: jobs run where the mind lives, with the model chosen there."""
    from tapestry import cli
    monkeypatch.setenv("TAPESTRY_HOME", str(home))
    monkeypatch.setenv(cc.SERVER_OPTION, "https://tapestry.example")
    assert cli.main(["draw-with", "claude"]) == 1
    assert "https://tapestry.example" in capsys.readouterr().err and draw.choice(home) is None


# -- the plugin's own settings ---------------------------------------------------

def test_the_plugins_setting_is_the_choice_and_beats_the_command(home, monkeypatch):
    draw.choose(home, "none")
    monkeypatch.setenv(cc.JUDGE_OPTION, "claude")
    assert isinstance(cc.drawer().claude, ClaudeCode)
    monkeypatch.setenv(cc.JUDGE_OPTION, "")          # an empty setting is no setting
    assert cc.drawer() is None


def test_a_plugin_setting_that_names_no_judge_is_a_failure_not_no_choice(home, monkeypatch):
    monkeypatch.setenv(cc.JUDGE_OPTION, "gpt")
    with pytest.raises(draw.Unavailable, match="unknown one"):
        cc.drawer()


def test_the_plugin_declares_the_settings_the_judge_reads():
    cfg = json.loads((Path(__file__).parent.parent / ".claude-plugin" / "plugin.json").read_text())["userConfig"]
    assert set(cfg["judge"]["options"]) == {*draw.CHOICES, cc.NO_CHOICE} and cfg["judge"]["default"] == cc.NO_CHOICE
    assert cc.JUDGE_OPTION == "CLAUDE_PLUGIN_OPTION_JUDGE"


def test_the_plugins_default_setting_is_no_choice_so_the_command_still_counts(home, monkeypatch):
    monkeypatch.setenv(cc.JUDGE_OPTION, cc.NO_CHOICE)
    assert cc.drawer() is None
    draw.choose(home, "claude")
    assert isinstance(cc.drawer().claude, ClaudeCode)


def test_claude_code_accepts_the_plugin_manifest():
    import shutil, subprocess
    if shutil.which("claude") is None:
        pytest.skip("needs the claude command to validate the manifest")
    root = Path(__file__).parent.parent
    out = subprocess.run(["claude", "plugin", "validate", str(root)], capture_output=True, text=True, timeout=60)
    assert "Found 1 error" not in out.stdout and "errors" not in out.stdout.split("Plugin directory checks")[0], out.stdout


class FakeAnthropic:
    """Stands in for the anthropic client: keeps each request and answers with one scripted reply."""
    def __init__(self, text, stop_reason="end_turn"):
        import types
        self.requests, self.text, self.stop = [], text, stop_reason
        self.messages = types.SimpleNamespace(create=self._create)

    def _create(self, **kw):
        import types
        self.requests.append(kw)
        return types.SimpleNamespace(
            stop_reason=self.stop, model="claude-haiku-5-5",
            usage=types.SimpleNamespace(input_tokens=10_000, output_tokens=2_000),
            content=[types.SimpleNamespace(type="text", text=self.text)])


def _closed(schema):
    if schema.get("type") == "object":
        return schema.get("additionalProperties") is False and all(map(_closed, schema["properties"].values()))
    if schema.get("type") == "array":
        return "maxItems" not in schema and _closed(schema["items"])
    return True


def test_the_api_drawer_asks_for_closed_json_and_keeps_to_its_budget():
    facts = [{"content": f"Fact {i}.", "said_by": "user", "turns": [1], "topics": []} for i in range(5)]
    client = FakeAnthropic(json.dumps({"facts": facts}))
    d = draw.Drawer(ClaudeApi(client=client))
    turns = [(1, "user", "a"), (2, "agent", "b"), (3, "user", "c"), (4, "agent", "d")]
    out = d.draw(place="atlas", date="2026-11-23", topics=[], known=[], turns=turns)
    req = client.requests[0]
    assert req["model"] == "claude-haiku-5-5" and _closed(req["output_config"]["format"]["schema"])
    assert len(out["facts"]) == d.budget(turns) == 2
    assert d.last["cost_usd"] == pytest.approx(0.002) and d.model == "claude-api:claude-haiku-5-5"


def test_a_refusal_from_the_api_drawer_is_a_failure_not_an_empty_answer():
    d = draw.Drawer(ClaudeApi(client=FakeAnthropic("", stop_reason="refusal")))
    with pytest.raises(RuntimeError, match="refusal"):
        d.draw(place=None, date="", topics=[], known=[], turns=[(1, "user", "a")])


def test_claude_is_asked_the_same_thing_whichever_way_it_is_reached():
    # docs/capabilities/CONSOLIDATE.md: what is drawn doesn't depend on how the model is reached.
    asked, client = [], FakeAnthropic('{"facts": []}')
    def run(argv, message):
        asked.append((argv[argv.index("--system-prompt") + 1], message))
        return json.dumps({"structured_output": {"facts": []}})
    for d in (draw.Drawer(ClaudeCode(run=run)), draw.Drawer(ClaudeApi(client=client))):
        d.draw(place="atlas", date="2026-11-23", topics=[], known=[(3, PINK)], turns=[(1, "user", BLUE)])
        d.read(about="bees", title="Hives", date="2026-11-23", known=[], passages=[(1, "Hives have frames.")],
               before=[(4, "Hives have bars.")])
    assert asked == [(r["system"], r["messages"][0]["content"]) for r in client.requests]


def test_the_api_drawer_is_chosen_only_with_a_key_to_use(home, monkeypatch):
    draw.choose(home, "claude-api")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(draw.Unavailable, match="ANTHROPIC_API_KEY"):
        _chosen(home)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert isinstance(_chosen(home).claude, ClaudeApi)
