"""One embedding model at a time, and changing it (docs/interfaces/COMMANDS.md, docs/capabilities/RECALL.md)."""

import dataclasses
import sqlite3
import threading

import numpy as np
import pytest

from tapestry import cli, embed, introspect, recall
from tapestry.mind import Mind
from tapestry.recall import RecallFailed
from tests.test_mind import toy_encode


class Other:
    """A second model: more dimensions, and a moment taken differently from a memory."""

    def __init__(self) -> None:
        self.memories: list[str] = []
        self.moments: list[str] = []

    def __call__(self, texts):
        self.memories += texts
        return np.hstack([toy_encode(texts), np.zeros((len(texts), 8), np.float32)])

    def query(self, texts):
        self.moments += texts
        return np.hstack([toy_encode(texts), np.ones((len(texts), 8), np.float32)]) / 3


@pytest.fixture
def path(tmp_path):
    """A mind another model embedded, with a memory of every standing."""
    m = Mind(tmp_path / "m.db", encode=toy_encode, model_tag="toy")
    m.topic("garden", "The garden.")
    old = m.remember("Sam's favorite color is pink.", source="user", at=1.0)
    m.remember("Sam's favorite color is blue.", source="user", at=2.0, supersedes=old, associate=[old])
    m.remember("Sam keeps bees behind the shed.", source="user", at=3.0, topics=["garden"], volatility="stable")
    m.recall("bees", topics=["garden"])
    m.close()
    return tmp_path / "m.db"


def everything_but_embeddings(path) -> dict:
    with sqlite3.connect(path) as db:
        tables = [n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%VIRTUAL%'")]
        out = {}
        for t in tables:
            columns = [c[1] for c in db.execute(f"PRAGMA table_info({t})") if c[1] not in ("embedding", "embedding_model")]
            out[t] = db.execute(f"SELECT {','.join(columns)} FROM {t} ORDER BY 1").fetchall()
        return out


def tags(path) -> set:
    with sqlite3.connect(path) as db:
        return {t for (t,) in db.execute("SELECT embedding_model FROM memories")}


def test_reembedding_makes_a_mind_searchable_again_and_changes_nothing_but_embeddings(path):
    before = everything_but_embeddings(path)
    m = Mind(path, encode=Other(), model_tag="other")
    with pytest.raises(RecallFailed, match="tapestry reembed"):
        m.recall("bees", topics=["garden"])
    assert m.reembed() == 3        # the superseded one too: it can become current again
    assert "bees" in m.recall("where are the bees", topics=["garden"])[0].content
    assert m.reembed() == 0
    m.close()
    assert everything_but_embeddings(path) == before and tags(path) == {"other"}


def test_reembedding_that_is_stopped_leaves_the_mind_as_it_was(path, monkeypatch):
    # docs/interfaces/COMMANDS.md: a command that can't finish leaves every mind as it was.
    monkeypatch.setattr("tapestry.mind._BATCH", 1)
    other = Other()

    def stopped(texts):
        if other.memories:
            raise KeyboardInterrupt
        return other(texts)
    m = Mind(path, encode=stopped, model_tag="other")
    with pytest.raises(KeyboardInterrupt):
        m.reembed()
    m.close()
    assert tags(path) == {"toy"}
    first = Mind(path, encode=toy_encode, model_tag="toy")
    assert first.recall("bees", topics=["garden"])
    first.close()
    again = Mind(path, encode=other, model_tag="other")
    assert again.reembed() == 3
    again.close()


def test_a_session_can_write_and_forget_while_a_mind_is_reembedded(path):
    # One session still on the old model, one already on the new, and one that forgets.
    met, go = threading.Event(), threading.Event()
    other = Other()

    def slow(texts):
        met.set()
        assert go.wait(10)
        return other(texts)
    done = []

    def reembed():
        m = Mind(path, encode=slow, model_tag="other")
        done.append(m.reembed())
        m.close()
    t = threading.Thread(target=reembed)
    t.start()
    assert met.wait(10)
    late = Mind(path, encode=toy_encode, model_tag="toy")
    late.remember("The hive was split in May.", source="user")
    assert late.recall("hive split")           # still whole in the old model until the write
    gone = late.db.execute("SELECT id FROM memories WHERE content LIKE '%blue%'").fetchone()[0]
    late.forget(gone)
    late.close()
    new = Mind(path, encode=Other(), model_tag="other")
    new.remember("Rent is due on the first.", source="user")
    with pytest.raises(RecallFailed):          # mixed, so never searched as if whole
        new.recall("rent due")
    go.set()
    t.join(10)
    assert done == [3] and tags(path) == {"other"}
    assert new.recall("hive split") and new.recall("rent due") and new.was_forgotten(gone)
    new.close()


def test_a_mind_is_never_looked_over_as_a_whole_while_another_model_embedded_part_of_it(path):
    m = Mind(path, encode=Other(), model_tag="other")
    m.remember("Rent is due on the first.", source="user")
    with pytest.raises(RecallFailed, match="tapestry reembed"):
        introspect.digest(m)
    m.reembed()
    assert introspect.digest(m)["memories"] == 3
    m.close()


def test_a_moment_is_embedded_as_a_moment_and_a_fact_as_a_memory(tmp_path):
    other = Other()
    m = Mind(tmp_path / "m.db", encode=other, model_tag="other")
    m.remember("Sam keeps bees.", source="user", topics=["garden"])
    recall.before_turn(m, "where are the bees", [])
    m.recall("bees and honey", topics=["garden"])
    assert other.memories == ["Sam keeps bees."] and set(other.moments) == {"where are the bees", "bees and honey"}
    # Compared as facts, two that say the same are as close as can be.
    assert m.recall("Sam keeps bees.", topics=["garden"], a_fact=True)[0].cosine == pytest.approx(1.0)
    assert m.recall("Sam keeps bees.", topics=["garden"])[0].cosine < 0.9
    m.close()


def test_the_reembed_command_says_what_it_did_and_never_makes_a_mind(path, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TAPESTRY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(embed, "Encoder", Other)
    monkeypatch.setattr(embed, "MODEL_TAG", "other")
    before = everything_but_embeddings(path)
    assert cli.main(["reembed", "--mind", str(path)]) == 0
    assert "3 memories embedded again with other" in capsys.readouterr().out
    assert cli.main(["reembed", "--mind", str(path)]) == 0
    assert "already" in capsys.readouterr().out and everything_but_embeddings(path) == before
    assert cli.main(["reembed", "--mind", str(tmp_path / "typo.db")]) == 1
    assert cli.main(["reembed"]) == 1
    assert not (tmp_path / "typo.db").exists() and "there is no mind at" in capsys.readouterr().err


@pytest.fixture(scope="module")
def minilm():
    try:
        return embed.Encoder()
    except (FileNotFoundError, ModuleNotFoundError) as e:
        pytest.skip(f"tapestry's embedding model isn't available ({type(e).__name__}: {e})")


def test_a_long_text_is_cut_into_chunks_that_each_carry_the_prefix(minilm):
    encode = embed.Encoder(model=dataclasses.replace(embed.MODEL, chunk=32, query="find this: ", bare_chunks=False))
    long = " ".join(f"The hive number {i} was split in May." for i in range(40))
    start = encode._tok.encode("find this: ").ids[:-1]
    chunks = encode._chunks(long, "find this: ")
    assert len(chunks) > 5 and all(len(c) <= 32 and c[:len(start)] == start for c in chunks)
    said = [i for c in chunks for i in c[len(start):-1]]
    assert said == encode._tok.encode(long, add_special_tokens=False).ids      # nothing lost, nothing twice
    assert encode._chunks("Sam keeps bees.", "") == minilm._chunks("Sam keeps bees.", "")


KNOWN = [[-0.0435, 0.0213, 0.0429, 0.0497], [0.0567, 0.0171, 0.1053, -0.0428]]


def test_the_model_in_use_embeds_a_moment_and_a_memory_alike_and_as_it_always_has(minilm):
    # Minds hold vectors made before the model could be replaced. These are from then.
    texts = ["Sam keeps bees behind the shed.", "The hive was split in May. " * 80]
    vecs = minilm(texts)
    assert vecs.shape == (2, embed.MODEL.dim) and (vecs == minilm.query(texts)).all()
    assert np.allclose(vecs[:, :4], KNOWN, atol=0.02)
