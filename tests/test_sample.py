"""The highlight sample (PLAN.md stage 6, measure 2): rating highlights never changes the mind."""

from __future__ import annotations

import json
import random

from tapestry import sample
from tapestry.mind import Mind
from tests.test_mind import toy_encode

NOW = 1_800_000_000.0


def a_mind(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    ep = m.episode("s1", "home")
    tea = m.remember("Sam likes tea.", source="user", at=NOW - 3600)
    old = m.remember("Sam likes coffee.", source="user", at=NOW - 30 * 86400)
    ep.add_turn("s1:0", "user", "What should I bring Sam?", NOW - 60)
    ep.add_turn("s1:1", "agent", "Some good tea.", NOW - 50)
    ep.add_recalled([tea], ts=NOW - 60)
    ep.add_recalled([old], ts=NOW - 20 * 86400)       # outside the window
    return m, tea


def snapshot(m):
    return [m.db.execute(f"SELECT * FROM {t}").fetchall() for t in ("memories", "evidence", "associations")]


def test_only_highlights_from_the_window_are_picked_with_their_moment(tmp_path):
    m, tea = a_mind(tmp_path)
    items = sample.pick(m, 10, days=7, now=NOW, rng=random.Random(0))
    assert [i["memory"] for i in items] == [tea]
    assert (items[0]["place"], items[0]["moment"], items[0]["reply"]) == ("home", "What should I bring Sam?", "Some good tea.")


def test_the_moment_carries_the_turns_that_led_up_to_it(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    ep = m.episode("s1", None)
    tea = m.remember("Sam likes tea.", source="user", at=NOW - 3600)
    for i, (who, text) in enumerate([("user", "Sam is visiting."), ("agent", "Nice."), ("user", "What should I bring?")]):
        ep.add_turn(f"s1:{i}", who, text, NOW - 60 + i)
    ep.add_recalled([tea], ts=NOW - 58)
    assert sample.pick(m, 1, now=NOW)[0]["earlier"] == [("user", "Sam is visiting."), ("agent", "Nice.")]


def test_the_moment_carries_the_turns_after_the_reply(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    ep = m.episode("s1", None)
    tea = m.remember("Sam likes tea.", source="user", at=NOW - 3600)
    turns = [("user", "What should I bring?"), ("agent", "Flowers."), ("user", "Anything to drink?"), ("agent", "Tea.")]
    for i, (who, text) in enumerate(turns):
        ep.add_turn(f"s1:{i}", who, text, NOW - 60 + i)
    ep.add_recalled([tea], ts=NOW - 60)
    item = sample.pick(m, 1, now=NOW)[0]
    assert item["reply"] == "Flowers." and item["later"] == [("user", "Anything to drink?"), ("agent", "Tea.")]


def test_a_window_that_ended_days_ago_leaves_out_what_was_recalled_since(tmp_path):
    m, tea = a_mind(tmp_path)
    assert sample.pick(m, 10, days=30, ago=1, now=NOW)[0]["memory"] != tea
    assert [i["memory"] for i in sample.pick(m, 10, days=30, ago=0, now=NOW)].count(tea) == 1


def test_rating_highlights_never_changes_the_mind_and_keeps_each_answer(tmp_path):
    m, tea = a_mind(tmp_path)
    before = snapshot(m)
    answers = iter(["y", "n", "y", "n"])
    kept = sample.rate(sample.pick(m, 10, now=NOW), lambda _: next(answers), tmp_path / "samples.jsonl")
    assert snapshot(m) == before
    assert [kept[0][k] for k in ("relevant", "in_context", "used", "true")] == [True, False, True, False]
    assert [json.loads(l)["memory"] for l in (tmp_path / "samples.jsonl").read_text().splitlines()] == [tea]


def test_precision_is_the_share_rated_both_relevant_and_still_true(tmp_path):
    log = tmp_path / "samples.jsonl"
    rows = [(True, True), (True, False), (False, True), (True, True)]
    log.write_text("".join(json.dumps({"rated_at": NOW - 10, "relevant": r, "true": t}) + "\n" for r, t in rows))
    out = sample.report(log, now=NOW)
    assert "2/4 relevant and still true (50%)" in out and "small sample" in out


def test_whether_the_reply_used_a_highlight_is_asked_only_while_the_reply_is_kept(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    ep = m.episode("s1", None)
    tea = m.remember("Sam likes tea.", source="user", at=NOW - 3600)
    ep.add_turn("s1:0", "user", "What should I bring Sam?", NOW - 60)
    ep.add_recalled([tea], ts=NOW - 60)
    asked = []
    kept = sample.rate(sample.pick(m, 10, now=NOW), lambda q: asked.append(q) or "y", tmp_path / "s.jsonl")
    assert len(asked) == 3 and kept[0]["used"] is None


def test_the_report_says_how_many_came_from_elsewhere_and_how_many_were_used(tmp_path):
    log = tmp_path / "samples.jsonl"
    rows = [(True, True), (False, None), (True, False)]
    log.write_text("".join(json.dumps({"rated_at": NOW - 10, "relevant": True, "true": True,
                                       "in_context": c, "used": u}) + "\n" for c, u in rows))
    out = sample.report(log, now=NOW)
    assert "From another project or person: 1/3." in out and "Used by the agent: 1/2." in out


def test_a_skipped_highlight_is_not_kept(tmp_path):
    m, _ = a_mind(tmp_path)
    assert sample.rate(sample.pick(m, 10, now=NOW), lambda _: "s", tmp_path / "s.jsonl") == []


def test_quitting_keeps_what_was_rated_so_far(tmp_path):
    m, _ = a_mind(tmp_path)
    def ask(_):
        raise EOFError
    assert sample.rate(sample.pick(m, 10, now=NOW), ask, tmp_path / "s.jsonl") == []


def test_the_moment_is_found_when_the_turn_is_recorded_after_its_recall(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    ep = m.episode("s1", None)
    tea = m.remember("Sam likes tea.", source="user", at=NOW - 3600)
    ep.add_recalled([tea], ts=NOW - 60)
    ep.add_turn("s1:0", "user", "What should I bring Sam?", NOW - 55)    # recorded after recalling
    assert sample.pick(m, 1, now=NOW)[0]["moment"] == "What should I bring Sam?"
