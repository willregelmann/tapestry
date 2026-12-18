"""Building a knodule from sources, in a mind kept for it alone (docs/interfaces/COMMANDS.md, Build)."""

from contextlib import closing

import pytest

from tapestry import build
from tapestry.build import Source
from tapestry.mind import Mind
from tests.test_mind import toy_encode
from tests.test_reading import Reader

BASE = "https://example.org/docs"
HIVES = Source(f"{BASE}/hives.md", "Hives", (("Hives", "A Langstroth hive has movable frames."),))
SWARMS = Source(f"{BASE}/swarms.md", "Swarms", (("Swarms", "A colony swarms when it outgrows its hive."),))


class Scripted(Reader):
    """Draws from each source the one sentence it says."""

    def read(self, *, about, title, date, known, passages, before=()):
        self.shown.append(title)
        return [{"content": passages[0][1].split("\n", 1)[-1], "passages": [1]}]


@pytest.fixture
def opened(tmp_path):
    return lambda: Mind(tmp_path / "bees.db", encode=toy_encode, model_tag="toy")


def _built(opened, found, out, drawer, description="How to keep bees: hives and swarms."):
    with closing(opened()) as mind:
        build.read(mind, "bees", found, description)
    build.draw(opened, drawer, workers=2)
    with closing(opened()) as mind:
        k, _ = build.publishing(mind, "bees", publisher="Will", out=out)
    k.dump(out)
    return k


def test_a_knodule_holds_what_its_sources_say(opened, tmp_path):
    k = _built(opened, [HIVES, SWARMS], tmp_path / "bees.json", Scripted())
    assert sorted(m["content"] for m in k.memories) == ["A Langstroth hive has movable frames.",
                                                        "A colony swarms when it outgrows its hive."]
    assert (k.name, k.version, k.description) == ("bees", 1, "How to keep bees: hives and swarms.")


def test_building_again_draws_nothing_unchanged_and_follows_the_version_before(opened, tmp_path):
    out = tmp_path / "bees.json"
    v1 = _built(opened, [HIVES, SWARMS], out, Scripted())
    drawer = Scripted()
    v2 = _built(opened, [HIVES, SWARMS], out, drawer, description=None)
    assert drawer.shown == [] and (v2.version, v2.follows) == (2, 1)
    assert {m["id"] for m in v2.memories} == {m["id"] for m in v1.memories}


def test_a_source_left_out_of_a_build_is_gone_and_what_only_it_said_leaves_the_knodule(opened, tmp_path):
    out = tmp_path / "bees.json"
    _built(opened, [HIVES, SWARMS], out, Scripted())
    with closing(opened()) as mind:
        done = build.read(mind, "bees", [HIVES], None)
    assert done.gone == {SWARMS.address: 1}
    v2 = _built(opened, [HIVES], out, Scripted(), description=None)
    assert [m["content"] for m in v2.memories] == ["A Langstroth hive has movable frames."]


def test_the_first_build_needs_a_description_of_what_the_knodule_holds(opened):
    with closing(opened()) as mind, pytest.raises(ValueError):
        build.read(mind, "bees", [HIVES], None)
