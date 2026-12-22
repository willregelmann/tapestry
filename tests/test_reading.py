"""Readings: sources the agent or the owner chose, read by Tapestry (docs/primitives/EPISODE.md,
docs/capabilities/CONSOLIDATE.md, docs/interfaces/TOOLS.md), with a scripted model."""

from __future__ import annotations

import json

import pytest

from tapestry import consolidate, draw, episode, sources, tools
from tapestry.memory import NotCurrent
from tapestry.mind import Mind
from tests.test_mind import toy_encode

ADDRESS = "https://example.org/hives"
PAGE = {"title": "Keeping bees", "url": ADDRESS,
        "sections": [("Hives", "A Langstroth hive has movable frames."),
                     ("Swarms", "A colony swarms when it outgrows its hive.")]}


class Reader:
    """A model that answers each window of a reading with the next scripted list of facts."""
    prompt, model = "scripted", "scripted-model"

    def __init__(self, *answers):
        self.answers, self.shown = list(answers), []

    def draw(self, **kw):
        raise AssertionError("a reading is never drawn as a conversation")

    def read(self, *, about, title, date, known, passages, before=()):
        self.shown.append({"about": about, "title": title, "known": known, "passages": passages,
                           "before": before})
        return self.answers.pop(0) if self.answers else []


@pytest.fixture
def mind(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    m.topic("bees", "How to keep bees: hives, swarms and honey.")
    yield m
    m.close()


def read(mind, page=PAGE, *, session="s1", topic="bees", at=100.0):
    mind.episode(session, None).end(at)
    return episode.Episode.read(mind, session, address=page["url"], title=page["title"], topic=topic,
                                passages=page["sections"], at=at)


def memories(mind):
    return [r[0] for r in mind.db.execute("SELECT content FROM memories ORDER BY id")]


def test_a_readings_words_belong_to_its_source_never_to_the_user_or_the_agent(mind):
    ep = read(mind)
    assert {t["source"] for t in ep.turns()} == {episode.SOURCE}
    assert ep.reading and ep.address == ADDRESS and ep.topic == "bees"
    with pytest.raises(ValueError):
        ep.add_turn("more", "user", "Bees like clover.")


def test_asking_for_the_same_source_twice_in_a_session_gives_one_reading(mind):
    assert read(mind).id == read(mind).id
    assert mind.db.execute("SELECT count(*) FROM turns").fetchone()[0] == 2


def test_a_reading_is_drawn_while_the_conversation_that_asked_for_it_goes_on(mind):
    # docs/primitives/EPISODE.md: a reading is closed once the source has been read.
    live = mind.episode("live", None)
    live.add_turn("live:0", "user", "Learn about bees.", 10_000.0)
    ep = episode.Episode.read(mind, "live", address=ADDRESS, title="Keeping bees", topic="bees",
                              passages=PAGE["sections"], at=10_001.0)
    assert [e.id for e in episode.waiting(mind, now=10_060.0)] == [ep.id]


def test_a_reading_is_drawn_in_full_and_a_long_source_leaves_as_much_for_its_length(mind):
    # docs/capabilities/CONSOLIDATE.md: no gist budget, and windows small enough that length counts.
    long = {**PAGE, "sections": [(f"Part {i}", "Bees. " * 1200) for i in range(4)]}   # ~7k chars each
    word = lambda n: "".join("abcdefghij"[int(d)] for d in f"{n:03d}")     # the toy encoder reads letters
    reader = Reader(*[[{"content": f"Hive {word(w * 30 + i)}x keeps {word(i)}y comb near {word(w)}z frames.",
                        "passages": [1]} for i in range(30)] for w in range(4)])
    read(mind, long)
    consolidate.consolidate(mind, reader)
    assert len(reader.shown) == 4                                  # one window per part, not one for all
    assert len(memories(mind)) == 120                              # every fact kept, no budget


def test_what_a_reading_says_is_its_sources_claim_filed_where_it_was_read_for_and_cites_it(mind):
    read(mind)
    consolidate.consolidate(mind, Reader([{"content": "A Langstroth hive has movable frames.", "passages": [1]}]))
    (mid,) = [r[0] for r in mind.db.execute("SELECT id FROM memories")]
    first = mind.evidence(mid)[0]
    assert first["source"] == "web" and ADDRESS in first["note"] and "Keeping bees" in first["note"]
    assert [r[0] for r in mind.db.execute("SELECT t.name FROM memory_topics mt JOIN topics t ON t.id = mt.topic_id"
                                          " WHERE mt.memory_id=?", (mid,))] == ["bees"]
    assert mind.recall("Langstroth hive frames", topics=["bees"], k=1)[0].id == mid


def test_a_reading_never_supersedes_what_anything_but_its_own_source_said(mind):
    old = mind.remember("A Langstroth hive has fixed frames.", source="user", topics=["bees"])
    read(mind)
    consolidate.consolidate(mind, Reader([{"content": "A Langstroth hive has movable frames.", "passages": [1],
                                           "replaces": old, "supersedes": old}]))
    assert mind.superseded_by(old) is None
    assert len(memories(mind)) == 2                                  # both claims stay current


def test_evidence_still_names_the_source_once_the_reading_has_gone(mind):
    read(mind)
    consolidate.consolidate(mind, Reader([{"content": "A colony swarms when it outgrows its hive.", "passages": [2]}]))
    assert episode.expire(mind, now=100.0 + episode.KEEP * 2) >= 1
    assert mind.db.execute("SELECT count(*) FROM turns").fetchone()[0] == 0
    assert ADDRESS in mind.evidence(1)[0]["note"]


def test_a_source_said_again_confirms_what_the_mind_holds_rather_than_copying_it(mind):
    held = mind.remember("A Langstroth hive has movable frames.", source="user", topics=["bees"])
    read(mind)
    consolidate.consolidate(mind, Reader([{"content": "A Langstroth hive has movable frames.", "passages": [1]}]))
    assert len(memories(mind)) == 1
    confirms = [e for e in mind.evidence(held) if e["kind"] == "confirm"]
    assert len(confirms) == 1 and confirms[0]["source"] == "web" and ADDRESS in confirms[0]["note"]


# -- a source read again (docs/capabilities/CONSOLIDATE.md, docs/primitives/MEMORY.md) ---------------

HIVES = ("Hives", "A Langstroth hive has movable frames.")
SWARMS = ("Swarms", "A colony swarms when it outgrows its hive.")
HONEY = ("Honey", "Honey is harvested in late summer.")


def again(mind, sections, *, at):
    """The owner has the same source read again, as it stands now."""
    return episode.Episode.read(mind, None, address=ADDRESS, title="Keeping bees", topic="bees",
                                passages=sections, at=at)


def first_reading(mind):
    """The page read once: one fact from each of its two passages."""
    read(mind)
    consolidate.consolidate(mind, Reader([{"content": "A Langstroth hive has movable frames.", "passages": [1]},
                                          {"content": "A colony swarms when it outgrows its hive.", "passages": [2]}]))
    return 1, 2


def current(mind):
    return [m["content"] for m in mind.memories(["bees"])]


def test_a_source_read_again_draws_only_the_words_that_changed(mind):
    first_reading(mind)
    reader = Reader([])
    again(mind, [HIVES, HONEY], at=200.0)
    consolidate.consolidate(mind, reader)
    assert [[t for _, t in shown["passages"]] for shown in reader.shown] == [["Honey\n" + HONEY[1]]]


def test_what_a_source_no_longer_says_is_withdrawn_and_kept_in_history(mind):
    hives, swarms = first_reading(mind)
    again(mind, [HIVES], at=200.0)
    consolidate.consolidate(mind, Reader([]))
    assert not mind.current(swarms) and mind.current(hives)
    assert current(mind) == ["A Langstroth hive has movable frames."]
    assert [e["kind"] for e in mind.evidence(swarms)][-1] == "withdraw"
    assert all(r.id != swarms for r in mind.recall("colony swarms outgrows hive", topics=["bees"]))


def test_a_source_read_again_supersedes_what_it_said_before(mind):
    hives, _ = first_reading(mind)
    reader = Reader([{"content": "A Langstroth hive has removable frames.", "passages": [1], "replaces": hives}])
    again(mind, [("Hives", "A Langstroth hive has removable frames."), SWARMS], at=200.0)
    consolidate.consolidate(mind, reader)
    assert [i for i, _ in reader.shown[0]["before"]] == [hives]
    new = mind.superseded_by(hives)
    assert new is not None and mind.content(new) == "A Langstroth hive has removable frames."


def test_only_a_current_memory_is_superseded_or_confirmed(mind):
    # docs/primitives/MEMORY.md
    hives, swarms = first_reading(mind)
    mind.source_says(ADDRESS, [], at=200.0)
    with pytest.raises(NotCurrent):
        mind.remember("Colonies swarm in spring.", source="user", supersedes=swarms)
    with pytest.raises(NotCurrent):
        mind.confirm(swarms, source="user")
    assert memories(mind) == [mind.content(hives), mind.content(swarms)] and mind.superseded_by(swarms) is None


def test_a_memory_another_source_still_says_is_not_withdrawn(mind):
    hives, _ = first_reading(mind)
    other = {"title": "Beekeeping basics", "url": "https://example.org/basics", "sections": [HIVES]}
    read(mind, other, session="s2", at=150.0)
    consolidate.consolidate(mind, Reader([{"content": "A Langstroth hive has movable frames.", "passages": [1],
                                           "same_as": hives}]))
    again(mind, [SWARMS], at=200.0)
    consolidate.consolidate(mind, Reader([]))
    assert mind.current(hives)


def test_a_memory_someone_said_is_never_withdrawn_by_a_source(mind):
    hives, _ = first_reading(mind)
    mind.confirm(hives, source="user", at=150.0)
    again(mind, [SWARMS], at=200.0)
    consolidate.consolidate(mind, Reader([]))
    assert mind.current(hives)


def test_a_source_that_is_gone_withdraws_what_only_it_said(mind):
    hives, swarms = first_reading(mind)
    assert sorted(mind.source_says(ADDRESS, [], at=200.0)) == [hives, swarms]
    assert current(mind) == []


def test_drawing_a_reading_again_makes_what_it_withdrew_current_again(mind):
    _, swarms = first_reading(mind)
    later = again(mind, [HIVES], at=200.0)
    consolidate.consolidate(mind, Reader([]))
    plan = mind.redraw([later.id])
    assert swarms in plan.restored and mind.current(swarms)
    assert mind.said_now(ADDRESS) == {episode.passage("\n".join(HIVES)), episode.passage("\n".join(SWARMS))}


def test_drawing_a_reading_again_leaves_what_was_since_superseded_in_the_past(mind):
    # docs/primitives/MEMORY.md: a superseded memory stays in history while what replaced it is held.
    _, swarms = first_reading(mind)
    new = mind.remember("Colonies swarm in spring.", source="user", supersedes=swarms)
    later = again(mind, [HIVES], at=200.0)
    consolidate.consolidate(mind, Reader([]))
    assert swarms not in mind.redraw([later.id]).restored
    assert mind.superseded_by(swarms) == new and not mind.current(swarms)


def test_forgetting_a_correction_never_brings_back_what_no_source_says_any_more(mind):
    # docs/primitives/MEMORY.md: it is withdrawn once no source says it, superseded by then or not.
    hives, swarms = first_reading(mind)
    new = mind.remember("Colonies swarm in spring.", source="user", supersedes=swarms)
    assert mind.source_says(ADDRESS, [], at=200.0) == [hives]
    assert mind.forget(new).restored == [] and not mind.current(swarms)


def test_drawing_a_reading_again_brings_back_the_claim_it_had_replaced(mind):
    hives, _ = first_reading(mind)
    later = again(mind, [("Hives", "A Langstroth hive has removable frames."), SWARMS], at=200.0)
    consolidate.consolidate(mind, Reader([{"content": "A Langstroth hive has removable frames.", "passages": [1],
                                           "replaces": hives}]))
    assert not mind.current(hives)
    assert mind.redraw([later.id]).restored == [hives] and mind.current(hives)


def test_a_source_read_again_unchanged_changes_nothing(mind):
    first_reading(mind)
    before = mind.db.execute("SELECT count(*) FROM evidence").fetchone()[0]
    reader = Reader([])
    again(mind, [HIVES, SWARMS], at=200.0)
    consolidate.consolidate(mind, reader)
    assert reader.shown == []
    assert mind.db.execute("SELECT count(*) FROM evidence").fetchone()[0] == before


# -- the tool (docs/interfaces/TOOLS.md) -------------------------------------------------------

@pytest.fixture
def session(mind):
    return tools.Session(mind, [], place="bees", episode=mind.episode("s1", "bees"))


def call(session, **args):
    return json.loads(session.call("tapestry_read", args))


def test_the_read_tool_reads_now_and_says_nothing_is_in_memory_yet(session, mind, monkeypatch):
    monkeypatch.setattr(sources, "read", lambda url: PAGE)
    got = call(session, url=ADDRESS)
    assert got["read"] == "Keeping bees" and got["passages"] == 2 and got["topic"] == "bees"
    assert "Recall won't find it" in got["note"] and not got["held"]
    assert memories(mind) == []
    assert episode.Episode._load(mind, got["reading"]).reading


def test_a_source_that_cant_be_read_says_so_when_asked_and_nothing_waits(session, mind, monkeypatch):
    def unreadable(url):
        raise sources.Unreadable("couldn't fetch it")
    monkeypatch.setattr(sources, "read", unreadable)
    got = call(session, url=ADDRESS)
    assert "couldn't fetch it" in got["error"] and "nothing was read" in got["error"]
    assert mind.db.execute("SELECT count(*) FROM episodes WHERE kind='reading'").fetchone()[0] == 0


def test_a_reading_is_for_a_topic_that_exists(session, mind, monkeypatch):
    monkeypatch.setattr(sources, "read", lambda url: PAGE)
    assert "no topic" in call(session, url=ADDRESS, topic="wasps")["error"]
    assert call(session, url=ADDRESS, topic="general")["topic"] == "general"


def test_a_source_not_on_the_web_is_unreadable_and_never_empty():
    with pytest.raises(sources.Unreadable):
        sources.read("file:///etc/passwd")
    with pytest.raises(sources.Unreadable):
        sources.read("not an address")


def test_a_long_section_is_split_at_paragraphs_and_nothing_is_cut():
    text = "\n".join(f"Paragraph {i}. " + "word " * 300 for i in range(20))
    parts = sources._split([("Body", text)])
    assert len(parts) > 1 and all(len(t) <= sources.PASSAGE for _, t in parts)
    assert "".join(t.replace("\n", "") for _, t in parts) == text.replace("\n", "")


# -- the owner's command (docs/interfaces/COMMANDS.md) -------------------------------------------

def test_the_owner_has_files_read_into_a_topic_and_says_when_one_is_gone(tmp_path, monkeypatch):
    from tapestry import cli, embed
    monkeypatch.setattr(embed, "Encoder", lambda: toy_encode)
    path = tmp_path / "m.db"
    m = Mind(path, encode=toy_encode, model_tag=embed.MODEL_TAG)
    m.topic("bees", "How to keep bees.")
    m.close()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "hives.md").write_text("# Keeping bees\n\n## Hives\n\nA Langstroth hive has movable frames.\n")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["read", "docs/hives.md", "--topic", "bees", "--base", "https://example.org/repo",
                     "--mind", str(path)]) == 0
    m = Mind(path, encode=toy_encode, model_tag=embed.MODEL_TAG)
    (ep,) = episode.waiting(m, now=1e12)
    assert ep.address == "https://example.org/repo/docs/hives.md" and ep.topic == "bees" and ep.session is None
    consolidate.consolidate(m, Reader([{"content": "A Langstroth hive has movable frames.", "passages": [1]}]))
    m.close()
    assert cli.main(["read", "--gone", "https://example.org/repo/docs/hives.md", "--mind", str(path)]) == 0
    m = Mind(path, encode=toy_encode, model_tag=embed.MODEL_TAG)
    assert m.memories(["bees"]) == [] and len(m.memories(["bees"], superseded=True)) == 1
    m.close()


def test_a_command_for_a_mind_on_a_server_says_it_cant_finish_and_changes_nothing(tmp_path, monkeypatch, capsys):
    from tapestry import cli, embed
    from tapestry.hosts import claude_code as cc
    monkeypatch.setattr(embed, "Encoder", lambda: toy_encode)
    monkeypatch.setenv("TAPESTRY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_SERVER", "https://memory.example.org")
    cc.mind_path().parent.mkdir(parents=True)
    left = Mind(cc.mind_path(), encode=toy_encode, model_tag=embed.MODEL_TAG)   # a copy from before connecting
    left.topic("bees", "How to keep bees.")
    left.close()
    before = cc.mind_path().read_bytes()
    (tmp_path / "hives.md").write_text("# Keeping bees\n\nA Langstroth hive has movable frames.\n")
    for argv in (["read", str(tmp_path / "hives.md"), "--topic", "bees"], ["read", "--gone", "https://example.org/a"],
                 ["redraw", "--all", "--yes"], ["knodule", "list"], ["reembed"]):
        with pytest.raises(SystemExit) as stopped:
            cli.main(argv)
        assert stopped.value.code != 0 and "memory.example.org" in capsys.readouterr().err
    assert cc.mind_path().read_bytes() == before


# -- drawn in its session, by a subagent (docs/capabilities/CONSOLIDATE.md) --------------------------

HIVE = {"content": "A Langstroth hive has movable frames.", "passages": [1]}


def tool(session, name, **args):
    return json.loads(session.call(name, args))


def read_now(session, monkeypatch, page=PAGE, **args):
    monkeypatch.setattr(sources, "read", lambda url: page)
    return tool(session, "tapestry_read", url=page["url"], **args)["reading"]


def answer(session, shown, facts, **args):
    return tool(session, "tapestry_draw", reading=shown["reading"], claim=shown["claim"], window=shown["window"],
                facts=facts, **args)


def test_a_subagent_draws_a_reading_in_its_session_and_recall_finds_it_at_once(session, mind, monkeypatch):
    rid = read_now(session, monkeypatch)
    shown = tool(session, "tapestry_draw", reading=rid, drawer="haiku")
    assert shown["instructions"] == draw.READ_SYSTEM            # the background drawer's own instructions
    assert "Langstroth" in shown["text"] and "How to keep bees" in shown["text"]
    done = answer(session, shown, [HIVE])
    assert done["drawn"] and done["recorded"]["facts"] == 1
    hit = mind.recall("Langstroth hive frames", topics=["bees"], k=1)[0]
    assert mind.content(hit.id) == HIVE["content"]
    first = mind.evidence(hit.id)[0]
    assert first["source"] == "web" and ADDRESS in first["note"]  # the source's claim, whoever drew it
    assert episode.waiting(mind) == []                           # nothing is left for the job


def test_what_a_subagent_proposes_goes_through_the_same_checks(session, mind, monkeypatch):
    rid = read_now(session, monkeypatch)
    shown = tool(session, "tapestry_draw", reading=rid)
    done = answer(session, shown, [{"content": "Bees dance.", "passages": [9]},     # cites nothing it was shown
                                   {"content": "", "passages": [1]}, "not a fact",
                                   {**HIVE, "replaces": 12345, "same_as": 999}])    # ids it was never shown
    recorded = done["recorded"]
    assert (recorded["facts"], recorded["dropped"]) == (1, 3)
    assert [r["fact"] for r in recorded["refused"]] == [1, 2, 3]                    # and says why of each
    assert "numbered 1 to 2" in recorded["refused"][0]["why"] and "no content" in recorded["refused"][1]["why"]
    assert memories(mind) == [HIVE["content"]]


@pytest.mark.parametrize("passages", [["1"], "1", 1, ["#1"], [" 1 "]])
def test_a_passage_numbered_in_text_is_the_passage_it_names(session, mind, monkeypatch, passages):
    shown = tool(session, "tapestry_draw", reading=read_now(session, monkeypatch))
    assert answer(session, shown, [{**HIVE, "passages": passages}])["recorded"]["facts"] == 1
    assert memories(mind) == [HIVE["content"]]


def test_a_subagent_is_asked_for_facts_in_the_shape_the_background_drawer_is():
    asked = next(t for t in tools.SCHEMAS if t["name"] == "tapestry_draw")["parameters"]["properties"]["facts"]
    assert asked["items"] == draw._READ_SCHEMA["properties"]["facts"]["items"]
    assert asked["items"]["properties"]["passages"]["items"] == {"type": "integer"}


def test_passages_whose_facts_were_all_refused_still_wait_to_be_drawn(session, mind, monkeypatch):
    shown = tool(session, "tapestry_draw", reading=read_now(session, monkeypatch))
    refused = answer(session, shown, [{**HIVE, "passages": ["one"]}])
    assert "nothing was recorded" in refused["error"] and refused["refused"][0]["fact"] == 1
    assert refused["window"] == shown["window"] and not refused.get("drawn")
    assert answer(session, refused, [HIVE])["drawn"] and memories(mind) == [HIVE["content"]]


def test_the_job_never_asks_for_the_same_window_twice(mind):
    read(mind)
    reader = Reader([{**HIVE, "passages": [9]}])
    consolidate.consolidate(mind, reader)
    assert len(reader.shown) == 1 and memories(mind) == [] and episode.waiting(mind) == []


def test_a_long_reading_is_drawn_a_window_at_a_time_and_a_stale_answer_is_refused(session, mind, monkeypatch):
    long = {**PAGE, "sections": [(f"Part {i}", "Bees. " * 1200) for i in range(3)]}   # one window each
    shown = tool(session, "tapestry_draw", reading=read_now(session, monkeypatch, long))
    second = answer(session, shown, [])
    assert not second.get("drawn") and second["window"] > shown["window"]
    stale = answer(session, shown, [HIVE])
    assert "nothing was recorded" in stale["error"] and stale["window"] == second["window"]
    third = answer(session, second, [])
    assert answer(session, third, [])["drawn"]
    assert memories(mind) == []


def test_a_reading_being_drawn_is_left_to_whoever_claimed_it(session, mind, monkeypatch):
    rid = read_now(session, monkeypatch)
    tool(session, "tapestry_draw", reading=rid)
    assert "being drawn" in tool(session, "tapestry_draw", reading=rid)["error"]
    assert episode.waiting(mind) == []                           # nor does the job take it
    reader = Reader([HIVE])
    consolidate.consolidate(mind, reader)
    assert reader.shown == [] and memories(mind) == []


def test_a_claim_that_runs_out_leaves_the_reading_to_the_job(session, mind, monkeypatch):
    rid = read_now(session, monkeypatch)
    shown = tool(session, "tapestry_draw", reading=rid)
    later = __import__("time").time() + episode.CLAIM + 1
    assert [e.id for e in episode.waiting(mind, now=later)] == [rid]
    ep = episode.Episode._load(mind, rid)
    assert ep.claim("job:scripted", now=later)
    assert "run out" in answer(session, shown, [HIVE])["error"]  # the subagent's late answer is refused
    assert memories(mind) == []


def test_the_job_claims_a_reading_so_a_subagent_cant_draw_it_twice(session, mind, monkeypatch):
    rid = read_now(session, monkeypatch)
    consolidate.consolidate(mind, Reader([HIVE]))
    assert memories(mind) == [HIVE["content"]]
    again = tool(session, "tapestry_draw", reading=rid)
    assert again["drawn"] and memories(mind) == [HIVE["content"]]   # nothing left: drawn once


def test_a_reading_held_for_review_is_drawn_by_nothing_until_it_is_kept(session, mind, monkeypatch):
    rid = read_now(session, monkeypatch, review=True)
    assert episode.Episode._load(mind, rid).held
    assert episode.waiting(mind) == []
    assert "held for review" in tool(session, "tapestry_draw", reading=rid)["error"]
    assert tool(session, "tapestry_commit", keep=[rid])["kept"] == [rid]
    assert [e.id for e in episode.waiting(mind)] == [rid]


def test_a_discarded_reading_goes_unread_and_the_source_can_be_read_again(session, mind, monkeypatch):
    rid = read_now(session, monkeypatch, review=True)
    assert tool(session, "tapestry_commit", discard=[rid])["discarded"] == [rid]
    assert mind.db.execute("SELECT count(*) FROM turns").fetchone()[0] == 0
    assert "no reading" in tool(session, "tapestry_draw", reading=rid)["error"]
    assert read_now(session, monkeypatch) == rid and episode.waiting(mind)[0].id == rid


def test_a_committed_reading_cant_be_discarded(session, mind, monkeypatch):
    rid = read_now(session, monkeypatch)
    got = tool(session, "tapestry_commit", discard=[rid])
    assert "can't be discarded" in got["error"]
    assert mind.db.execute("SELECT count(*) FROM turns").fetchone()[0] == 2
