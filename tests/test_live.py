"""Judging real highlights against the owner's ratings (bench/live.py)."""

from __future__ import annotations

import json

import pytest

from bench import live
from tapestry.mind import Mind
from tests.test_mind import toy_encode

NOW = 1_800_000_000.0


@pytest.fixture
def rated(tmp_path):
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    ep = m.episode("s1", "home")
    tea = m.remember("Sam likes tea.", source="user", at=NOW - 3600)
    deploy = m.remember("Deploys go out on Tuesdays.", source="user", at=NOW - 3600)
    ep.add_turn("s1:-1", "user", "Sam is visiting on Friday.", NOW - 120)
    ep.add_turn("s1:0", "user", "What should I bring Sam?", NOW - 60)
    ep.add_turn("s1:1", "agent", "Some good tea.", NOW - 50)
    ep.add_turn("s1:2", "user", "And for Friday?", NOW - 40)
    ep.add_turn("s1:3", "agent", "Deploys are Tuesdays, so Friday is free.", NOW - 30)
    ep.add_recalled([tea, deploy], ts=NOW - 60)
    samples = tmp_path / "samples.jsonl"
    samples.write_text("".join(json.dumps(
        {"rated_at": NOW, "episode": "s1", "memory": mid, "recalled_at": NOW - 60, "relevant": yes,
         "in_context": yes, "used": yes, "true": True}) + "\n" for mid, yes in ((tea, True), (deploy, False))))
    m.close()
    return tmp_path / "m.db", samples, tea, deploy


def test_nothing_is_sent_unless_a_judge_is_named(rated, monkeypatch, capsys):
    db, samples, _, _ = rated
    def refuse(*_):
        raise AssertionError("a judge was reached")
    monkeypatch.setattr(live, "jev", refuse)
    monkeypatch.setattr(live, "haiku", refuse)
    assert live.main(["--mind", str(db), "--samples", str(samples)]) == 0
    assert "Nothing sent" in capsys.readouterr().out


def test_a_rated_highlight_whose_memory_was_forgotten_drops_out(rated):
    db, samples, tea, deploy = rated
    m = Mind(db, encode=toy_encode, model_tag="toy")
    m.forget(deploy)
    items, gone = live.rated(m, samples)
    assert [it["memory"] for it in items] == [tea] and gone == 1


def test_a_judge_is_scored_against_the_owner_at_each_cut_off(rated):
    db, samples, tea, _ = rated
    m = Mind.reading(db, encode=toy_encode, model_tag="toy")
    items, _ = live.rated(m, samples)
    def arm(its):
        return [{q: 0.6 if it["memory"] == tea else 0.4 for q in live.QUESTIONS} for it in its], 0.0, 0.0
    result, disagreements = live.run(items, {"jev": arm})
    assert result["jev@0.5"]["questions"]["relevant"]["agree"] == 1.0
    assert result["jev@0.7"]["questions"]["relevant"]["agree"] == 0.5 and not disagreements


def test_the_log_keeps_counts_never_words(rated, monkeypatch, tmp_path):
    db, samples, _, _ = rated
    log = tmp_path / "results.jsonl"
    monkeypatch.setattr(live, "RESULTS", log)
    monkeypatch.setattr(live, "jev", lambda _key: lambda its: ([{q: 1.0 for q in live.QUESTIONS} for _ in its], 0.0, 0.0))
    assert live.main(["--mind", str(db), "--samples", str(samples), "--send", "jev", "--log"]) == 0
    written = log.read_text()
    assert json.loads(written)["highlights"] == 2
    assert not any(w in written for w in ("tea", "Sam", "Tuesdays", "bring", "Friday"))


def test_a_judge_sees_the_turns_that_led_up_to_the_moment(rated):
    db, samples, _, _ = rated
    items, _ = live.rated(Mind.reading(db, encode=toy_encode, model_tag="toy"), samples)
    assert "Sam is visiting on Friday." in live.situation(items[0])


def test_a_judge_sees_the_turns_after_the_reply(rated):
    db, samples, _, _ = rated
    items, _ = live.rated(Mind.reading(db, encode=toy_encode, model_tag="toy"), samples)
    assert "Friday is free." in live.situation(items[0])
