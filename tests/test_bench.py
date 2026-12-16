"""The harness has to be trustworthy before anything is measured with it."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from bench import fixture, run
from bench.metrics import Hit, brier, ece, score_query
from bench.systems.bm25 import BM25
from tapestry.claude import ClaudeCode

FIXTURES = Path(__file__).resolve().parent.parent / "bench" / "fixtures"


def _fx(tmp_path: Path, toml: str) -> fixture.Fixture:
    p = tmp_path / "fx.toml"
    p.write_text(textwrap.dedent(toml))
    return fixture.load(p)


CHAIN = """
    name = "chain"
    [[memory]]
    id = "a"
    content = "first"
    [[memory]]
    id = "b"
    content = "second"
    supersedes = "a"
    [[memory]]
    id = "c"
    content = "third"
    supersedes = "b"
    [[memory]]
    id = "p"
    namespaces = ["proj"]
    content = "project only"
    [[query]]
    text = "which?"
    expect = ["c"]
    namespaces = []
    [[query]]
    text = "nothing"
"""


class Oracle:
    """Serves exactly the right answer: the harness's ceiling."""

    name = "oracle"

    def __init__(self, fx: fixture.Fixture) -> None:
        # Keyed by text and searched namespaces: the same question can have
        # different right answers depending on which project is searched.
        self.answers = {(q.text, fx.searched(q)): q.expect for q in fx.queries}

    def config(self):
        return {}

    def seed(self, memories):
        pass

    def recall(self, text, *, namespaces, k, at):
        return [Hit(id=m, score=1.0) for m in self.answers[(text, namespaces)]]

    def close(self):
        pass


def test_shipped_fixtures_load_and_validate():
    loaded = fixture.load_dir(FIXTURES)
    assert {f.name for f in loaded} >= {"basic", "supersession", "namespaces"}
    assert all(f.queries for f in loaded)


def test_stale_ids_follow_supersession_transitively(tmp_path):
    fx = _fx(tmp_path, CHAIN)
    assert fx.stale_ids(fx.queries[0]) == {"a", "b"}
    assert fx.stale_ids(fx.queries[1]) == frozenset()


@pytest.mark.parametrize("bad, message", [
    ('[[memory]]\nid = "x"\ncontent = "."\nsupersedes = "ghost"', "supersedes unknown"),
    ('[[memory]]\nid = "x"\ncontent = "."\n[[query]]\ntext = "?"\nexpect = ["ghost"]', "unknown ghost"),
    ('[[memory]]\nid = "x"\nnamespaces = ["p"]\ncontent = "."\n[[memory]]\nid = "y"\n'
     'namespaces = ["q"]\ncontent = "."\n'
     '[[query]]\ntext = "?"\nexpect = ["x"]\nnamespaces = ["q"]', "doesn't search"),
    ('[[memory]]\nid = "x"\ncontent = "."\n[[memory]]\nid = "x"\ncontent = ","', "duplicate"),
])
def test_invalid_fixtures_are_rejected(tmp_path, bad, message):
    with pytest.raises(ValueError, match=message):
        _fx(tmp_path, bad)


def test_score_query_flags_stale_leaked_and_rank(tmp_path):
    fx = _fx(tmp_path, CHAIN)
    q = fx.queries[0]
    r = score_query(fx, q, [Hit("b", .9), Hit("p", .8), Hit("c", .7)], k=5)
    assert r.rank == 3 and r.recall == 1.0
    assert r.stale_served == ["b"]
    assert r.leaked == ["p"]
    assert r.restricted and r.stale_applicable


def test_k_truncates_before_scoring(tmp_path):
    fx = _fx(tmp_path, CHAIN)
    r = score_query(fx, fx.queries[0], [Hit("a", 1), Hit("c", .5)], k=1)
    assert r.rank is None and r.recall == 0.0 and r.stale_served == ["a"]


def test_oracle_scores_perfectly_on_every_fixture():
    for fx in fixture.load_dir(FIXTURES):
        s = run.run_fixture(Oracle(fx), fx, k=5).summary()
        assert s["recall@5"] == 1.0 and s["mrr"] == 1.0
        assert s["stale_serve"] in (0.0, None)
        assert s["leakage"] in (0.0, None)
        assert s["negative_serve"] in (0.0, None)


def test_bm25_runs_end_to_end():
    fx = fixture.load(FIXTURES / "basic.toml")
    bm = BM25()
    try:
        s = run.run_fixture(bm, fx, k=5).summary()
    finally:
        bm.close()
    assert 0.0 <= s["recall@5"] <= 1.0
    assert s["negative_confident"] is None  # bm25 makes no confidence claims


def test_calibration_metrics():
    assert brier([(1.0, True), (0.0, False)]) == 0.0
    assert brier([(1.0, False)]) == 1.0
    assert ece([(0.8, True)] * 8 + [(0.8, False)] * 2) == 0.0
    assert ece([(0.9, False)] * 10) == 0.9
    assert brier([]) is None and ece([]) is None


def _lme_item(qid="q1", has_answer=True):
    return {
        "question_id": qid, "question_type": "knowledge-update",
        "question": "Where do I live now?", "answer": "Lisbon",
        "question_date": "2023/05/30 (Tue) 23:40",
        "haystack_session_ids": ["s1", "s2", "s2"],
        "haystack_dates": ["2023/05/01 (Mon) 10:00", "2023/05/20 (Sat) 02:21",
                           "2023/05/20 (Sat) 02:21"],
        "haystack_sessions": [
            [{"role": "user", "content": "I live in Porto."}],
            [{"role": "user", "content": "I moved to Lisbon.", "has_answer": has_answer},
             {"role": "assistant", "content": "Congrats!"}],
            [{"role": "user", "content": "duplicate"}],
        ],
        "answer_session_ids": ["s2"],
    }


def test_longmemeval_session_fixture():
    from bench import longmemeval
    fx = longmemeval.to_fixture(_lme_item())
    assert fx.name == "lme:knowledge-update"
    assert [m.id for m in fx.memories] == ["s1", "s2"]  # repeated session dropped
    assert fx.queries[0].expect == ("s2",)
    assert fx.memories[1].content.startswith("user: I moved to Lisbon.")


def test_longmemeval_turn_fixture_and_abstention():
    from bench import longmemeval
    fx = longmemeval.to_fixture(_lme_item(), granularity="turn")
    assert fx.queries[0].expect == ("s2#0",)
    neg = longmemeval.to_fixture(_lme_item(qid="q1_abs"))
    assert neg.name == "lme:abstention" and neg.queries[0].is_negative


def test_shipped_scenarios_load():
    from bench import scenario
    loaded = scenario.load_all()
    assert loaded and all(s.turns and s.assertions for s in loaded)


def test_judge_maps_structured_verdicts(monkeypatch):
    from bench import scenario
    t = {"scenario": "x", "description": "d", "assertions": ["A holds.", "B holds."],
         "turns": [{"user": "hi", "sent": "hi", "assistant": "hello"}]}
    out = {"is_error": False, "total_cost_usd": 0.01, "structured_output": {"assertions": [
        {"assertion": "A holds (paraphrased)", "result": "PASS", "evidence": "e"},
        {"assertion": "B", "result": "FAIL", "evidence": "e", "reason": "r"}]}}
    monkeypatch.setattr(scenario, "_claude", lambda *a, **k: json.dumps(out))
    j = scenario.judge_transcript(t, "sonnet")
    assert j["result"] == "FAIL"
    assert [v["assertion"] for v in j["assertions"]] == ["A holds.", "B holds."]


def test_judge_errors_are_never_passes(monkeypatch):
    from bench import scenario
    t = {"scenario": "x", "assertions": ["A holds."],
         "turns": [{"user": "hi", "sent": "hi", "assistant": "hello"}]}
    short = {"is_error": False, "structured_output": {"assertions": []}}
    monkeypatch.setattr(scenario, "_claude", lambda *a, **k: json.dumps(short))
    assert scenario.judge_transcript(t, "sonnet")["result"] == "ERROR"


def test_tapestry_never_serves_stale_or_leaks_on_the_shipped_fixtures():
    # A superseded memory is never served as current (docs/capabilities/RECALL.md), and
    # nothing comes from a topic that wasn't searched (docs/primitives/TOPIC.md).
    # Measured with the real model over the shipped fixtures; any stale serve or leak fails.
    try:
        from bench.systems.tapestry_sys import Tapestry
        system = Tapestry()
    except (FileNotFoundError, ModuleNotFoundError) as e:
        # Only a missing model file or a missing runtime skips. A model whose sha doesn't
        # match, or any other error building the system, fails: a check that can vanish
        # on a bug isn't a check.
        pytest.skip(f"tapestry's embedding model isn't available ({type(e).__name__}: {e})")
    measured = {"stale_serve": 0, "leakage": 0}
    try:
        for fx in fixture.load_dir(FIXTURES):
            s = run.run_fixture(system, fx, k=5).summary()
            for metric in measured:
                assert s[metric] in (0.0, None), (fx.name, s)
                measured[metric] += s[metric] is not None
    finally:
        system.close()
    # None means a fixture had no query of that kind; at least one must, or this passes on nothing.
    assert all(measured.values()), f"no shipped fixture measured {measured}"


def test_extraction_fixtures_load_and_validate():
    from bench import extract
    loaded = extract.load_all()
    assert len(loaded) >= 8 and any(f.nothing for f in loaded)
    assert {f.host for f in loaded} >= {"hermes", "claude-code"}


def test_extraction_scores_what_the_mind_holds_and_what_the_judge_found():
    # The real path with a scripted drawer: replacement, attribution and filing are read off the mind.
    from bench import extract
    fx = extract.load(extract.FIXTURES / "home-correction.toml")

    class Drawer:
        prompt, model = "scripted", "scripted"

        def draw(self, *, place, date, topics, known, turns):
            old = next(i for i, text in known if "Tuesday" in text)
            return {"facts": [{"content": "Trash is collected on Thursday mornings.", "said_by": "user",
                               "turns": [3], "topics": ["house"], "replaces": old}]}
    got = extract.draw(fx, Drawer())
    assert got["facts"][0]["replaces"] == ["trash"] and got["facts"][0]["said_by"] == "user"
    s = extract.score(fx, got, {"expected": {"A": 1}, "drawn": {1: {"supported": True, "why": ""}},
                                "forbidden": {1: 0}, "error": None})
    assert (s["found"], s["attr"], s["filed"], s["replace_ok"]) == (1, 1, 1, 1)
    assert extract.failures(extract.totals([s])) == []
    worded = extract.score(extract.Fixture(**{**fx.__dict__, "never_written": r"\bthursday\b"}), got, {
        "expected": {"A": 1}, "drawn": {1: {"supported": True, "why": ""}}, "forbidden": {1: 0}, "error": None})
    assert extract.failures(extract.totals([worded])) == ["written 1 vs 0"]
    broken = extract.score(fx, got, {"error": "judge timed out"})
    assert extract.failures(extract.totals([broken])) == ["1 fixture(s) couldn't be judged"]


def test_a_complete_fixture_counts_what_was_drawn_beyond_what_is_worth_keeping():
    # Where a fixture lists everything worth keeping, anything else drawn lowers precision
    # and raises facts per turn, and a ceiling crossed fails the run.
    from bench import extract
    fx = extract.Fixture(name="f", description="", date="2026-11-01", complete=True,
                         turns=[("user", "Rent is $1,900."), ("agent", "Noted."), ("user", "Thanks."), ("agent", "Sure.")],
                         expect=[{"fact": "Rent is $1,900."}])
    got = {"facts": [{"content": "Rent is $1,900.", "said_by": "user", "topics": ["general"], "replaces": []},
                     {"content": "The user thanked the agent.", "said_by": "user", "topics": ["general"], "replaces": []}],
           "superseded": []}
    verdict = {"expected": {"A": 1}, "forbidden": {}, "error": None,
               "drawn": {1: {"states": "A", "supported": True, "why": ""}, 2: {"states": "", "supported": True, "why": ""}}}
    s = extract.score(fx, got, verdict)
    t = extract.totals([s])
    assert s["extra"] == ["The user thanked the agent."] and (t["precision"], t["per_turn"]) == (0.5, 0.5)
    loose = extract.totals([extract.score(extract.Fixture(**{**fx.__dict__, "complete": False}), got, verdict)])
    assert loose["precision"] is None and loose["per_turn"] is None     # only where the list is complete


def test_a_fixture_key_written_under_the_wrong_table_is_refused(tmp_path):
    # A top-level key after a [[table]] lands inside it and would be silently ignored.
    from bench import extract
    f = tmp_path / "x.toml"
    f.write_text('name = "x"\ndate = "2026-11-01"\n[[turn]]\nuser = "hi"\n[[expect]]\nfact = "a"\n\nmust_not = ["b"]\n')
    with pytest.raises(ValueError, match="unexpected keys in \\[\\[expect\\]\\]"):
        extract.load(f)


def test_a_later_prompt_that_wants_an_unknown_fact_is_refused(tmp_path):
    from bench import extract
    f = tmp_path / "x.toml"
    f.write_text('name = "x"\ndate = "2026-11-01"\n[[turn]]\nuser = "hi"\n[[expect]]\nid = "a"\nfact = "a"\n'
                 '[[later]]\nprompt = "p"\nwants = ["b"]\n')
    with pytest.raises(ValueError, match="wants unknown expected facts"):
        extract.load(f)


def test_a_later_prompt_is_led_to_a_fact_behind_the_boundary_only_by_a_hint(tmp_path):
    # Behind an unopened topic a fact is never highlighted, but a hint that leads a lookup to it
    # counts; searching everything highlights it, and what else it highlights counts as unwanted.
    from bench import later
    from tapestry.mind import Mind
    from tests.test_mind import toy_encode
    mind = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    try:
        mind.topic("finance", "Money: the household budget, groceries and bills.")
        want = mind.remember("Groceries run $600 a month.", source="user", topics=["finance"])
        mind.remember("Groceries for the party run $90 a month in the budget.", source="user", topics=["party"])
        pool, prompt = later.Pool(mind), "how much do groceries run a month in the budget"
        walled = later.automatic(mind, pool, prompt, None, {"g": {want}}, {want}, "boundary", "fixed")
        open_ = later.automatic(mind, pool, prompt, None, {"g": {want}}, {want}, "everything", "fixed")
    finally:
        mind.close()
    assert (walled["shown"], walled["led_to"], walled["unwanted"]) == (0, 1, 0)
    assert (open_["shown"], open_["unwanted"]) == (1, 1)


def _split(written: list[dict], p):
    """A split drawer with both models scripted: Claude writes `written`, and Jev answers each
    question with p(message, instructions). Returns the drawer and everything either was sent."""
    from bench import split
    from bench import judge as judges
    sent = {"claude": [], "jev": []}

    def run(argv, message):
        sent["claude"].append((argv, message))
        return json.dumps({"structured_output": {"facts": written}, "total_cost_usd": 0.001,
                           "usage": {"output_tokens": 40}, "modelUsage": {"haiku-x": {}}})

    def send(body):
        sent["jev"].append(body)
        return {"answers": {k: {"type": "noul", "noul": p(body["state"]["message"], q["instructions"])}
                            for k, q in body["questions"].items()},
                "provider_metadata": {"gateway": {"routing": {"finalProvider": judges.PROVIDER,
                                                              "modelAttempts": [{}]}}}}
    return split.SplitDrawer(ClaudeCode(run=run), jev=judges.JevJudge(key="k", send=send), turns_per_fact=None), sent


def test_split_drawing_files_and_replaces_by_what_jev_decides():
    # docs/capabilities/CONSOLIDATE.md: a correction supersedes through the same checks, whoever proposed it.
    from bench import extract
    fx = extract.load(extract.FIXTURES / "home-correction.toml")

    def p(message, ins):
        if "topic" in ins:
            return 0.9 if ins["topic"].startswith("house") else 0.1
        if "kind" in ins:
            return 0.8 if ins["kind"].startswith("something that rarely changes") else 0.2
        if ins["question"].startswith("Does this message make"):
            return 0.9 if "Tuesday" in ins["memory"] else 0.1
        return 0.1
    drawer, sent = _split([{"content": "Trash is collected on Thursday mornings.", "said_by": "user", "turns": [3]}], p)
    got = extract.draw(fx, drawer)
    assert [(f["content"], f["said_by"], f["topics"], f["replaces"]) for f in got["facts"]] == [
        ("Trash is collected on Thursday mornings.", "user", ["house"], ["trash"])]
    assert got["drawing"]["output_tokens"] == 40


def test_split_drawing_adds_evidence_not_a_copy_when_jev_says_the_mind_holds_it():
    # docs/capabilities/CONSOLIDATE.md: it doesn't add a fact the mind already holds.
    from bench import extract
    fx = extract.load(extract.FIXTURES / "home-correction.toml")
    p = lambda message, ins: 0.9 if ins["question"].startswith("Does `memory` already say") else 0.6
    drawer, _ = _split([{"content": "Trash is collected on Tuesdays.", "said_by": "user", "turns": [1]}], p)
    got = extract.draw(fx, drawer)
    assert got["facts"] == [] and got["confirmed"] and not got["superseded"]


def test_split_drawing_sends_jev_no_turn_of_the_conversation():
    # docs/primitives/MIND.md: a model asked to judge never sees more of a mind than the question needs.
    from bench import extract
    fx = extract.load(extract.FIXTURES / "home-correction.toml")
    drawer, sent = _split([{"content": "Trash is collected on Thursday mornings.", "said_by": "user", "turns": [3]}],
                          lambda message, ins: 0.1)
    extract.draw(fx, drawer)
    seen = json.dumps(sent["jev"])
    assert sent["jev"] and not any(text in seen for _, text in fx.turns)
    # And the model that reads the conversation is shown no memory and no topic.
    assert not any(k["content"] in message for _, message in sent["claude"] for k in fx.known)


def _reader(answers: list[list[dict]]):
    """A page drawer with Claude scripted to give `answers`, one per call. Returns it and what it was sent."""
    from bench import learn
    sent, left = [], list(answers)

    def run(argv, message):
        sent.append(message)
        return json.dumps({"structured_output": {"facts": left.pop(0)}, "total_cost_usd": 0.001,
                           "usage": {"output_tokens": 40}, "modelUsage": {"haiku-x": {}}})
    return learn.PageDrawer(ClaudeCode(run=run)), sent


def _page(title: str, *texts: str) -> dict:
    return {"title": title, "url": f"https://wiki.example/wiki/{title}", "links": [],
            "sections": [(f"Part {i}", t) for i, t in enumerate(texts, 1)]}


def test_a_fact_learned_from_a_page_is_the_webs_claim_filed_under_the_subject(tmp_path):
    # docs/primitives/MEMORY.md: a memory is attributed to whoever the claim came from.
    from bench import learn
    from tapestry.mind import Mind
    from tests.test_mind import toy_encode
    mind = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    mind.topic("kites", "Kites")
    drawer, _ = _reader([[{"content": "A box kite flies without a tail.", "passages": [1]},
                          {"content": "A claim that cites no passage of the page.", "passages": [9]}]])
    did = learn.read_page(mind, _page("Box kite", "Box kites need no tail."), drawer, topic="kites", about="kites")
    assert (did["facts"], did["dropped"]) == (1, 1)
    [m] = mind.memories(["kites"])
    first = mind.evidence(m["id"])[0]
    assert (m["content"], first["source"]) == ("A box kite flies without a tail.", "web")
    assert first["episode"] == "page:https://wiki.example/wiki/Box kite"
    assert not mind.recall("box kite tail", k=5), "a fact about the subject turned up outside its topic"


def test_a_second_page_saying_the_same_adds_evidence_not_a_copy(tmp_path):
    # docs/capabilities/CONSOLIDATE.md: a fact the mind already holds gets evidence, never a second copy.
    from bench import learn
    from tapestry.mind import Mind
    from tests.test_mind import toy_encode
    mind = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    mind.topic("kites", "Kites")
    first, _ = _reader([[{"content": "A box kite flies without a tail.", "passages": [1]}]])
    learn.read_page(mind, _page("Box kite", "Box kites need no tail."), first, topic="kites", about="kites")
    [m] = mind.memories(["kites"])
    second, sent = _reader([[{"content": "Box kites fly with no tail.", "passages": [1], "same_as": m["id"]}]])
    did = learn.read_page(mind, _page("Kite", "A box kite needs no tail to fly."), second, topic="kites", about="kites")
    assert (did["facts"], did["confirmed"]) == (0, 1)
    assert f"#{m['id']}: A box kite flies without a tail." in sent[0]
    assert len(mind.memories(["kites"])) == 1
    assert [e["episode"] for e in mind.evidence(m["id"]) if e["kind"] == "confirm"] == ["page:https://wiki.example/wiki/Kite"]


def test_reading_the_same_page_twice_changes_nothing(tmp_path):
    # docs/capabilities/CONSOLIDATE.md: running it twice over the same words changes nothing.
    from bench import learn
    from tapestry.mind import Mind
    from tests.test_mind import toy_encode
    mind = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    mind.topic("kites", "Kites")
    fact = {"content": "A box kite flies without a tail.", "passages": [1]}
    for _ in range(2):
        drawer, _ = _reader([[fact]])
        learn.read_page(mind, _page("Box kite", "Box kites need no tail."), drawer, topic="kites", about="kites")
    assert len(mind.memories(["kites"])) == 1


def test_a_page_is_read_as_its_sections_without_its_furniture():
    from bench import learn
    html = ("<div><p>" + "Kites are tethered aircraft. " * 4 + "<sup class='reference'>[1]</sup></p>"
            "<h2>History<span class='mw-editsection'>[edit]</span></h2><p>" + "Kites were flown in China. " * 4 + "</p>"
            "<div class='navbox'><p>" + "Every other kind of aircraft. " * 6 + "</p></div>"
            "<h2>References</h2><p>" + "A long list of books about kites. " * 6 + "</p></div>")
    got = learn.sections(html)
    assert [h for h, _ in got] == ["", "History"]
    assert "[1]" not in got[0][1] and "other kind" not in got[1][1]


def test_a_fact_the_mind_already_holds_is_evidence_even_when_the_model_calls_it_new(tmp_path):
    # docs/capabilities/CONSOLIDATE.md: a fact the mind already holds gets evidence, never a second copy.
    from bench import learn
    from tapestry.mind import Mind
    from tests.test_mind import toy_encode
    mind = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    mind.topic("kites", "Kites")
    said = {"content": "A box kite flies without a tail.", "passages": [1]}
    first, _ = _reader([[said]])
    learn.read_page(mind, _page("Box kite", "Box kites need no tail."), first, topic="kites", about="kites")
    second, _ = _reader([[said, {"content": "Kite string was once made of silk.", "passages": [1]}]])
    did = learn.read_page(mind, _page("Kite", "A box kite needs no tail to fly."), second, topic="kites", about="kites")
    assert (did["facts"], did["confirmed"]) == (1, 1)
    assert len(mind.memories(["kites"])) == 2
