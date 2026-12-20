"""Which model draws facts, who chose it, and what it is asked
(docs/capabilities/CONSOLIDATE.md, docs/interfaces/JOBS.md)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tapestry import draw, jobs
from tapestry.claude import ClaudeApi, ClaudeCode
from tapestry.hosts import claude_code as cc
from tapestry.mind import Mind
from tapestry.state import State
from tests.test_mind import toy_encode

PINK = "Sam's favorite color is pink."
BLUE = "Sam's favorite color is blue."


@pytest.fixture
def mind(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    yield m
    m.close()


def test_with_no_model_chosen_the_job_draws_nothing_and_is_not_a_failure(tmp_path, monkeypatch, mind):
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_JUDGE", raising=False)
    state = State(mind.path)
    out = jobs.run(state, lambda: mind, lambda: _chosen(tmp_path))
    assert "no model chosen" in out and state.behind.take() == []


# -- who draws -----------------------------------------------------------------

def _chosen(home):
    """What draws facts for the minds on a machine whose owner's choice is kept at `home`."""
    return draw.drawer(draw.choice(home))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_JUDGE", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(draw.shutil, "which", lambda name: "/bin/claude")
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_SERVER", raising=False)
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
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_SERVER", "https://tapestry.example")
    assert cli.main(["draw-with", "claude"]) == 1
    assert "https://tapestry.example" in capsys.readouterr().err and draw.choice(home) is None


# -- the plugin's own settings ---------------------------------------------------

def test_the_plugins_setting_is_the_choice_and_beats_the_command(home, monkeypatch):
    draw.choose(home, "none")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_JUDGE", "claude")
    assert isinstance(cc.drawer().claude, ClaudeCode)
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_JUDGE", "")          # an empty setting is no setting
    assert cc.drawer() is None


def test_a_plugin_setting_that_names_no_judge_is_a_failure_not_no_choice(home, monkeypatch):
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_JUDGE", "gpt")
    with pytest.raises(draw.Unavailable, match="unknown one"):
        cc.drawer()


def test_the_plugin_declares_the_settings_the_judge_reads():
    cfg = json.loads((Path(__file__).parent.parent / ".claude-plugin" / "plugin.json").read_text())["userConfig"]
    assert set(cfg["judge"]["options"]) == {*draw.CHOICES, cc.NO_CHOICE} and cfg["judge"]["default"] == cc.NO_CHOICE


def test_the_plugins_default_setting_is_no_choice_so_the_command_still_counts(home, monkeypatch):
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_JUDGE", cc.NO_CHOICE)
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


def test_a_memory_names_the_model_that_drew_it_not_one_claude_code_called_beside_it():
    from tapestry.claude import ClaudeCode
    claude = ClaudeCode("sonnet", run=lambda argv, message: json.dumps({"is_error": False, "structured_output": {"facts": []}, "modelUsage": {
        "claude-haiku-5-5": {"costUSD": 0.0001}, "claude-sonnet-5-5": {"costUSD": 0.005}}}))
    claude.ask("s", "m", {})
    assert claude.model == "claude:claude-sonnet-5-5"
