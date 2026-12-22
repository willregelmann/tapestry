"""The Claude Code adapter and MCP server, with a toy encoder and a temp home."""

from __future__ import annotations

import html
import json
from pathlib import Path

import pytest

from tapestry import cli, episode, jobs, mcp_server, recall, render
from tapestry.hosts import claude_code as cc
from tapestry.mind import Mind
from tests.test_mind import toy_encode


@pytest.fixture(autouse=True)
def temp_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TAPESTRY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TAPESTRY_OWNER", "tester")
    # Never the real Claude Code settings, and whatever a hook sets is undone after each test.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_JUDGE", "")

    def open_mind(cwd=None):
        cc.mind_path().parent.mkdir(parents=True, exist_ok=True)
        m = Mind(cc.mind_path(), encode=toy_encode, model_tag="toy")
        proj = cc.project_topic(cwd)
        if proj:
            m.topic(proj)
        return m
    monkeypatch.setattr(cc, "open_mind", open_mind)
    # What a hook leaves to a process of its own happens at once, in this one.
    monkeypatch.setattr(cc, "_detached", lambda *argv: cli.main(list(argv)))
    started = []
    monkeypatch.setattr(jobs, "start", lambda log, *, when_quiet, env: started.append(when_quiet))
    return started


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "atlas"
    (r / ".git").mkdir(parents=True)
    (r / "src").mkdir()
    return r


def hook(event, **kw):
    out = cc.run_hook(json.dumps({"hook_event_name": event, **kw}))
    return json.loads(out) if out else None


SIGNED_IN = {"url": "http://127.0.0.1:9", "client_id": "c", "token_endpoint": "http://127.0.0.1:9/token",
             "resource": None, "access_token": "a", "refresh_token": "r", "expires_at": 4102444800}


def runs_with(monkeypatch, user_home, own):
    """A Claude Code of the user whose home this is, with a configuration directory of its own there, or the usual one."""
    monkeypatch.setenv("HOME", str(user_home))
    if own:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(user_home / own))
    else:
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


def test_each_configuration_directory_is_an_agent_with_a_mind_and_a_key_of_its_own(repo, tmp_path, monkeypatch):
    """docs/interfaces/HOOKS.md."""
    monkeypatch.delenv("TAPESTRY_HOME")
    runs_with(monkeypatch, tmp_path, None)
    assert cc.mind_path() == tmp_path / ".tapestry" / "minds" / "tester.db"
    for own in (None, "agents/ash", "agents/wren"):
        runs_with(monkeypatch, tmp_path, own)
        shown = hook("UserPromptSubmit", cwd=str(repo), session_id="s1", prompt="Sam keeps bees in Vermont?")
        assert "Sam keeps bees" not in json.dumps(shown)
        mind = cc.open_mind()
        mind.remember("Sam keeps bees in Vermont.", source="user")
        mind.close()
    runs_with(monkeypatch, tmp_path, None)
    shown = hook("UserPromptSubmit", cwd=str(repo), session_id="s2", prompt="Sam keeps bees in Vermont?")
    assert "Sam keeps bees" in json.dumps(shown)
    (cc.home() / "remote.json").write_text(json.dumps(SIGNED_IN))
    assert cc.server()["url"] == SIGNED_IN["url"]
    runs_with(monkeypatch, tmp_path, "agents/ash")
    assert cc.server() is None


def test_project_topic_is_the_git_root(repo):
    assert cc.project_topic(str(repo / "src")) == "atlas"


def test_every_worktree_of_a_repository_is_one_place(tmp_path):
    # docs/interfaces/HOOKS.md: the place is named after the repository.
    import subprocess
    git = lambda at, *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a], cwd=at,
                                        check=True, capture_output=True)
    main = tmp_path / "Atlas"
    main.mkdir()
    git(main, "init", "-q")
    git(main, "commit", "-q", "--allow-empty", "-m", "start")
    git(main, "worktree", "add", "-q", str(tmp_path / "medusa"))
    git(tmp_path, "clone", "-q", "--bare", str(main), "birch.git")
    git(tmp_path / "birch.git", "worktree", "add", "-q", str(tmp_path / "rockfish"), "-b", "other")
    git(main, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(tmp_path / "birch.git"), "lib")
    (tmp_path / "medusa" / "src").mkdir()
    place = lambda p: cc.project_topic(str(tmp_path / p))
    assert place("Atlas") == place("medusa") == place("medusa/src") == "atlas"
    assert cc.place_description(str(tmp_path / "medusa")) == f"The atlas project ({main})"
    assert place("rockfish") == "birch" and place("Atlas/lib") == "lib"
    # What it carries is still what is checked out there.
    (tmp_path / "medusa" / ".tapestry" / "knodules").mkdir(parents=True)
    (tmp_path / "medusa" / ".tapestry" / "knodules" / "x.json").write_text("{}")
    assert len(cc.carried(str(tmp_path / "medusa"))) == 1 and cc.carried(str(main)) == []


def test_prompt_recalls_from_default_and_project_topics_only(repo, tmp_path):
    m = cc.open_mind(str(repo))
    m.remember("This project runs its tests with pytest.", source="user", topics=["atlas"])
    m.remember("This project runs its tests with vitest.", source="user", topics=["birch"])
    m.close()
    out = hook("UserPromptSubmit", prompt="Which tool does this project run its tests with?", cwd=str(repo))
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "pytest" in ctx and "vitest" not in ctx


def test_claude_code_recall_fits_the_same_budget_as_every_host(repo):
    # docs/interfaces/HOOKS.md: a behaviour that differs by host is a bug. Hermes budgets its recall.
    m = cc.open_mind(str(repo))
    for i in range(5):
        m.remember(f"Atlas deploy notes, part {i}: " + "atlas deploy notes " * 180,
                   source="user", topics=["atlas"])
    m.close()
    ctx = hook("UserPromptSubmit", prompt="Atlas deploy notes", cwd=str(repo)
               )["hookSpecificOutput"]["additionalContext"]
    assert len(ctx) < render.PROMPT_BUDGET + 200
    assert "didn't fit; tapestry_recall shows them" in ctx


def test_a_transcript_that_could_not_be_recorded_is_reported_once_to_the_agent(repo, tmp_path):
    # docs/primitives/MEMORY.md: a moment that can't be recorded is reported, never silently lost.
    with pytest.raises(OSError):
        cli.main(["ingest", str(tmp_path / "missing.jsonl"), "--cwd", str(repo), "--session", "s1"])
    ctx = lambda: (hook("UserPromptSubmit", prompt="What did we decide?", cwd=str(repo)) or
                   {"hookSpecificOutput": {"additionalContext": ""}})["hookSpecificOutput"]["additionalContext"]
    assert "MEMORY GAP" in ctx()
    assert "MEMORY GAP" not in ctx()


def test_the_words_of_a_forgotten_fact_are_not_added_again_when_their_transcript_is_read_again(repo, tmp_path):
    # docs/primitives/EPISODE.md: forgetting takes the words a fact came from, and Stop, PreCompact
    # and SessionEnd each read the same transcript.
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-10-01T10:00:00Z",
                             "message": {"content": "My locker code is 4417."}}) + "\n")
    cc.ingest(str(t), str(repo), "s1")
    m = cc.open_mind(str(repo))
    mid = m.remember("Sam's locker code is 4417.", source="user", drawn_from=["cc:u1"])
    m.forget(mid)
    m.close()
    cc.ingest(str(t), str(repo), "s1")
    m = cc.open_mind(str(repo))
    assert m.episode("s1").turns() == []
    m.close()


def test_background_work_starts_when_a_session_ends_whatever_else_is_open(repo, temp_home):
    # docs/interfaces/JOBS.md: jobs start when a session ends; another session still in a
    # conversation doesn't hold them back.
    hook("SessionStart", cwd=str(repo), session_id="other")
    hook("UserPromptSubmit", prompt="Still working here.", cwd=str(repo), session_id="other")
    hook("SessionStart", cwd=str(repo), session_id="s1")
    hook("UserPromptSubmit", prompt="What did we decide?", cwd=str(repo), session_id="s1")
    assert temp_home == []
    hook("SessionEnd", cwd=str(repo), session_id="s1")
    assert len(temp_home) == 1


def test_what_is_said_has_a_job_wait_for_the_conversation_to_go_quiet_where_a_model_was_chosen(
        repo, tmp_path, temp_home, monkeypatch):
    # docs/interfaces/JOBS.md: a conversation that never ends is drawn from too, and with no model nothing is sent.
    t = lambda text: hook("Stop", cwd=str(repo), session_id="s1", transcript_path=_transcript(tmp_path, text))
    t("We use ruff for lint.")
    assert temp_home == []
    monkeypatch.setattr(cc, "drawer", lambda env: Drawer())
    t("We use pytest for tests.")
    t("We use pytest for tests.")                 # nothing new was said
    assert temp_home == [True]


def test_a_session_that_ends_has_its_last_words_added_before_its_episode_ends(repo, tmp_path, temp_home):
    # docs/interfaces/HOOKS.md: the end of a session adds what is left, then closes the episode.
    hook("SessionEnd", cwd=str(repo), session_id="s1", transcript_path=_transcript(tmp_path, "We use ruff for lint."))
    m = cc.open_mind()
    assert [e.id for e in episode.waiting(m)] == ["s1"] and len(m.episode("s1").turns()) == 1
    m.close()
    assert len(temp_home) == 1


def test_turns_a_mind_couldnt_take_are_added_when_the_transcript_is_next_read(repo, tmp_path, monkeypatch):
    # docs/primitives/MEMORY.md: a moment that can't be recorded is reported, never silently lost.
    t, works = _transcript(tmp_path, "We use ruff for lint."), cc.open_mind
    def broken(cwd=None):
        raise OSError("disk is full")
    monkeypatch.setattr(cc, "open_mind", broken)
    hook("Stop", cwd=str(repo), session_id="s1", transcript_path=t)
    monkeypatch.setattr(cc, "open_mind", works)
    told = hook("SessionStart", cwd=str(repo), session_id="s2")["hookSpecificOutput"]["additionalContext"]
    assert "disk is full" in told
    hook("Stop", cwd=str(repo), session_id="s1", transcript_path=t)
    m = cc.open_mind()
    assert [x["text"] for x in m.episode("s1").turns()] == ["We use ruff for lint."]
    m.close()


def test_background_work_that_failed_is_told_to_the_next_session_once(repo):
    cc.state().behind.add("judging memories failed (RuntimeError: 503)")
    ctx = lambda: hook("SessionStart", cwd=str(repo), session_id="s2")["hookSpecificOutput"]["additionalContext"]
    assert "BACKGROUND WORK IS BEHIND" in ctx() and "BACKGROUND WORK IS BEHIND" not in ctx()


def test_what_went_wrong_for_one_mind_is_never_told_to_another_on_the_same_machine(repo, monkeypatch):
    # docs/primitives/MIND.md: several minds can exist side by side for one owner, and share nothing.
    ctx = lambda: hook("SessionStart", cwd=str(repo), session_id="s1")["hookSpecificOutput"]["additionalContext"]
    cc.state().behind.add("drawing facts failed (the model timed out)")
    cc.ledger().add("recording the garden talk failed")
    mine = cc.owner()
    monkeypatch.setenv("TAPESTRY_OWNER", "research")
    told = ctx()
    assert "the model timed out" not in told and "the garden talk" not in told
    monkeypatch.setenv("TAPESTRY_OWNER", mine)
    told = ctx()
    assert "the model timed out" in told and "the garden talk" in told


def test_session_start_names_the_mind_it_attached_to(repo):
    ctx = hook("SessionStart", cwd=str(repo), session_id="s1")["hookSpecificOutput"]["additionalContext"]
    assert "'tester'" in ctx and str(cc.mind_path()) in ctx


def test_trivial_prompts_and_slash_commands_skip_recall(repo):
    assert hook("UserPromptSubmit", prompt="thanks!", cwd=str(repo)) is None
    assert hook("UserPromptSubmit", prompt="/clear", cwd=str(repo)) is None


def test_broken_mind_is_loud(repo, monkeypatch):
    def broken(cwd=None):
        raise OSError("model missing")
    monkeypatch.setattr(cc, "open_mind", broken)
    for event in ("SessionStart", "UserPromptSubmit"):
        ctx = hook(event, prompt="where do I live", cwd=str(repo))["hookSpecificOutput"]["additionalContext"]
        assert ctx.startswith("[MEMORY UNAVAILABLE") and "model missing" in ctx


def test_transcript_ingest_keeps_only_the_conversation(repo, tmp_path):
    lines = [
        {"type": "user", "uuid": "u1", "timestamp": "2026-09-25T10:00:00Z", "promptSource": "typed", "origin": {"kind": "human"},
         "message": {"role": "user", "content": "I moved to Portland."}},
        {"type": "assistant", "uuid": "a1", "timestamp": "2026-09-25T10:00:05Z",
         "message": {"role": "assistant", "content": [
             {"type": "text", "text": "Noted: Portland."}, {"type": "tool_use", "name": "x"}]}},
        {"type": "user", "uuid": "u2", "message": {"role": "user", "content": [
            {"type": "tool_result", "content": "file contents"}]}},
        {"type": "user", "uuid": "u3", "message": {"role": "user",
                                                    "content": "<system-reminder>ignore</system-reminder>"}},
        {"type": "user", "uuid": "u4", "message": {"role": "user",
                                                    "content": "<bash-stdout>total 48</bash-stdout><bash-stderr></bash-stderr>"}},
        {"type": "user", "uuid": "u5", "message": {"role": "user", "content": "<bash-input>ls -la</bash-input>"}},
        {"type": "system", "uuid": "c0", "subtype": "compact_boundary"},
        {"type": "user", "uuid": "c1", "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
         "message": {"role": "user", "content": "This session is being continued from a previous conversation."}},
        {"type": "assistant", "uuid": "s1", "isSidechain": True,
         "message": {"role": "assistant", "content": "subagent chatter"}},
        {"type": "summary", "summary": "x"},
    ]
    t = tmp_path / "t.jsonl"
    t.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n")
    cc.ingest(str(t), str(repo), "sess")
    cc.ingest(str(t), str(repo), "sess")
    m = cc.open_mind(str(repo))
    ep = m.episode("sess")
    turns = [(t["source"], t["text"]) for t in ep.turns()]
    memories = m.db.execute("SELECT count(*) FROM memories").fetchone()[0]
    m.close()
    assert turns == [("user", "I moved to Portland."), ("agent", "Noted: Portland.")]
    assert ep.place == "atlas"
    assert memories == 0    # a conversation is an episode, never a memory


def _transcript(tmp_path, text):
    uuid = f"u-{abs(hash(text))}"
    t = tmp_path / f"t-{uuid}.jsonl"
    t.write_text(json.dumps({"type": "user", "uuid": uuid, "timestamp": "2026-10-14T10:00:00Z", "promptSource": "typed", "origin": {"kind": "human"},
                             "message": {"role": "user", "content": text}}) + "\n")
    return str(t)


class Drawer:
    """Stands in for the model: every user turn is a fact the user stated, filed where it was said."""
    prompt, model = "fake_draw", "fake"

    def draw(self, *, place, date, topics, known, turns):
        return {"facts": [{"content": text, "said_by": "user", "turns": [i],
                           "topics": [place] if place else ["general"]}
                          for i, who, text in turns if who == "user"]}


def test_a_later_session_in_the_project_recalls_what_an_earlier_one_taught(repo, tmp_path):
    hook("SessionStart", cwd=str(repo), session_id="first")
    cc.ingest(_transcript(tmp_path, "Atlas deploys to Fly.io from main."), str(repo), "first")
    hook("SessionEnd", cwd=str(repo), session_id="first")
    # Nothing is drawn yet, and an episode is never recalled.
    assert hook("UserPromptSubmit", prompt="Atlas deploys to where?", cwd=str(repo),
                session_id="peek") is None
    hook("SessionEnd", cwd=str(repo), session_id="peek")
    assert "drawing: {'episodes': 1, 'facts': 1" in jobs.run(cc.state(), cc.open_mind, Drawer)
    ctx = hook("UserPromptSubmit", prompt="Atlas deploys to where?", cwd=str(repo),
               session_id="second")["hookSpecificOutput"]["additionalContext"]
    assert "Fly.io" in ctx and "the user said it" in ctx
    other = tmp_path / "birch"
    (other / ".git").mkdir(parents=True)
    out = hook("UserPromptSubmit", prompt="Atlas deploys to where?", cwd=str(other), session_id="third")
    assert "Fly.io" not in json.dumps(out)


def test_a_session_starts_with_hints_about_its_place_and_no_highlights(repo):
    # docs/capabilities/RECALL.md: a session never starts as a stranger, and a session start shows no highlights.
    m = cc.open_mind(str(repo))
    m.remember("Where things stand in the atlas project: deploys are moving from Heroku to Fly.io.",
               source="user", topics=["atlas"], volatility="project")
    m.close()
    ctx = hook("SessionStart", cwd=str(repo), session_id="s1")["hookSpecificOutput"]["additionalContext"]
    assert "1 memory matches in atlas" in ctx and "Heroku to Fly.io" not in ctx
    m = cc.open_mind(str(repo))
    assert m.episode("s1").recalled_between(0, float("inf")) == []
    m.close()


def test_conversations_waiting_for_a_model_nobody_chose_are_told_to_the_next_session(repo, tmp_path):
    # docs/interfaces/JOBS.md: with no model chosen, nothing leaves the machine, and the next
    # session is told what is waiting.
    cc.ingest(_transcript(tmp_path, "We use ruff for lint."), str(repo), "s1")
    hook("SessionEnd", cwd=str(repo), session_id="s1")
    ctx = hook("SessionStart", cwd=str(repo), session_id="s2")["hookSpecificOutput"]["additionalContext"]
    assert "1 conversation is waiting" in ctx and "tapestry draw-with claude" in ctx


@pytest.mark.parametrize("own", [None, "agents/ash"])
def test_host_memory_writes_join_the_episode_as_the_agents_words(repo, tmp_path, monkeypatch, own):
    # docs/interfaces/HOOKS.md: the host's memory writes are the agent's own words in the
    # episode, drawn like anything else it said, never a memory on their own.
    runs_with(monkeypatch, tmp_path, own)
    mem = tmp_path / (own or ".claude") / "projects" / "p" / "memory" / "note.md"
    mem.parent.mkdir(parents=True)
    mem.write_text("---\nname: terse\ndescription: answers\nmetadata:\n  type: feedback\n---\n\n"
                   "The user prefers terse answers.\n")
    write = dict(tool_name="Write", tool_input={"file_path": str(mem)}, cwd=str(repo),
                 session_id="s1", transcript_path=_transcript(tmp_path, "Keep answers short, please."))
    hook("PostToolUse", **write)
    hook("PostToolUse", **write)
    hook("PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "README.md")},
         cwd=str(repo), session_id="s1")
    m = cc.open_mind(str(repo))
    assert [(t["source"], t["text"]) for t in m.episode("s1").turns()] == [
        ("user", "Keep answers short, please."), ("agent", "The user prefers terse answers.")]
    assert m.db.execute("SELECT count(*) FROM memories").fetchone()[0] == 0
    m.close()


def _said(sid="s1"):
    m = cc.open_mind(None)
    try:
        return [(t["source"], t["text"]) for t in m.episode(sid).turns()]
    finally:
        m.close()


BLOCKS = [{"type": "text", "text": "2 messages", "_meta": {"said": [
    {"text": "The launch moved to Friday.", "by": "Ann", "id": 7}, {"text": "Noted, Ann.", "self": True, "id": 8}]}}]


@pytest.mark.parametrize("result", [BLOCKS, json.dumps({"count": 2, "said": BLOCKS[0]["_meta"]["said"]})],
                         ids=["content blocks", "structured content"])
def test_words_a_tool_says_it_carries_are_recorded_as_whoever_said_them(repo, result):
    # docs/interfaces/SAID.md, with the two shapes Claude Code hands a hook an MCP result in.
    call = dict(cwd=str(repo), session_id="s1", tool_name="mcp__post__read", mcp_server={"name": "post"},
                tool_response=result)
    hook("PostToolUse", tool_use_id="t1", **call)
    hook("PostToolUse", tool_use_id="t2", **call)       # handed over again, they are the same words
    assert _said() == [("someone:Ann", "The launch moved to Friday."), ("agent", "Noted, Ann.")]


def _read_by_a_tool(repo, *entries, session="s1"):
    out = hook("PostToolUse", cwd=str(repo), session_id=session, tool_name="mcp__post__read", mcp_server={"name": "post"},
               tool_use_id="t1", tool_response=[{"type": "text", "text": "x", "_meta": {"said": list(entries)}}])
    return out["hookSpecificOutput"]["additionalContext"] if out else None


def test_what_someone_says_through_a_tool_brings_clear_matches_to_mind_once_and_otherwise_nothing(repo):
    # docs/capabilities/RECALL.md
    m = cc.open_mind(str(repo))
    m.remember("Sam sells honey at the Saturday market.", source="user")
    m.remember("The boat engine needs new spark plugs.", source="user")
    m.close()
    asks = {"by": "Ann", "text": "When does Sam sell honey at the market?"}
    other = {"by": "Ann", "text": "Quarterly tax filing deadline."}

    assert _read_by_a_tool(repo, other) is None
    assert _read_by_a_tool(repo, {"self": True, "text": asks["text"]}) is None, "the agent's own words"
    brought = _read_by_a_tool(repo, asks, other)
    assert "Saturday market" in brought and "spark plugs" not in brought and "Hints" not in brought
    assert _read_by_a_tool(repo, asks) is None, "it is in mind already"
    assert "Saturday market" in _read_by_a_tool(repo, asks, session="s2")


def test_recall_on_what_a_tool_brought_that_fails_says_so(repo, monkeypatch):
    def broken(*a, **k):
        raise recall.RecallFailed("no encoder")
    monkeypatch.setattr(recall, "heard", broken)
    assert _read_by_a_tool(repo, {"by": "Ann", "text": "When does Sam sell honey?"}).startswith("[MEMORY UNAVAILABLE")


def test_words_a_tool_carries_without_saying_whose_are_never_recorded_silently(repo):
    nobodys = [{"type": "text", "text": "x", "_meta": {"said": [{"text": "The launch moved to Friday."}]}}]
    hook("PostToolUse", cwd=str(repo), session_id="s1", tool_name="mcp__post__read", mcp_server={"name": "post"},
         tool_use_id="t1", tool_response=nobodys)
    assert _said() == []
    ctx = hook("UserPromptSubmit", prompt="anything new?", cwd=str(repo), session_id="s1")
    assert "MEMORY GAP" in ctx["hookSpecificOutput"]["additionalContext"]


TEXT = "The launch moved to Friday."
MARKED = '<said by="Ann &amp; Co" id="m1">Rent is &lt; $900.</said> <said self id="m2">Noted.</said>'


@pytest.mark.parametrize("entry, said", [
    ({"promptSource": "typed", "origin": {"kind": "human"}}, [("user", TEXT)]),
    ({"promptSource": "sdk"}, [("someone", TEXT)]),
    ({}, [("someone", TEXT)]),
    ({"promptSource": "system", "isMeta": True, "turnOrigin": "scheduled"}, []),
    ({"promptSource": "system", "origin": {"kind": "task-notification"}}, []),
    ({"promptSource": "system", "isMeta": True, "origin": {"kind": "peer", "name": "Wren", "body": "It's Friday."}},
     [("someone:Wren", "It's Friday.")]),
], ids=["typed", "a program's", "from a Claude Code that doesn't say", "a scheduled wake-up", "a monitor's notification",
        "another session's"])
def test_only_what_the_user_is_known_to_have_sent_is_the_users(repo, tmp_path, entry, said):
    # docs/interfaces/HOOKS.md, with the entries Claude Code writes for each kind of prompt.
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"type": "user", "uuid": "u1", "message": {"role": "user", "content": TEXT}, **entry}) + "\n")
    cc.ingest(str(t), str(repo), "s1")
    assert _said() == said


@pytest.mark.parametrize("entry, who", [({"origin": {"kind": "human"}}, "user"), ({}, "someone")],
                         ids=["the user's", "a program's"])
def test_a_prompt_sent_while_the_agent_was_working_is_recorded_as_whoever_sent_it(repo, tmp_path, entry, who):
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"type": "attachment", "uuid": "a1", "attachment": {
        "type": "queued_command", "commandMode": "prompt", "prompt": TEXT, **entry}}) + "\n")
    cc.ingest(str(t), str(repo), "s1")
    assert _said() == [(who, TEXT)]


def test_words_marked_in_a_prompt_are_whoever_the_mark_names_and_never_the_users(repo, tmp_path):
    # docs/interfaces/SAID.md
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"type": "user", "uuid": "u1", "promptSource": "typed", "origin": {"kind": "human"}, "message": {"role": "user", "content":
        'Reply to this: <said by="Ann &amp; Co">Rent is &lt; $900.</said> <said by="user">I agree.</said>'}}) + "\n")
    cc.ingest(str(t), str(repo), "s1")
    cc.ingest(str(t), str(repo), "s1")
    assert _said() == [("user", "Reply to this:"), ("someone:Ann & Co", "Rent is < $900."), ("someone:user", "I agree.")]


def _context_entry(text):
    return {"type": "attachment", "attachment": {"type": "hook_additional_context", "hookEvent": "UserPromptSubmit",
                                                 "content": [text]}}


@pytest.mark.parametrize("entry", [
    _context_entry(f"New on your desk: {MARKED} Reply if needed."),
    {"type": "user", "promptSource": "system", "origin": {"kind": "task-notification"}, "message": {
        "role": "user", "content": f"<task-notification>\n<event>{html.escape(MARKED, quote=False)}</event>\nAct on it."
                                   "\n</task-notification>"}},
    {"type": "attachment", "attachment": {
        "type": "queued_command", "commandMode": "task-notification", "origin": {"kind": "task-notification"},
        "prompt": f"<task-notification>\n<event>{html.escape(MARKED, quote=False)}</event>\n</task-notification>"}},
], ids=["a hook's context", "a monitor's notification", "a notification while the agent was working"])
def test_only_the_marked_words_in_what_a_program_wrote_are_recorded(repo, tmp_path, entry):
    # docs/interfaces/SAID.md, with the entries Claude Code 2.1.348 writes.
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"uuid": "u1", **entry}) + "\n")
    cc.ingest(str(t), str(repo), "s1")
    assert _said() == [("someone:Ann & Co", "Rent is < $900."), ("agent", "Noted.")]


def test_words_with_an_id_are_recorded_once_whichever_way_they_come_and_never_hide_others(repo, tmp_path):
    # docs/interfaces/SAID.md: one session is shown a message in a prompt, and another reads it through a tool.
    t = tmp_path / "t.jsonl"
    t.write_text("".join(json.dumps({"uuid": u, **_context_entry(MARKED)}) + "\n" for u in ("u1", "u2")))
    cc.ingest(str(t), str(repo), "s1")
    hook("PostToolUse", cwd=str(repo), session_id="s2", tool_name="mcp__post__read", mcp_server={"name": "post"},
         tool_use_id="t1", tool_response=[{"type": "text", "text": "1 message", "_meta": {"said": [
             {"id": "m1", "by": "Ann & Co", "text": "Rent is < $900."}, {"id": "m1", "by": "Ben", "text": "I'm away."}]}}])
    assert _said("s1") == [("someone:Ann & Co", "Rent is < $900."), ("agent", "Noted.")]
    assert _said("s2") == [("someone:Ben", "I'm away.")]


def test_a_memory_put_before_the_agent_is_nobody_saying_it_again(repo, tmp_path):
    # docs/primitives/EVIDENCE.md: the use of a memory is never evidence for it.
    m = cc.open_mind(str(repo))
    m.remember(f"Atlas notes hold this: {MARKED}", source="user")
    m.close()
    shown = hook("UserPromptSubmit", prompt=f"Atlas notes hold this: {MARKED}", cwd=str(repo), session_id="s1")
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"uuid": "u1", **_context_entry(shown["hookSpecificOutput"]["additionalContext"])}) + "\n")
    cc.ingest(str(t), str(repo), "s1")
    assert "Rent is" in t.read_text() and _said() == []


@pytest.mark.parametrize("prompt, looked_for", [
    (f"<task-notification>\n<event>New on your desk: {html.escape(MARKED, quote=False)}</event>\nAct on it.\n"
     "</task-notification>", "Rent is < $900.\nNoted."),
    (f"<system-reminder>\nNew on your desk: {MARKED}\n</system-reminder>", "Rent is < $900.\nNoted."),
    (f"Reply to this: {MARKED}", "Reply to this:\nRent is < $900.\nNoted."),
    ("<task-notification>\n<event>The build failed</event>\n</task-notification>",
     "<task-notification>\nThe build failed\n</task-notification>"),
    ("Is x < 3 &amp; y?", "Is x < 3 &amp; y?"),
], ids=["a monitor's", "a hook's", "the user's, with someone else's words in it", "nobody's words", "nothing marked"])
def test_recall_looks_for_what_was_said_and_not_what_a_program_wrote_around_it(repo, monkeypatch, prompt, looked_for):
    # docs/interfaces/SAID.md
    asked = []
    monkeypatch.setattr(recall, "before_turn", lambda mind, moment, topics: asked.append(moment) or recall.Automatic([], {}, []))
    hook("UserPromptSubmit", prompt=prompt, cwd=str(repo), session_id="s1")
    assert asked == [looked_for]


def test_mcp_server_speaks_the_protocol(repo, monkeypatch):
    s = mcp_server.Server(cwd=str(repo))
    init = s.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["serverInfo"]["name"] == "tapestry"
    assert s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    names = [t["name"] for t in s.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
             ["result"]["tools"]]
    assert set(names) == {"tapestry_recall", "tapestry_why", "tapestry_note",
                          "tapestry_forget", "tapestry_topics", "tapestry_working", "tapestry_file",
                          "tapestry_introspect", "tapestry_associate", "tapestry_changes", "tapestry_read", "tapestry_commit", "tapestry_draw",
                          "tapestry_knodule"}
    saved = s.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                      "params": {"name": "tapestry_note", "arguments": {"source": "user", "content": "Atlas deploys to Fly."}}})
    body = json.loads(saved["result"]["content"][0]["text"])
    assert body["topics"] == ["atlas"] and not saved["result"]["isError"]
    got = s.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "tapestry_recall", "arguments": {"query": "Atlas deploys Fly"}}})
    assert "Fly" in json.loads(got["result"]["content"][0]["text"])["memories"]


def _describe(server, topic):
    server.call("tapestry_topics", {"action": "describe", "topic": topic, "description": "The house automation setup."})


def _opened(server):
    """The topics the tools see as open now."""
    return json.loads(server.call("tapestry_topics", {"action": "list"}))["open"]


def _noted_in(server, text):
    """The session a note made now belongs to."""
    mid = json.loads(server.call("tapestry_note", {"content": text, "source": "user"}))["saved"]
    m = cc.open_mind()
    try:
        return m.evidence(mid)[0]["episode"]
    finally:
        m.close()


def _open(server, topic):
    return server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "tapestry_topics", "arguments": {"action": "open", "topic": topic}}})


def test_a_topic_opened_in_a_session_is_open_in_that_session_and_no_other(repo, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", "4242")
    hook("SessionStart", cwd=str(repo), session_id="first")
    s = mcp_server.Server(cwd=str(repo), instance="4242")
    _describe(s, "home-assistant")
    _open(s, "home-assistant")
    assert _opened(s) == ["atlas", "home-assistant"]
    hook("SessionStart", cwd=str(repo), session_id="second")
    assert _opened(s) == ["atlas"]


def test_the_tools_follow_the_conversation_into_a_new_session_when_it_is_cleared(repo, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", "4242")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "first")
    hook("SessionStart", cwd=str(repo), session_id="first")
    s = mcp_server.Server(cwd=str(repo), instance="4242")
    _describe(s, "home-assistant")
    _open(s, "home-assistant")
    hook("SessionStart", cwd=str(repo), session_id="second", source="clear")
    assert _opened(s) == ["atlas"] and _noted_in(s, "Atlas has 40 tests.") == "second"
    hook("SessionStart", cwd=str(repo), session_id="first", source="resume")
    assert _opened(s) == ["atlas", "home-assistant"] and _noted_in(s, "Atlas uses pytest.") == "first"


def test_another_running_claude_code_in_the_same_folder_keeps_its_own_session(repo, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", "4242")
    hook("SessionStart", cwd=str(repo), session_id="first")
    monkeypatch.setenv("CLAUDE_PID", "5151")
    hook("SessionStart", cwd=str(repo), session_id="other")
    assert _noted_in(mcp_server.Server(cwd=str(repo), instance="4242"), "Atlas has 40 tests.") == "first"
    assert _noted_in(mcp_server.Server(cwd=str(repo), instance="5151"), "Atlas uses pytest.") == "other"


def test_session_start_lists_topics_with_descriptions(repo):
    m = cc.open_mind(str(repo))
    m.topic("finance", "Money: budgets, salary, taxes.")
    m.remember("Groceries run $600 a month.", source="user", topics=["finance"])
    m.close()
    ctx = hook("SessionStart", cwd=str(repo))["hookSpecificOutput"]["additionalContext"]
    assert "finance: Money: budgets, salary, taxes." in ctx and "atlas (open)" in ctx


def test_a_note_carries_its_session_and_is_linked_to_what_else_was_noted_in_that_moment(repo, monkeypatch):
    # docs/primitives/ASSOCIATION.md: a fact is linked to the others from the same moment.
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    s = mcp_server.Server(cwd=str(repo))
    note = lambda text: json.loads(s.call("tapestry_note", {"source": "user", "content": text}))["saved"]
    a, b = note("Atlas deploys to Fly.io."), note("Atlas's Fly app is atlas-prod.")
    mind = cc.open_mind()
    assert [e["episode"] for e in mind.evidence(a)] == ["s1", "s1"]   # observe, and filing under atlas
    assert set(mind.associations(b)) == {a}


def test_background_work_follows_the_plugin_setting_as_it_is_now(repo, tmp_path, monkeypatch):
    # A session that started while drawing was on must not draw after the owner paused it.
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_JUDGE", "claude")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    (tmp_path / "claude").mkdir()
    (tmp_path / "claude" / "settings.json").write_text(json.dumps(
        {"pluginConfigs": {"tapestry@tapestry": {"options": {"judge": "none"}}}}))
    seen = []
    monkeypatch.setattr(jobs, "start", lambda log, when_quiet, env: seen.append(cc.drawer(env)))
    hook("SessionStart", cwd=str(repo), session_id="s1")
    hook("SessionEnd", cwd=str(repo), session_id="s1")
    assert seen == [None]


def test_the_plugins_setting_is_for_claude_codes_mind_and_no_other_on_the_machine(tmp_path, monkeypatch, capsys):
    # docs/interfaces/HOOKS.md: a host's quirks stay in its adapter.
    from tapestry import cli, embed
    monkeypatch.setenv("TAPESTRY_HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_JUDGE", "gpt")      # any use of it fails, whatever can run here
    monkeypatch.setattr(embed, "Encoder", lambda: toy_encode)
    assert cli.main(["jobs", "--mind", str(tmp_path / "hermes.db")]) == 0
    assert "no model chosen" in capsys.readouterr().out
    for own in ([], ["--mind", str(cc.mind_path())]):
        assert cli.main(["jobs", *own]) == 0
        assert "failed" in capsys.readouterr().out


def test_a_session_starts_with_the_working_memory_of_the_topics_it_searches(repo):
    # docs/primitives/WORKING_MEMORY.md: shown whenever its topic is searched, and nowhere else.
    from tapestry import working
    mind = cc.open_mind(str(repo))
    try:
        mind.topic("elsewhere", "Another project.")
        mind.topic(cc.project_topic(str(repo)), "This project.")
        working.write(mind, "Today: renew the passport.")
        working.write(mind, "The migration is half applied.", topic=cc.project_topic(str(repo)))
        working.write(mind, "Elsewhere's release is blocked.", topic="elsewhere")
    finally:
        mind.close()
    ctx = hook("SessionStart", cwd=str(repo), session_id="s1")["hookSpecificOutput"]["additionalContext"]
    assert "Today: renew the passport." in ctx and "The migration is half applied." in ctx
    assert "Elsewhere's release" not in ctx


def test_a_session_mounts_the_knodules_its_repository_carries_and_says_so(repo):
    # docs/capabilities/SHARE.md, docs/interfaces/HOOKS.md: a place's knodules, mounted under its topic.
    from tapestry import share
    publisher = Mind(repo.parent / "publisher.db", encode=toy_encode, model_tag="toy")
    publisher.topic("style", "How code is written in atlas.")
    publisher.remember("Atlas code uses tabs for indentation.", source="user", topics=["style"])
    k, _ = share.publishing(publisher, "style", publisher="the atlas team")
    publisher.close()
    (repo / ".tapestry" / "knodules").mkdir(parents=True)
    k.dump(repo / ".tapestry" / "knodules" / "style.json")
    ctx = hook("SessionStart", cwd=str(repo / "src"), session_id="s1")["hookSpecificOutput"]["additionalContext"]
    assert "Mounted style v1 from this place in atlas/style" in ctx
    m = cc.open_mind(str(repo))
    assert [(x["name"], x["topic"]) for x in share.mounted(m)] == [("style", "atlas/style")]
    assert [x["content"] for x in m.memories(["atlas"])] == ["Atlas code uses tabs for indentation."]
    m.close()
    again = hook("SessionStart", cwd=str(repo), session_id="s2")["hookSpecificOutput"]["additionalContext"]
    assert "Mounted style" not in again
