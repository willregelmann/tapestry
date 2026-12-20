"""Whether the benchmark of asking which memories went out of date (bench.replacing) counts what it says."""

from __future__ import annotations

import json

import pytest

from bench import extract, replacing as r
from tapestry import draw as drawing
from tapestry.claude import ClaudeCode
from tests.test_moments import encode


def fixture(**more):
    return extract.Fixture(**{"name": "c", "description": "", "date": "2026-10-01",
                              "turns": [("user", "Pickup is Thursdays now."), ("agent", "Noted.")],
                              "known": [{"id": "day", "content": "Pickup is on Tuesdays."}, {"id": "bins", "content": "There are two bins."}],
                              "recalled": ["day", "bins"]} | more)


class Drawer:
    model, prompt, last = "fake", "fake", {"cost_usd": 0.1}

    def __init__(self, by="user", replaces=None):
        self.by, self.replaces = by, replaces

    def draw(self, *, place, date, topics, known, turns):
        old = [i for i, text in known if self.replaces and self.replaces in text]
        return {"facts": [{"content": "Pickup is on Thursdays.", "said_by": self.by, "turns": [1], "topics": ["general"],
                           **({"replaces": old[0]} if old else {})}]}


class Claude:
    last = {"cost_usd": 0.1, "wall_s": 1.0}

    def __init__(self, *answers):
        self.answers = [dict(zip(("id", "still_true", "instead"), a)) for a in answers]

    def ask(self, system, text, schema):
        self.text = text
        return {"memories": self.answers}


def test_what_the_drawing_replaced_is_read_off_the_mind():
    got = r.draw(fixture(), Drawer(replaces="Tuesdays"), encode)
    assert got["facts"] == ["Pickup is on Thursdays."] and got["drawer"] == {"day": 1} and set(got["shown"]) == {"day", "bins"}
    assert r.draw(fixture(), Drawer(), encode)["drawer"] == {}


def test_the_question_is_shown_the_conversation_only_in_the_arm_that_has_it_and_never_a_label():
    fx, got = fixture(), r.draw(fixture(), Drawer(), encode)
    facts, talk = (r.message(fx, got, s)[0] for s in r.STEPS)
    assert "Pickup is Thursdays now." not in facts and "Pickup is Thursdays now." in talk
    assert "Pickup is on Tuesdays." in facts and "day" not in r.message(fx, got, "facts")[0].replace("Tuesdays", "").replace("Thursdays", "")


def test_an_answer_replaces_only_with_a_fact_that_is_there():
    fx, got = fixture(), {"facts": ["f1"], "shown": {"day": "a", "bins": "b"}, "barred": []}
    assert r.ask(fx, got, "facts", Claude((1, False, 1), (2, True, 1)))["replaced"] == {"day": 1}
    out = r.ask(fx, got, "facts", Claude((1, False, 0), (9, False, 1)))
    assert out["replaced"] == {} and out["untrue_with_nothing_instead"] == ["day"]


def test_someone_else_cannot_replace_what_they_did_not_say():
    fx = fixture(turns=[("someone:Ann", "Pickup is Thursdays now.")])
    got = r.draw(fx, Drawer(by="someone:Ann"), encode)
    n = list(got["shown"]).index("day") + 1
    assert ["day", 1] in got["barred"] and r.ask(fx, got, "facts", Claude((n, False, 1)))["replaced"] == {}


LABELS = {"c": {"day": "outdated", "bins": "still"}}


def row(drawer, facts, conversation):
    step = lambda got: {"replaced": got, "untrue_with_nothing_instead": [], "cost_usd": 0.0, "wall_s": 1.0}
    return {"name": "c", "run": 0, "facts": ["f1", "f2"], "shown": {"day": "a", "bins": "b", "odd": "c"}, "drawer": drawer,
            "draw_cost_usd": 0.1, "steps": {"facts": step(facts), "conversation": step(conversation)}}


def test_finds_wrong_replacements_wrong_facts_and_unlabelled_ones_are_counted_apart():
    rows = [row({}, {"day": 1}, {"day": 2, "bins": 1, "odd": 1}), {"name": "c", "run": 1, "error": "x"}]
    assert r.pairs(rows[:1], LABELS) == [("a", "f1"), ("a", "f2")]
    got = r.report(rows, LABELS, {("a", "f1"): True, ("a", "f2"): False})
    assert got["errors"] == 1 and got["drawings"] == 1
    a = got["arms"]
    assert (a["drawer"]["replaced"], a["facts"]["by_the_right_fact"], a["facts"]["wrongly"]) == (0, 1, 0)
    assert (a["conversation"]["replaced"], a["conversation"]["by_the_right_fact"], a["conversation"]["wrongly"], a["conversation"]["unlabelled"]) == (1, 0, 1, 1)
    assert a["facts"]["more_found"]["by"] == 1.0 and a["drawer+conversation"]["more_wrong"]["by"] == 1.0


def test_labellers_must_both_say_so():
    fxs = {"c": fixture(known=[{"id": k, "content": k} for k in "wxyz"])}
    got = r.agree({"c": {"m1": "outdated", "m2": "still", "m3": "outdated", "m4": "unclear"}},
                  {"c": {"m1": "outdated", "m2": "still", "m3": "still", "m4": "unclear"}}, fxs)
    assert got["labels"] == {"c": {"w": "outdated", "x": "still"}} and got["agreement"]["left_out"] == 2
    with pytest.raises(ValueError):
        r.agree({"c": dict.fromkeys(("m1", "m2", "m3", "m4"), "maybe")}, {"c": dict.fromkeys(("m1", "m2", "m3", "m4"), "still")}, fxs)


def separate(facts, *memories):
    asked = []

    def run(argv, message):
        system, schema = (argv[argv.index(f) + 1] for f in ("--system-prompt", "--json-schema"))
        asked.append((system, message, schema))
        out = {"memories": [dict(zip(("id", "still_true", "instead"), m)) for m in memories]} if system == r.SYSTEM else {"facts": facts}
        return json.dumps({"is_error": False, "structured_output": out, "total_cost_usd": 0.5})
    return r.Separate(ClaudeCode(run=run), turns_per_fact=None), asked


def test_the_separate_drawer_asks_about_replacing_only_afterwards_and_only_of_what_is_new():
    new = {"content": "Pickup is on Thursdays.", "said_by": "user", "turns": [1], "topics": ["general"]}
    ask = dict(place=None, date="", topics=[], known=[(7, "Pickup is on Tuesdays."), (8, "Bins are green.")], turns=[(1, "user", "Thursdays now")])
    d, asked = separate([new], (7, False, 1), (8, True, 1))
    assert d.draw(**ask)["facts"][0]["replaces"] == [7] and d.last["cost_usd"] == 1.0
    assert "\\" not in r.Separate.system
    assert "replaces" not in asked[0][0] + asked[0][2] and "replaces" in drawing.DRAW_SYSTEM and "#7: " in asked[1][1]
    for facts in ([], [{**new, "same_as": 7}]):
        d, asked = separate(facts)
        d.draw(**ask)
        assert len(asked) == 1


def test_the_occasions_drawer_asks_its_own_question_and_differs_in_nothing_else():
    assert r.OCCASIONS != r.SYSTEM and "one occasion" in r.OCCASIONS and r.Occasions.question == r.OCCASIONS
    assert r.Occasions.system == r.Separate.system and r.Occasions.prompt != r.Separate.prompt
    asked = []

    def run(argv, message):
        asked.append(argv[argv.index("--system-prompt") + 1])
        return json.dumps({"is_error": False, "total_cost_usd": 0.5, "structured_output": {"memories": []} if len(asked) > 1 else {
            "facts": [{"content": "Pickup is on Thursdays.", "said_by": "user", "turns": [1], "topics": ["general"]}]}})
    r.Occasions(ClaudeCode(run=run), turns_per_fact=None).draw(place=None, date="", topics=[], known=[(7, "Pickup is on Tuesdays.")], turns=[(1, "user", "Thursdays now")])
    assert asked[1] == r.OCCASIONS
