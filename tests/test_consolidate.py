"""Consolidate (docs/capabilities/CONSOLIDATE.md) and the life of an episode, with a scripted model."""

from __future__ import annotations

import json
import threading
import time

import pytest

from bench import judge
from tapestry import belief, consolidate, draw, episode, jobs
from tapestry.claude import ClaudeCode
from tapestry.mind import Mind
from tapestry.state import State
from tests.test_mind import toy_encode


class Scripted:
    """A model that answers each window with the next scripted answer, and keeps what it was shown."""
    prompt, model = "scripted", "scripted-model"

    def __init__(self, *answers):
        self.answers, self.shown = list(answers), []

    def draw(self, *, place, date, topics, known, turns):
        self.shown.append({"place": place, "known": known, "turns": turns})
        return self.answers.pop(0) if self.answers else {"facts": []}


@pytest.fixture
def mind(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    yield m
    m.close()


def ended(mind, sid="s1", place="atlas", turns=(("user", "We deploy atlas to Fly.io now."), ("agent", "Got it."))):
    ep = mind.episode(sid, place)
    for i, (who, text) in enumerate(turns):
        ep.add_turn(f"{sid}:{i}", who, text, 100.0 + i)
    ep.end(200.0)
    return ep


def fact(content, *, said_by="user", turns=(1,), topics=("atlas",), **kw):
    return {"content": content, "said_by": said_by, "turns": list(turns), "topics": list(topics), **kw}


def memories(mind):
    return [r[0] for r in mind.db.execute("SELECT content FROM memories ORDER BY id")]


def test_a_conversation_that_taught_nothing_adds_nothing(mind):
    ep = ended(mind, turns=(("user", "Can you run the tests?"), ("agent", "All 40 pass.")))
    consolidate.consolidate(mind, Scripted({"facts": []}))
    assert memories(mind) == [] and ep.drawn_through == ep.turns()[-1]["seq"]


def test_a_drawn_fact_is_attributed_to_whoever_said_it(mind):
    # docs/primitives/MEMORY.md: attributed to whoever the claim came from, not whoever wrote it down.
    ended(mind)
    consolidate.consolidate(mind, Scripted({"facts": [
        fact("Atlas deploys to Fly.io.", said_by="user", turns=[1]),
        fact("Atlas has 40 tests.", said_by="user", turns=[2])]}))     # turn 2 is the agent's
    sources = dict(mind.db.execute("SELECT m.content, e.source FROM memories m JOIN evidence e"
                                   " ON e.memory_id = m.id AND e.kind = 'observe'"))
    assert sources == {"Atlas deploys to Fly.io.": "user", "Atlas has 40 tests.": "inference"}


def believed(mind):
    """Each current memory, and why it is believed."""
    return {m["content"]: belief.why(mind.belief(m["id"]), time.time()).split(",")[0]
            for m in mind.memories(["general", "atlas"])}


def test_a_fact_someone_else_stated_is_their_claim_and_nobody_elses(mind):
    # docs/primitives/EVIDENCE.md: never the user's word, and never the agent's inference.
    ended(mind, turns=(("someone:Ann", "The launch is on Friday."), ("someone", "Atlas moved to Helsinki."),
                       ("user", "Thanks."), ("agent", "Ann owns the launch.")))
    consolidate.consolidate(mind, Scripted({"facts": [
        fact("The atlas launch is on Friday.", said_by="someone:Ann", turns=[1]),
        fact("Atlas runs in Helsinki.", said_by="someone", turns=[2]),
        fact("Ann owns the atlas launch.", said_by="someone:Ann", turns=[4])]}))     # turn 4 is the agent's
    assert believed(mind) == {"The atlas launch is on Friday.": "Ann said it",
                              "Atlas runs in Helsinki.": "someone said it (not known who)",
                              "Ann owns the atlas launch.": "the agent inferred it"}


def test_someone_else_replaces_only_what_they_alone_said_before(mind):
    # docs/capabilities/CONSOLIDATE.md: when two people disagree, each keeps their claim.
    users = mind.remember("The atlas launch is on Thursday.", source="user", topics=["atlas"], at=50.0)
    anns = mind.remember("The atlas demo is on Monday.", source="someone:Ann", topics=["atlas"], at=50.0)
    ended(mind, turns=(("someone:Ann", "The launch is on Friday and the demo on Tuesday."),))
    consolidate.consolidate(mind, Scripted({"facts": [
        fact("The atlas launch is on Friday.", said_by="someone:Ann", replaces=users),
        fact("The atlas demo is on Tuesday.", said_by="someone:Ann", replaces=anns)]}))
    assert mind.current(users) and not mind.current(anns)


def test_a_fact_that_cites_none_of_what_was_said_is_not_drawn(mind):
    ended(mind)
    stats = consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas is written in Go.", turns=[]),
                                                              fact("Atlas is written in Rust.", turns=[9])]}))
    assert memories(mind) == [] and stats["dropped"] == 2


def test_a_fact_the_mind_already_holds_gets_the_conversation_as_evidence_not_a_second_copy(mind):
    # The manual path never waits: a noted fact is already there, and drawing treats it as held.
    noted = mind.remember("Atlas deploys to Fly.io.", source="agent", topics=["atlas"], at=50.0)
    ep = ended(mind)
    ep.add_recalled([noted], 100.0)
    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas deploys to Fly.io.", same_as=noted)]}))
    assert memories(mind) == ["Atlas deploys to Fly.io."]
    assert [(e["kind"], e["source"], e["episode"]) for e in mind.evidence(noted)][-1] == ("confirm", "user", "s1")


def test_a_correction_supersedes_through_the_same_checks_and_the_old_memory_stays_in_history(mind):
    old = mind.remember("Atlas deploys to Heroku.", source="user", topics=["atlas"], at=50.0)
    ep = ended(mind)
    ep.add_recalled([old], 100.0)
    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas deploys to Fly.io.", replaces=old)]}))
    new = mind.superseded_by(old)
    assert new is not None and mind.content(new) == "Atlas deploys to Fly.io."
    assert mind.evidence(old)[-1]["source"] == "inference"         # the replacing was the model's call
    assert mind.content(old) == "Atlas deploys to Heroku."         # never rewritten


def test_the_model_can_only_point_at_memories_it_was_shown(mind):
    hidden = mind.remember("Sam's salary is $105,000.", source="user", topics=["finance"], at=10.0)
    ended(mind)
    drawer = Scripted({"facts": [fact("Atlas deploys to Fly.io.", replaces=hidden, builds_on=[hidden])]})
    consolidate.consolidate(mind, drawer)
    assert hidden not in {i for i, _ in drawer.shown[0]["known"]}
    assert mind.superseded_by(hidden) is None
    new = next(r[0] for r in mind.db.execute("SELECT id FROM memories WHERE id != ?", (hidden,)))
    assert mind.associations(new) == {}


def test_facts_from_one_moment_are_linked_to_each_other_and_to_what_they_build_on(mind):
    # docs/primitives/ASSOCIATION.md: every association is born with a fact.
    base = mind.remember("Atlas runs on Fly.io.", source="user", topics=["atlas"], at=50.0)
    ep = ended(mind)
    ep.add_recalled([base], 100.0)
    consolidate.consolidate(mind, Scripted({"facts": [
        fact("Atlas's Fly app is atlas-prod.", builds_on=[base]),
        fact("Atlas deploys from main.")]}))
    a, b = [r[0] for r in mind.db.execute("SELECT id FROM memories WHERE id != ? ORDER BY id", (base,))]
    assert set(mind.associations(a)) == {base, b} and set(mind.associations(b)) == {a}


def test_associations_strengthen_only_at_a_moment_that_taught_something_new(mind):
    a = mind.remember("Atlas runs on Fly.io.", source="user", topics=["atlas"], at=50.0)
    b = mind.remember("Atlas's Fly app is atlas-prod.", source="user", topics=["atlas"], at=50.0, associate=[a])
    born = mind.associations(a, now=100.0)[b]
    quiet = ended(mind, sid="quiet")
    quiet.add_recalled([a, b], 100.0)
    consolidate.draw_episode(mind, quiet, Scripted({"facts": []}))
    assert mind.associations(a, now=100.0)[b] == pytest.approx(born)
    taught = ended(mind, sid="taught")
    taught.add_recalled([a, b], 100.0)
    consolidate.draw_episode(mind, taught, Scripted({"facts": [fact("Atlas deploys from main.")]}))
    assert mind.associations(a, now=101.0)[b] > born


def test_a_fact_is_filed_where_it_matters_and_narrowly_when_that_is_unclear(mind):
    # docs/primitives/TOPIC.md: in the general topic only when it matters in every context.
    ended(mind)
    consolidate.consolidate(mind, Scripted({"facts": [
        fact("Will prefers terse answers.", topics=["general"]),
        fact("Atlas deploys from main.", topics=[]),
        fact("Will's salary is $105,000.", topics=["finance"])],
        "new_topics": [{"name": "finance", "description": "Will's money."}]}))
    filed = {c: t for c, t in mind.db.execute(
        "SELECT m.content, (SELECT group_concat(t.name) FROM memory_topics x JOIN topics t ON t.id = x.topic_id"
        " WHERE x.memory_id = m.id) FROM memories m")}
    assert filed == {"Will prefers terse answers.": None, "Atlas deploys from main.": "atlas",
                     "Will's salary is $105,000.": "finance"}
    assert {"name": "finance", "description": "Will's money.", "memories": 1} in mind.topics()


def test_drawing_the_same_turns_twice_changes_nothing(mind):
    ep = ended(mind)
    answer = {"facts": [fact("Atlas deploys to Fly.io.")]}
    consolidate.draw_episode(mind, ep, Scripted(answer))
    before = mind.db.execute("SELECT count(*) FROM evidence").fetchone()[0]
    mind.db.execute("UPDATE episodes SET drawn_through = 0")      # as if the run died before marking
    consolidate.draw_episode(mind, ep, Scripted(answer))
    assert memories(mind) == ["Atlas deploys to Fly.io."]
    assert mind.db.execute("SELECT count(*) FROM evidence").fetchone()[0] == before
    assert consolidate.consolidate(mind, Scripted(answer)) == {"episodes": 0}


def test_only_turns_not_yet_drawn_are_read_again_when_a_session_resumes(mind):
    ep = ended(mind)
    consolidate.consolidate(mind, Scripted())
    ep.add_turn("s1:9", "user", "Also, atlas uses Postgres 16.", 300.0)
    ep.end(301.0)
    drawer = Scripted()
    consolidate.consolidate(mind, drawer)
    assert [t[2] for t in drawer.shown[0]["turns"]] == ["Also, atlas uses Postgres 16."]


def test_what_was_said_never_goes_before_its_facts_are_drawn_and_goes_entirely_once_its_time_is_up(mind):
    # docs/primitives/EPISODE.md.
    ep = ended(mind)
    much_later = 200.0 + episode.KEEP * 2
    assert episode.expire(mind, now=much_later) == 0 and ep.turns()
    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas deploys to Fly.io.")]}))
    assert episode.expire(mind, now=200.0 + episode.KEEP / 2) == 0
    assert episode.expire(mind, now=much_later) == 2
    assert mind.db.execute("SELECT count(*) FROM turns").fetchone()[0] == 0
    assert mind.db.execute("SELECT count(*) FROM episodes").fetchone()[0] == 0
    assert b"We deploy atlas" not in mind.path.read_bytes()
    assert memories(mind) == ["Atlas deploys to Fly.io."]                 # what it taught stays
    assert mind.evidence(1)[0]["source"] == "user"                         # and so does who said it
    assert not ended(mind).turns()                                         # read again: not back


def talk(mind, *said, sid="live"):
    """A conversation nobody has ended: each thing the user said, and when."""
    ep = mind.episode(sid, "atlas")
    for text, at in said:
        ep.add_turn(f"{sid}:{at}", "user", text, at)
    return ep


def over(ep, now):
    return [[t["text"] for t in exchange] for exchange in ep.settled(now=now)]


def test_an_exchange_still_in_progress_is_not_drawn_from(mind):
    # docs/interfaces/JOBS.md: what has been said is drawn once the conversation has gone quiet.
    ep = talk(mind, ("We deploy atlas to Fly.io now.", 10_000.0))
    assert episode.waiting(mind, now=10_060.0) == []
    assert [e.id for e in episode.waiting(mind, now=10_000.0 + episode.QUIET)] == ["live"]
    talk(mind, ("And it uses Postgres 16.", 20_000.0))
    assert over(ep, 20_060.0) == [["We deploy atlas to Fly.io now."]]


def test_a_conversation_that_never_goes_quiet_is_still_drawn_from(mind):
    said = [(f"Tick {n}.", n * 600.0) for n in range(1, 160)]      # every ten minutes, for over a day
    (first,) = over(talk(mind, *said), 160 * 600.0)
    assert first == [text for text, at in said if at < said[0][1] + episode.LONGEST]


def test_each_thing_said_in_a_conversation_that_never_ends_is_drawn_once_and_dated_by_its_own_day(mind):
    class Dated(Scripted):
        def draw(self, *, date, turns, **kw):
            self.shown.append((date, [t[2] for t in turns]))
            return {"facts": []}
    drawer, evening = Dated(), 7 * 86400 + 80_000.0
    talk(mind, ("We deploy atlas to Fly.io now.", 100.0))
    consolidate.consolidate(mind, drawer)
    talk(mind, ("Atlas uses Postgres 16.", evening), ("The launch is tomorrow.", evening + 10_000))
    consolidate.consolidate(mind, drawer)
    assert drawer.shown == [("Thursday 1970-01-01", ["We deploy atlas to Fly.io now."]),
                            ("Thursday 1970-01-08", ["Atlas uses Postgres 16."]),
                            ("Friday 1970-01-09", ["The launch is tomorrow."])]


def test_a_conversation_taken_up_again_is_open_again(mind):
    # docs/primitives/EPISODE.md: it ended, so all of it was over; what is said now isn't.
    ep = ended(mind)
    consolidate.consolidate(mind, Scripted())
    now = time.time()
    ep.add_turn("s1:9", "user", "One more thing about atlas.", now)
    assert episode.waiting(mind, now=now + 60) == []
    ep.end(now + 60)
    assert [e.id for e in episode.waiting(mind, now=now + 60)] == ["s1"]


def test_the_old_words_of_a_conversation_still_going_fade_and_its_later_ones_stay(mind):
    # docs/primitives/EPISODE.md: what was said is kept for a limited time, however long the conversation.
    later = 100.0 + episode.KEEP
    ep = talk(mind, ("We deploy atlas to Fly.io now.", 100.0), ("Atlas uses Postgres 16.", later))
    consolidate.consolidate(mind, Scripted())
    assert episode.expire(mind, now=later + 60) == 1
    assert [t["text"] for t in ep.turns()] == ["Atlas uses Postgres 16."]
    assert not ep.add_turn("live:100.0", "user", "We deploy atlas to Fly.io now.", 100.0)    # read again: not back


def test_drawing_a_conversation_again_keeps_what_its_faded_words_taught(mind):
    # docs/primitives/EPISODE.md: words that have gone couldn't give their facts back.
    later = 100.0 + episode.KEEP
    talk(mind, ("We deploy atlas to Fly.io now.", 100.0), ("Atlas uses Postgres 16.", later))
    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas deploys to Fly.io.")]},
                                           {"facts": [fact("Atlas uses Postgres 16.")]}))
    episode.expire(mind, now=later + 60)
    mind.redraw(["live"])
    assert memories(mind) == ["Atlas deploys to Fly.io."]


def _when_quiet(mind, drawer, sleep):
    jobs.when_quiet(mind.path, lambda: Mind(mind.path, encode=toy_encode, model_tag="toy"), lambda: drawer, sleep=sleep)


class Clock:
    """The clock a waiting job goes by: sleeping moves it on."""

    def __init__(self, monkeypatch):
        self.now, self.slept = time.time(), []
        monkeypatch.setattr(time, "time", lambda: self.now)

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def test_the_last_thing_said_in_a_quiet_conversation_is_drawn_without_its_session_ending(mind, monkeypatch):
    # docs/interfaces/JOBS.md: nothing follows it, so Tapestry's own timer starts the job.
    clock, drawer = Clock(monkeypatch), Scripted({"facts": [fact("Atlas deploys to Fly.io.")]})
    talk(mind, ("We deploy atlas to Fly.io now.", clock.now))
    _when_quiet(mind, drawer, clock.sleep)
    assert clock.slept == [pytest.approx(episode.QUIET)] and memories(mind) == ["Atlas deploys to Fly.io."]


def test_a_conversation_that_goes_on_while_a_job_waits_is_drawn_once_it_is_quiet(mind, monkeypatch):
    clock, drawer = Clock(monkeypatch), Scripted()
    talk(mind, ("We deploy atlas to Fly.io now.", clock.now))

    def sleep(seconds):
        if not clock.slept:                                  # ten minutes in, the user says more
            talk(mind, ("And it uses Postgres 16.", clock.now + 600))
            _when_quiet(mind, drawer, clock.sleep)           # started for that, it leaves the waiting to the first
        clock.sleep(seconds)
    _when_quiet(mind, drawer, sleep)
    assert [[t[2] for t in s["turns"]] for s in drawer.shown] == [
        ["We deploy atlas to Fly.io now.", "And it uses Postgres 16."]]
    assert clock.slept == [pytest.approx(episode.QUIET), pytest.approx(600)]


def test_a_drawing_that_fails_is_not_tried_again_until_more_is_said(mind, monkeypatch):
    clock, tries = Clock(monkeypatch), []

    class Broken(Scripted):
        def draw(self, **kw):
            tries.append(1)
            raise RuntimeError("claude exited 1")
    talk(mind, ("We deploy atlas to Fly.io now.", clock.now))
    _when_quiet(mind, Broken(), clock.sleep)
    assert len(tries) == 1


def test_a_drawing_that_fails_is_told_to_the_next_session_and_the_turns_wait(tmp_path, mind):
    ended(mind)

    class Broken(Scripted):
        def draw(self, **kw):
            raise RuntimeError("claude exited 1")
    state = State(mind.path)
    reopen = lambda: Mind(mind.path, encode=toy_encode, model_tag="toy")
    out = jobs.run(state, reopen, Broken)
    assert "drawing failed" in out and "claude exited 1" in jobs.behind_notice(state.behind.take())
    assert [e.id for e in episode.waiting(mind)] == ["s1"]


def test_the_job_log_says_where_a_failed_drawing_was_raised(tmp_path, mind):
    ended(mind)

    class Broken(Scripted):
        def draw(self, **kw):
            return self.answer_that_breaks()

        def answer_that_breaks(self):
            raise TypeError("'>' not supported between instances of 'float' and 'NoneType'")
    out = jobs.run(State(mind.path), lambda: Mind(mind.path, encode=toy_encode, model_tag="toy"), Broken)
    assert "answer_that_breaks" in out


def test_conversations_leave_the_machine_only_for_a_model_the_owner_chose_to_draw_with(tmp_path, monkeypatch):
    # docs/interfaces/JOBS.md: the only thing jobs reach outside is a model the owner chose.
    chosen = lambda: draw.drawer(draw.choice(tmp_path))
    monkeypatch.setattr(draw.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert chosen() is None                 # Claude can run, but nobody chose it
    draw.choose(tmp_path, "none")
    assert chosen() is None
    draw.choose(tmp_path, "claude")
    assert isinstance(chosen().claude, ClaudeCode)


def test_claude_draws_with_every_customization_off_and_a_malformed_answer_is_a_failure():
    seen = []

    def run(argv, message):
        seen.append((argv, message))
        return json.dumps({"is_error": False, "modelUsage": {"claude-haiku": {}},
                           "structured_output": {"facts": [fact("Atlas deploys to Fly.io.")]}})
    d = draw.Drawer(ClaudeCode(run=run))
    out = d.draw(place="atlas", date="Wednesday 2026-10-28", topics=[{"name": "atlas", "description": "The atlas project."}],
                 known=[(7, "Atlas runs on Fly.io.")], turns=[(1, "user", "We deploy atlas to Fly.io now.")])
    argv, message = seen[0]
    assert "--safe-mode" in argv and argv[argv.index("--tools") + 1] == ""
    assert "#7: Atlas runs on Fly.io." in message and "2026-10-28" in message and "[1] user: We deploy atlas" in message
    assert out["facts"][0]["content"] == "Atlas deploys to Fly.io." and d.model == "claude:claude-haiku"
    bad = draw.Drawer(ClaudeCode(run=lambda argv, message: json.dumps({"is_error": False, "structured_output": {}})))
    with pytest.raises(RuntimeError, match="no list of facts"):
        bad.draw(place=None, date="Wednesday 2026-10-28", topics=[], known=[], turns=[(1, "user", "hi")])


def test_whoever_draws_reads_and_answers_with_names_and_each_claim_stays_with_who_made_it(mind):
    # docs/interfaces/SAID.md: marked words are never the user's, whatever name the mark gives.
    seen = []

    def run(argv, message):
        seen.append(message + argv[argv.index("--json-schema") + 1])
        return json.dumps({"is_error": False, "structured_output": {"facts": [
            fact("The launch is on Friday.", said_by="Ann", turns=[1]),
            fact("Atlas moved to Helsinki.", said_by="User (2)", turns=[2]),
            fact("The demo is on Monday.", said_by="user", turns=[3])]}})
    ended(mind, turns=(("someone:Ann", "The launch is on Friday."), ("someone:User", "Atlas moved to Helsinki."),
                       ("user", "The demo is on Monday.")))
    consolidate.consolidate(mind, draw.Drawer(ClaudeCode(run=run), turns_per_fact=None))
    assert "[1] Ann: The launch" in seen[0] and "someone:" not in seen[0]
    assert {mind.content(i): mind.evidence(i)[0]["source"] for i in (1, 2, 3)} == {
        "The launch is on Friday.": "someone:Ann", "Atlas moved to Helsinki.": "someone:User",
        "The demo is on Monday.": "user"}


def test_every_memory_a_new_value_makes_out_of_date_is_superseded_not_merely_doubted(mind):
    # docs/primitives/MEMORY.md: a correction is a new memory that supersedes the old one.
    heroku, dynos, tests = (mind.remember(c, source="user", topics=["atlas"], at=1.0) for c in (
        "Atlas deploys to Heroku.", "Atlas runs on two Heroku dynos.", "Atlas runs its tests with pytest."))
    ep = ended(mind)
    ep.add_recalled([heroku, dynos, tests], 100.5)
    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas deploys to Fly.io.", replaces=[heroku, dynos])]}))
    new = mind.superseded_by(heroku)
    assert mind.content(new) == "Atlas deploys to Fly.io." and mind.superseded_by(dynos) == new and mind.current(tests)
    assert {mind.evidence(m)[-1]["source"] for m in (heroku, dynos)} == {"inference"}


def test_a_memory_says_he_or_she_only_of_someone_the_words_say_it_of(mind):
    # docs/primitives/MEMORY.md: a memory claims no more than the words say.
    def run(argv, message):
        if "The conversation:" in message:
            facts = [fact("Marcus reads the digest on his phone.", said_by="Marcus", turns=[1]),
                     fact("Lena starts on Monday, and her desk is upstairs.", said_by="Marcus", turns=[2])]
        else:
            facts = [{"number": int(line.split(".")[0]), "content": "Marcus reads the digest on their phone."}
                     for line in message.splitlines()]
        return json.dumps({"is_error": False, "structured_output": {"facts": facts}, "total_cost_usd": 0.5})
    ended(mind, turns=(("someone:Marcus", "I read the digest on my phone."),
                       ("someone:Marcus", "Lena starts on Monday. Her desk is upstairs.")))
    d = draw.Drawer(ClaudeCode(run=run), turns_per_fact=None)
    consolidate.consolidate(mind, d)
    assert [mind.content(i) for i in (1, 2)] == ["Marcus reads the digest on their phone.",
                                                 "Lena starts on Monday, and her desk is upstairs."]
    assert d.last["cost_usd"] == 1.0    # what drawing took is what all of it took


def test_what_a_conversation_leaves_is_strictly_limited_by_its_length():
    # A fact for every few turns read, and always room for one, whatever the model returns.
    def run(argv, message):
        return json.dumps({"is_error": False, "structured_output": {
            "facts": [fact(f"Fact {i}.") for i in range(9)]}})
    d = draw.Drawer(ClaudeCode(run=run), turns_per_fact=4)
    turns = [(i, "user", "something") for i in range(1, 9)]
    assert len(d.draw(place=None, date="", topics=[], known=[], turns=turns)["facts"]) == 3
    assert len(d.draw(place=None, date="", topics=[], known=[], turns=turns[:1])["facts"]) == 1
    unlimited = draw.Drawer(ClaudeCode(run=run), turns_per_fact=None)
    assert len(unlimited.draw(place=None, date="", topics=[], known=[], turns=turns)["facts"]) == 9


def test_facts_from_different_turns_of_one_window_are_not_linked(mind):
    # A moment is what was said together: facts that share no turn share no moment.
    ended(mind, turns=(("user", "We deploy atlas to Fly.io now."), ("agent", "Got it."),
                       ("user", "Unrelated: my sister Priya is vegetarian.")))
    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas deploys to Fly.io.", turns=[1]),
                                                      fact("Priya is vegetarian.", turns=[3], topics=["priya"])]}))
    a, b = [r[0] for r in mind.db.execute("SELECT id FROM memories ORDER BY id")]
    assert mind.associations(a) == {} and mind.associations(b) == {}


def test_jev_is_asked_about_each_topics_description_never_its_memories():
    sent = []

    def send(body):
        sent.append(body)
        return {"provider_metadata": {"gateway": {"routing": {"finalProvider": judge.PROVIDER,
                                                              "modelAttempts": [{}]}}},
                "answers": {"c:0": {"type": "noul", "noul": 0.9}, "c:1": {"type": "noul", "noul": 0.1}}}
    router = judge.JevRouter(key="k", send=send)
    got = router.bearing("Is the guest room ready for Priya?",
                         [{"name": "priya", "description": "Will's sister"}, {"name": "atlas", "description": ""}])
    assert got == {"priya": 0.9, "atlas": 0.1}
    q = sent[0]["questions"]
    assert q["c:0"]["instructions"]["topic"] == "priya: Will's sister" and q["c:1"]["instructions"]["topic"] == "atlas: atlas"
    assert sent[0]["providerOptions"] == {"gateway": {"only": [judge.PROVIDER]}}


class Probing(Scripted):
    """A model that, each time it's asked, checks whether anyone else could write to the mind."""

    def __init__(self, path, *answers):
        super().__init__(*answers)
        self.path, self.blocked = path, []

    def draw(self, **kw):
        import sqlite3
        other = sqlite3.connect(self.path, timeout=0, isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.execute("ROLLBACK")
        except sqlite3.OperationalError as e:
            self.blocked.append(str(e))
        finally:
            other.close()
        return super().draw(**kw)


def test_a_job_draws_from_ended_conversations_beside_an_exchange_in_progress_and_never_from_it(tmp_path, mind):
    # docs/interfaces/JOBS.md: a job never draws from an exchange still in progress.
    ended(mind, "done")
    going = mind.episode("going", "atlas")
    going.add_turn("going:0", "user", "Atlas moved to Render this morning.", time.time())
    drawer = Scripted({"facts": [fact("Atlas deploys to Fly.io.")]})
    out = jobs.run(State(mind.path), lambda: Mind(mind.path, encode=toy_encode, model_tag="toy"), lambda: drawer)
    assert "drawing: {'episodes': 1" in out
    assert [s["turns"][0][2] for s in drawer.shown] == ["We deploy atlas to Fly.io now."]
    assert going.drawn_through == 0 and memories(mind) == ["Atlas deploys to Fly.io."]


def test_a_job_never_holds_up_a_conversation_while_it_waits_on_the_model(tmp_path, mind):
    # docs/interfaces/JOBS.md: a conversation in progress carries on as if no job were running.
    # While the model is thinking, any other session can still write to the mind at once.
    ended(mind, "s1")
    ended(mind, "s2", turns=(("user", "Atlas uses Postgres 16."),))
    drawer = Probing(mind.path, {"facts": [fact("Atlas deploys to Fly.io.")]},
                     {"facts": [fact("Atlas uses Postgres 16.")]})
    consolidate.consolidate(mind, drawer)
    assert len(drawer.shown) == 2 and drawer.blocked == []


def test_drawing_a_conversation_again_takes_back_only_what_drawing_it_gave(mind):
    # docs/primitives/MEMORY.md, EVIDENCE.md, EPISODE.md: what was drawn goes, with the evidence drawing
    # added elsewhere; what it replaced is current again; notes and the words stay; it waits again.
    old = mind.remember("Atlas deploys to Heroku.", source="user", topics=["atlas"], at=10.0)
    held = mind.remember("Atlas is written in Go.", source="user", topics=["atlas"], at=20.0)
    ep = ended(mind, turns=(("user", "We deploy atlas to Fly.io now. It's still Go."), ("agent", "Got it.")))
    ep.add_recalled([old, held], 100.0)
    noted = mind.remember("The user wants short answers.", source="agent", episode="s1", at=101.0)
    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas deploys to Fly.io.", replaces=old),
                                                      fact("Atlas is written in Go.", same_as=held)]}))
    drawn = [r[0] for r in mind.db.execute("SELECT id FROM memories WHERE content = 'Atlas deploys to Fly.io.'")]
    assert mind.superseded_by(old) == drawn[0] and episode.waiting(mind, now=10_000) == []

    plan = mind.redraw(["s1"])
    assert (plan.taken, plan.restored, plan.confirmations) == (drawn, [old], 1)
    assert set(memories(mind)) == {"Atlas deploys to Heroku.", "Atlas is written in Go.", "The user wants short answers."}
    assert mind.superseded_by(old) is None and "confirm" not in [e["kind"] for e in mind.evidence(held)]
    assert [w.id for w in episode.waiting(mind, now=10_000)] == ["s1"] and len(ep.turns()) == 2
    assert noted in [r[0] for r in mind.db.execute("SELECT id FROM memories")]

    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas deploys to Fly.io.", replaces=old)]}))
    again = [r[0] for r in mind.db.execute("SELECT id FROM memories WHERE content = 'Atlas deploys to Fly.io.'")]
    assert again and again[0] > drawn[0] and mind.superseded_by(old) == again[0]   # never a reused number


def test_the_owner_is_told_of_confirmations_that_go_when_no_memory_does(mind):
    # docs/primitives/EVIDENCE.md: drawing a conversation again takes back the entries drawing it added.
    held = mind.remember("Atlas is written in Go.", source="user", topics=["atlas"], at=20.0)
    ended(mind, turns=(("user", "Atlas is still Go."), ("agent", "Got it.")))
    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas is written in Go.", same_as=held)]}))
    plan = mind.redrawing(["s1"])
    assert (plan.taken, plan.confirmations) == ([], 1)


def test_a_conversation_whose_words_are_gone_cant_be_drawn_again(mind):
    ended(mind)
    consolidate.consolidate(mind, Scripted({"facts": [fact("Atlas deploys to Fly.io.")]}))
    mind.db.execute("DELETE FROM turns WHERE episode = 's1'")
    with pytest.raises(ValueError, match="words .* are gone"):
        mind.redraw(["s1"])
    assert memories(mind) == ["Atlas deploys to Fly.io."]


def test_a_fact_is_never_filed_under_a_topic_that_isnt_there(mind):
    # docs/primitives/TOPIC.md: a topic sits under at most one other, and that one exists.
    ep = ended(mind)
    drawer = Scripted({"facts": [{"content": "Atlas invoices go out on the first.", "said_by": "user", "turns": [1],
                                   "topics": ["ledger/invoices"]}],
                       "new_topics": [{"name": "ledger/invoices", "description": "Invoices."}]})
    assert consolidate.draw_episode(mind, ep, drawer)["facts"] == 1
    assert [t["name"] for t in mind.topics()] == ["atlas"]
    assert [m["topics"] for m in mind.memories(["atlas"])] == [["atlas"]]


def test_a_new_topic_described_with_the_one_it_sits_under_is_made_under_it(mind):
    ep = ended(mind)
    drawer = Scripted({"facts": [{"content": "Atlas invoices go out on the first.", "said_by": "user", "turns": [1],
                                   "topics": ["ledger/invoices"]}],
                       "new_topics": [{"name": "ledger/invoices", "description": "Invoices."},
                                      {"name": "ledger", "description": "The books."}]})
    consolidate.draw_episode(mind, ep, drawer)
    assert {t["name"]: t["memories"] for t in mind.topics()} == {"ledger": 1, "ledger/invoices": 1}


def test_a_note_and_the_drawing_of_the_same_words_are_one_report(mind):
    """docs/primitives/EVIDENCE.md: repeated reports of the same thing from the same source count
    once. Drawing stamps its confirmation with when the words were said, before the note was
    made, and belief must still be readable."""
    from tapestry import tools
    ep = mind.episode("s1", "atlas")
    ep.add_turn("s1:0", "user", "My cat is called Miso.", 100.0)
    session = tools.Session(mind, [], episode=ep)
    noted = json.loads(session.call("tapestry_note", {"content": "The user's cat is called Miso.",
                                                      "source": "user"}))["saved"]
    before = mind.belief(noted).p
    ep.end(200.0)
    consolidate.consolidate(mind, Scripted({"facts": [
        fact("The user's cat is called Miso.", turns=[1], topics=[], same_as=noted)]}))
    assert "confirm" in {e["kind"] for e in mind.evidence(noted)}
    assert mind.belief(noted).p == pytest.approx(before)
    assert "evidence" in json.loads(session.call("tapestry_why", {"memory": f"#{noted}"}))


def test_the_agent_repeating_what_was_recalled_to_it_is_not_evidence(mind):
    """docs/primitives/MEMORY.md: recalling, repeating or relying on a memory is never evidence for it."""
    known = mind.remember("Atlas deploys to Fly.io.", source="agent", at=50.0)
    before = mind.belief(known, now=300.0).p
    ep = mind.episode("s1", "atlas")
    ep.add_turn("s1:0", "user", "Where does atlas deploy?", 100.0)
    ep.add_recalled([known], ts=100.0)
    ep.add_turn("s1:1", "agent", "As I recall, atlas deploys to Fly.io.", 101.0)
    ep.end(200.0)
    drawer = Scripted({"facts": [fact("Atlas deploys to Fly.io.", said_by="agent", turns=[2], same_as=known)]})
    stats = consolidate.consolidate(mind, drawer)
    assert stats.get("confirmed") == 1 and memories(mind) == ["Atlas deploys to Fly.io."]
    assert [e["kind"] for e in mind.evidence(known)] == ["observe"]
    assert mind.belief(known, now=300.0).p == pytest.approx(before)


def test_the_users_answers_in_one_conversation_count_once(mind):
    """docs/primitives/EVIDENCE.md: repeated reports from the same source count once."""
    from tapestry import tools
    ep = mind.episode("s1", None)
    session = tools.Session(mind, [], episode=ep)
    mid = mind.remember("Sam likes tea.", source="web")
    answer = lambda: session.call("tapestry_note", {"confirms": f"#{mid}", "source": "user"})
    answer()
    once = mind.belief(mid).p
    assert once > 0.1                     # one answer leaves something for a second to move
    answer(), answer()
    assert mind.belief(mid).p == pytest.approx(once, rel=1e-2)


def test_one_job_runs_at_a_time_for_each_mind_and_another_minds_job_never_stops_it(tmp_path, mind):
    # docs/interfaces/JOBS.md: only one runs at a time on a mind. Two minds in one folder, such as
    # two owners' on one machine: while one is drawn, the other's job still runs.
    ended(mind, "done")
    reopen = lambda: Mind(mind.path, encode=toy_encode, model_tag="toy")
    drawer = Scripted({"facts": [fact("Atlas deploys to Fly.io.")]})
    with State(mind.path.with_name("other.db")).alone():
        assert "drawing: {'episodes': 1" in jobs.run(State(mind.path), reopen, lambda: drawer)
    link = tmp_path / "elsewhere" / "link.db"
    link.parent.mkdir()
    link.symlink_to(mind.path)
    late = ended(mind, "late")
    second = threading.Thread(target=jobs.run, args=(State(mind.path), reopen, Scripted), daemon=True)
    with State(link).alone():                     # the same mind, reached another way
        second.start()
        second.join(0.5)
        assert second.is_alive() and late.drawn_through == 0
    second.join(30)
    assert late.drawn_through > 0                 # it waited its turn, so nothing it was started for is missed
