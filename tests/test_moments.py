"""Whether the benchmark of drawing around a surprise (bench.moments) draws when it says it does."""

from __future__ import annotations

import hashlib

import numpy as np
import pytest

from bench import extract, moments as m


def encode(texts):
    """Vectors that only tell texts apart."""
    out = []
    for t in texts:
        v = np.random.default_rng(int(hashlib.sha256(t.encode()).hexdigest()[:8], 16)).normal(size=384)
        out.append(v / np.linalg.norm(v))
    return np.asarray(out, dtype="<f4")


class Drawer:
    """Writes down the last turn it is shown, replacing whatever memory `replaces` picks."""
    model, prompt, last = "fake", "fake", {"cost_usd": 0.5}

    def __init__(self, replaces=lambda known: None):
        self.saw, self.knew, self.replaces = [], [], replaces

    def draw(self, *, place, date, topics, known, turns):
        self.saw.append([text for _, _, text in turns])
        self.knew.append([text for _, text in known])
        fact = {"content": f"fact from {turns[-1][2]}", "said_by": turns[-1][1], "turns": [turns[-1][0]], "topics": ["general"]}
        old = self.replaces(known)
        return {"facts": [fact | ({"replaces": old} if old else {})]}


def fixture(n=12, **more):
    return extract.Fixture(name="c", description="", date="2026-10-01",
                           turns=[("user" if i % 2 == 0 else "agent", f"m{i}") for i in range(n)], **more)


def test_marks_close_together_are_one_moment_and_it_settles_only_when_quiet_follows():
    assert m.moments([3, 5, 9], 20) == [(3, 9, True)]
    assert m.moments([3, 8], 20) == [(3, 3, True), (8, 8, True)]
    assert m.moments([3], 8) == [(3, 3, False)] and m.moments([3], 9) == [(3, 3, True)]


def test_each_arm_reads_what_it_says():
    marks, total = [6, 7, 20], 23       # the second moment never settles
    assert m.looks("quiet", marks, total) == [(0, 22, True)]
    assert m.looks("around", marks, total) == [(2, 11, False), (0, 22, True)]
    assert m.looks("parts", marks, total) == [(0, 11, True), (12, 22, True)]
    assert m.looks("ended", marks, total) == [(0, 5, True), (6, 19, True), (20, 22, True)]
    assert m.looks("ended", [0], 9) == [(0, 8, True)]


def test_the_control_looks_as_often_over_the_same_span_without_knowing_where_the_surprise_is():
    spots = set()
    for seed in range(60):
        (first, last, drawn), whole = m.looks("elsewhere", [10, 12], 30, str(seed))
        assert not drawn and whole == (0, 29, True) and last < 29
        assert last - max(first, 0) <= 2 + 2 * m.SETTLE
        spots.add(last)
    assert len(spots) > 10


def test_an_early_look_is_made_before_anything_later_is_said_and_the_whole_is_still_read_after():
    drawer = Drawer()
    got = m.draw(fixture(), m.looks("around", [4], 12), drawer, encode)
    assert drawer.saw == [[f"m{i}" for i in range(0, 9)], [f"m{i}" for i in range(12)]]
    assert "fact from m8" in drawer.knew[1]      # the later look can tell what was drawn already
    assert [f["content"] for f in got["facts"]] == ["fact from m8", "fact from m11"] and got["cost_usd"] == 1.0


def test_what_a_later_look_replaced_is_not_held_against_the_arm_and_the_first_memory_still_counts_as_replaced():
    fx = fixture(known=[{"id": "old", "content": "the old value"}], recalled=["old"])
    got = m.draw(fx, m.looks("around", [4], 12), Drawer(lambda known: max(i for i, _ in known)), encode)
    assert [f["content"] for f in got["facts"]] == ["fact from m11"] and got["replaced_early"] == ["fact from m8"]
    assert got["facts"][0]["replaces"] == ["old"] and got["superseded"] == ["old"]


def test_looks_that_leave_something_undrawn_are_an_error():
    with pytest.raises(RuntimeError, match="undrawn"):
        m.draw(fixture(), [(0, 5, False)], Drawer(), encode)


def test_an_error_is_counted_and_never_scored():
    row = {"name": "c", "arm": "quiet", "run": 0, "expected": 2, "found": 1, "about": 1, "about_found": 1, "facts": 2,
           "supported": 2, "repeats": 0, "forbidden": 1, "must_not": 2, "replace_ok": 0, "replace_n": 0, "kept": 0, "keep_n": 0,
           "replaced_early": 0, "looks": 1, "cost_usd": 0.1}
    got = m.report([row, {**row, "arm": "around", "found": 2}, {"name": "c", "arm": "around", "run": 1, "error": "x"}])
    assert got["errors"] == 1 and got["arms"]["around"]["scored"] == 1
    assert got["against"]["around - quiet"]["recall"]["by"] == 0.5 and got["arms"]["quiet"]["replaced"] is None


def test_a_fact_is_about_a_surprise_when_it_rests_on_a_surprising_message():
    fx = fixture(expect=[{"fact": "a", "from": ["1.user"]}, {"fact": "b", "from": ["2.user", "3.agent"]}, {"fact": "c"}])
    assert m.surprising(fx, {"3.agent": "earlier"}) == ["B"]
