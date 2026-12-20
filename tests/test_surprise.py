"""Whether the surprise benchmark (bench.surprise) asks and counts what it says it does."""

from __future__ import annotations

import json

import numpy as np
import pytest

from bench import surprise as s

CONV = {"name": "c", "new": True, "remembered": ["Pickup is on Tuesdays."], "messages": [
    {"id": "1.user", "who": "user", "text": "Bins tonight?"},
    {"id": "1.agent", "who": "agent", "text": "Yes, pickup is tomorrow."},
    {"id": "2.user", "who": "user", "text": "It moved to Thursdays."}]}
LABELS = {"surprising": {"c": {"2.user": "memory"}}, "dropped": {}}


def test_an_arm_is_shown_nothing_said_later_and_no_label():
    its = s.items([CONV], LABELS)
    first = s.haiku_message(its[0]["shown"])
    assert "Bins tonight?" in first and "tomorrow" not in first and "Thursdays" not in first
    last = its[2]["shown"]
    assert last["earlier"] == ["user: Bins tonight?", "agent: Yes, pickup is tomorrow."]
    assert its[2]["label"] == "memory" and "label" not in last


def test_a_message_the_labellers_disagree_on_is_dropped_and_counted():
    got = s.agree({"c": {"2.user": "earlier", "1.agent": "shown"}}, {"c": {"2.user": "memory"}}, s.known_ids([CONV]))
    assert got["surprising"] == {"c": {"2.user": "memory"}} and got["dropped"] == {"c": ["1.agent"]}
    assert got["agreement"]["only_first"] == 1 and got["agreement"]["same_kind"] == 0
    assert [i["id"] for i in s.items([CONV], got)] == ["1.user", "2.user"]


def test_a_label_on_no_message_is_refused():
    with pytest.raises(ValueError):
        s.agree({"c": {"9.user": "memory"}}, {}, s.known_ids([CONV]))


def test_catches_and_false_alarms_are_counted_apart():
    its = s.items([CONV], LABELS)
    got = s.report(its, {"words": [{"surprise": 1.0}, {"surprise": 0.0}, {"surprise": 0.0}],
                         "distance": [{"surprise": 0.1}, {"surprise": 0.6}, {"surprise": 0.9}]})["arms"]
    assert (got["words"]["at_0.5"]["caught"], got["words"]["at_0.5"]["false_alarms"]) == (0, 1)
    assert (got["distance"]["at_0.5"]["caught"], got["distance"]["at_0.5"]["false_alarms"]) == (1, 1)
    assert got["distance"]["auroc"] == 1.0 and got["words"]["auroc"] == 0.25


def test_distance_is_from_the_nearest_thing_remembered_or_said():
    its = s.items([CONV], LABELS)[2:]
    vecs = np.array([[1, 0], [0, 1], [0.8, 0.6], [0, 1]], dtype=float)
    assert s.distance(its, encode=lambda texts: vecs)[0]["surprise"] == pytest.approx(0.2)


@pytest.mark.skipif(not s.LABELS.exists(), reason="not labelled yet")
def test_every_label_is_on_a_real_message():
    labels, ids = json.loads(s.LABELS.read_text()), s.known_ids(s.conversations())
    for name, marks in labels["surprising"].items():
        assert set(marks) <= set(ids[name]) and set(marks.values()) <= set(s.KINDS)
    for name, marks in labels["dropped"].items():
        assert set(marks) <= set(ids[name])
