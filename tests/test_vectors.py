"""What a process keeps between recalls (docs/primitives/MEMORY.md, docs/capabilities/RECALL.md)."""

import random
import subprocess
import sys

import pytest

from tapestry import memory, recall, vectors
from tapestry.mind import Mind
from tapestry.recall import RecallFailed
from tests.test_mind import toy_encode

BOAT = "the boat engine needs new spark plugs"


def _open(path):
    return Mind(path, encode=toy_encode, model_tag="toy")


@pytest.fixture
def mind(tmp_path):
    m = _open(tmp_path / "m.db")
    yield m
    m.close()


@pytest.fixture
def other(mind):
    m = _open(mind.path)
    yield m
    m.close()


@pytest.fixture
def watched(mind, monkeypatch):
    """How many vectors each read asked the mind for, and what was encoded."""
    reads, encoded, load = [], [], vectors._load
    monkeypatch.setattr(vectors, "_load", lambda m, ids: reads.append(len(ids)) or load(m, ids))
    monkeypatch.setattr(mind, "_encode", lambda texts: encoded.extend(texts) or toy_encode(texts))
    return reads, encoded


def _kept(mind) -> list[int]:
    return mind.vectors._ids.tolist()


def _said(mind, moment=BOAT, topics=()) -> list[str]:
    return [h.content for h in recall.search(mind, moment, topics=topics)]


def _in_another_process(path, act):
    subprocess.run([sys.executable, "-c", "import sys\nfrom tapestry.mind import Mind\nfrom tests.test_mind import toy_encode\n"
                    f"m = Mind(sys.argv[1], encode=toy_encode, model_tag='toy')\n{act}\nm.close()", str(path)], check=True)


def test_one_recall_reads_each_vector_once_and_encodes_each_moment_once(mind, watched):
    reads, encoded = watched
    mind.remember(BOAT, source="user")
    mind.remember(BOAT + " and oil", source="user", topics=["boat"])
    for ask, moments in ((lambda: recall.before_turn(mind, BOAT, []), [BOAT]),
                         (lambda: recall.session_start(mind, BOAT, []), [BOAT]),
                         (lambda: recall.heard(mind, [BOAT, "", "spark plugs"], ["boat"]), [BOAT, "spark plugs"])):
        mind.vectors.forget()
        reads.clear(), encoded.clear()
        ask()
        assert reads == [2] and encoded == moments


def test_vectors_too_many_to_keep_are_still_read_once_in_a_recall(mind, watched, monkeypatch):
    monkeypatch.setattr(vectors, "KEPT_BYTES", 0)
    mind.remember(BOAT, source="user")
    mind.remember(BOAT + " and oil", source="user", topics=["boat"])
    a = recall.before_turn(mind, BOAT, [])
    assert [h.content for h in a.highlights] == [BOAT] and a.topics == ["boat"]
    assert watched[0] == [2] and _kept(mind) == []


def test_a_later_recall_reads_only_the_vectors_of_memories_new_since(mind, other, watched):
    reads, _ = watched
    mind.remember(BOAT, source="user")
    recall.before_turn(mind, BOAT, [])
    mind.episode("s").add_turn("k", "user", "Something said since.")
    recall.before_turn(mind, BOAT, [])
    assert reads == [1]
    other.remember(BOAT + " today", source="user")
    recall.before_turn(mind, BOAT, [])
    assert reads == [1, 1]


@pytest.mark.parametrize("elsewhere", ["connection", "process"])
def test_the_next_recall_sees_what_was_changed_elsewhere(mind, other, elsewhere):
    act = (lambda code: exec(code, {"m": other})) if elsewhere == "connection" else \
        (lambda code: _in_another_process(mind.path, code))
    old = mind.remember(BOAT, source="user")
    assert _said(mind) == [BOAT]
    act(f"m.remember('{BOAT} by June', source='user', supersedes={old})")
    assert _said(mind) == [BOAT + " by June"]
    act(f"m.file({old + 1}, 'boat', source='user')")
    assert _said(mind) == [] and _said(mind, topics=["boat"]) == [BOAT + " by June"]
    act(f"m.forget({old + 1})")
    assert _said(mind, topics=["boat"]) == [BOAT] and _kept(mind) == [old]


def test_what_a_dropped_transaction_wrote_is_never_kept(mind):
    # The number it had is given to the next memory, which must not be matched by its vector.
    mind.remember("Quarterly tax filing deadline.", source="user")
    with pytest.raises(RuntimeError):
        with mind.transaction():
            dropped = mind.remember(BOAT, source="user")
            assert _said(mind) == [BOAT]
            raise RuntimeError
    assert mind.remember("Wren grows tomatoes.", source="user") == dropped
    assert _said(mind) == []
    assert _said(mind, "who grows tomatoes") == ["Wren grows tomatoes."]


def test_a_forgotten_memorys_vector_is_let_go_whichever_connection_forgot_it(mind, other):
    reading = Mind.reading(mind.path, encode=toy_encode, model_tag="toy")
    mid = mind.remember(BOAT, source="user")
    for m in (mind, reading):
        recall.before_turn(m, BOAT, [])
        assert _kept(m) == [mid]
    other.forget(mid)
    assert _kept(mind) == _kept(reading) == [] and mind.vectors.bytes == 0
    reading.close()


def test_a_memory_forgotten_while_a_recall_reads_it_is_not_kept(mind, other, monkeypatch):
    mid = mind.remember(BOAT, source="user")
    other.db.execute("PRAGMA busy_timeout=0")   # it would wait for this recall to end before clearing the log
    load = vectors._load

    def forgotten_meanwhile(m, ids):
        rows = load(m, ids)
        other.forget(mid)
        return rows
    monkeypatch.setattr(vectors, "_load", forgotten_meanwhile)
    recall.before_turn(mind, BOAT, [])
    assert mind.was_forgotten(mid) and _kept(mind) == []


def test_all_the_minds_open_keep_a_bounded_amount_and_the_least_used_goes_first(tmp_path, monkeypatch):
    minds = [_open(tmp_path / f"{i}.db") for i in range(3)]
    monkeypatch.setattr(vectors, "KEPT_BYTES", 2 * toy_encode([BOAT]).nbytes)
    for m in minds:
        m.remember(BOAT, source="user")
    for m in (minds[0], minds[1], minds[0], minds[2]):
        assert _said(m) == [BOAT]
    assert [bool(_kept(m)) for m in minds] == [True, False, True]
    for m in minds:
        m.close()


def test_an_idle_mind_keeps_nothing(mind, monkeypatch):
    mind.remember(BOAT, source="user")
    recall.before_turn(mind, BOAT, [])
    vectors._sweep()
    assert _kept(mind)
    monkeypatch.setattr(vectors, "KEPT_FOR", 0.0)
    vectors._sweep()
    assert _kept(mind) == [] and _said(mind) == [BOAT]


def test_a_mind_made_again_at_the_same_path_is_another_mind(tmp_path):
    for said in (BOAT, "Wren grows tomatoes in the garden."):
        m = _open(tmp_path / "m.db")
        m.remember(said, source="user")
        assert _said(m, said) == [said]
        m.close()
        for f in tmp_path.iterdir():
            f.unlink()


@pytest.mark.parametrize("change", ["embedding = NULL", "embedding_model = 'another'"])
def test_a_vector_that_goes_missing_still_fails_recall_once_kept(mind, other, change):
    mind.remember(BOAT, source="user", topics=["boat"])
    recall.before_turn(mind, BOAT, ["boat"])
    other.db.execute(f"UPDATE memories SET {change}")
    for topics in ([], ["boat"]):
        with pytest.raises(RecallFailed, match="1 memories lack a toy embedding"):
            recall.before_turn(mind, BOAT, topics)
    assert recall.search(mind, BOAT) == []   # out of sight, it affects nothing


def test_an_unopened_topic_changes_nothing_in_a_recall_with_vectors_kept(mind):
    for i in range(7):
        mind.remember(f"{BOAT} number {'x' * i}", source="user")
    before = recall.search(mind, BOAT)
    for i in range(30):
        mind.remember(f"{BOAT} {'y' * i}", source="user", topics=["vault"])
    recall.before_turn(mind, BOAT, ["vault"])
    after = recall.search(mind, BOAT)
    assert [(h.id, h.cosine, h.score) for h in after] == [(h.id, h.cosine, h.score) for h in before]


def test_what_is_kept_never_changes_what_recall_returns(mind, other):
    r, words = random.Random(80), (BOAT + " sam keeps bees behind shed and sells honey in june").split()
    said = lambda: " ".join(r.choices(words, k=6))
    seen = lambda a: ([(h.id, h.cosine, h.topics, h.brought_by) for h in a.highlights], a.more, a.topics)
    for t in ("atlas", "atlas/billing", "home"):
        mind.topic(t, "")
    for step in range(120):
        m = r.choice([mind, other])
        live = [i for (i,) in m.db.execute(f"SELECT id FROM memories m WHERE {memory.CURRENT}")]
        act = r.random()
        if act < 0.6 or not live:
            m.remember(said(), source="user", topics=r.sample(["atlas", "atlas/billing", "home"], r.randint(0, 2)), at=step,
                       associate=r.sample(live, min(len(live), 2)), supersedes=r.choice(live) if live and act < 0.1 else None)
        elif act < 0.75:
            m.forget(r.choice(live))
        else:
            r.choice([m.file, m.unfile])(r.choice(live), r.choice(["atlas", "home"]), source="user")
        moment, opened = said(), r.sample(["atlas", "atlas/billing", "home"], r.randint(0, 2))
        asks = [lambda: recall.before_turn(mind, moment, opened), lambda: recall.heard(mind, [moment, said_too], opened)]
        said_too = said()
        kept = [seen(ask()) for ask in asks]
        mind.vectors.forget()
        assert [seen(ask()) for ask in asks] == kept
