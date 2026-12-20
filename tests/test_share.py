"""Knodules: a topic published from one mind and mounted read-only into others
(docs/primitives/KNODULE.md, docs/capabilities/SHARE.md)."""

import hashlib
import json
import sqlite3

import pytest

from tapestry import association, change, render, share
from tapestry.knodule import Invalid, Knodule
from tapestry.mind import Mind
from tests.test_mind import toy_encode


def _mind(path):
    return Mind(path, encode=toy_encode, model_tag="toy")


@pytest.fixture
def publisher(tmp_path):
    m = _mind(tmp_path / "publisher.db")
    m.topic("garden", "The garden: what grows where, and when to plant it.")
    m.topic("garden/pests", "Garden pests and what keeps them off.")
    m.topic("will", "Will himself.")
    yield m
    m.close()


@pytest.fixture
def mind(tmp_path):
    m = _mind(tmp_path / "mind.db")
    yield m
    m.close()


def _published(publisher, path, **kw):
    k, _ = share.publishing(publisher, "garden", publisher="Will", **kw)
    k.dump(path)
    return Knodule.load(path)


def _mounted(mind, k, topic=None):
    return share.mount(mind, k, share.mounting(mind, k, topic=topic))


def test_a_knodule_carries_facts_never_their_history(publisher, tmp_path):
    tomatoes = publisher.remember("Tomatoes go in the south bed after the last frost.", source="user",
                                  topics=["garden", "will"], volatility="stable")
    publisher.remember("Aphids are kept off the roses with soapy water.", source="agent",
                       topics=["garden/pests"], associate=[tomatoes])
    publisher.remember("Will's salary is in the finance sheet.", source="user", topics=["will"])
    publisher.confirm(tomatoes, source="user")
    k = _published(publisher, tmp_path / "garden.json")
    text = (tmp_path / "garden.json").read_text()
    assert [m["content"] for m in k.memories] == ["Tomatoes go in the south bed after the last frost.",
                                                  "Aphids are kept off the roses with soapy water."]
    assert "salary" not in text and "will" not in {t for m in k.memories for t in m["topics"]}
    for history in ("evidence", "source", "belief", "episode", "confirm", "user", "agent"):
        assert history not in json.loads(text) and f'"{history}"' not in text
    assert k.memories[0]["volatility"] == "stable" and len(k.associations) == 1


def test_a_knodule_refuses_anything_but_facts(publisher, tmp_path):
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    raw = _published(publisher, tmp_path / "g.json").as_dict()
    with pytest.raises(Invalid):
        Knodule.parse({**raw, "evidence": []})
    with pytest.raises(Invalid):
        Knodule.parse({**raw, "memories": [{**raw["memories"][0], "belief": 0.9}]})
    with pytest.raises(Invalid):
        Knodule.parse({**raw, "associations": [[raw["memories"][0]["id"], "elsewhere"]]})
    with pytest.raises(Invalid):
        Knodule.parse({**raw, "associations": [[raw["memories"][0]["id"], raw["memories"][0]["id"], 0.5]]})


def test_a_knodules_associations_say_which_memories_are_associated_never_how_strongly(publisher, mind, tmp_path):
    tomatoes = publisher.remember("Tomatoes go in the south bed after the last frost.", source="user",
                                  topics=["garden"])
    roses = publisher.remember("Aphids are kept off the roses with soapy water.", source="user",
                               topics=["garden"], associate=[tomatoes])
    publisher.strengthen([tomatoes, roses])
    k = _published(publisher, tmp_path / "g.json")
    assert [len(a) for a in json.loads((tmp_path / "g.json").read_text())["associations"]] == [2]
    _mounted(mind, k)
    (a, b) = (h.id for h in mind.recall("tomatoes south bed aphids roses", topics=["garden"], k=2))
    assert mind.associations(a)[b] == pytest.approx(association.BORN_STRENGTH, abs=1e-3)
    assert mind.associations(b)[a] == pytest.approx(association.BORN_STRENGTH, abs=1e-3)


def test_a_knodule_in_the_first_format_still_mounts_without_its_strengths(publisher, mind, tmp_path):
    tomatoes = publisher.remember("Tomatoes go in the south bed after the last frost.", source="user",
                                  topics=["garden"])
    publisher.remember("Aphids are kept off the roses with soapy water.", source="user",
                       topics=["garden"], associate=[tomatoes])
    raw = _published(publisher, tmp_path / "g.json").as_dict()
    first = {**raw, "format": "tapestry-knodule/1", "associations": [[*a, 0.9] for a in raw["associations"]]}
    _mounted(mind, Knodule.parse(first))
    strengths = [s for m in mind.memories(["garden"]) for s in mind.associations(m["id"]).values()]
    assert strengths and all(s == pytest.approx(association.BORN_STRENGTH, abs=1e-3) for s in strengths)


def test_a_mounted_knodule_is_a_topic_searched_only_when_opened(publisher, mind, tmp_path):
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    _mounted(mind, _published(publisher, tmp_path / "g.json"))
    assert mind.recall("where do tomatoes go") == []
    hits = mind.recall("where do tomatoes go", topics=["garden"])
    assert [h.content for h in hits] == ["Tomatoes go in the south bed after the last frost."]
    assert {t["name"]: t["description"] for t in mind.topics()}["garden"].startswith("The garden")


def test_a_knodules_memory_says_which_knodule_it_came_from(publisher, mind, tmp_path):
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    _mounted(mind, _published(publisher, tmp_path / "g.json"))
    [hit] = mind.recall("where do tomatoes go", topics=["garden"])
    assert hit.knodule == "garden v1" and "from knodule garden v1" in render.line(hit)


def test_a_knodules_say_so_is_evidence_from_its_publisher_and_never_more(publisher, mind, tmp_path):
    t = publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    for _ in range(3):
        publisher.confirm(t, source="user", episode=None)
    _mounted(mind, _published(publisher, tmp_path / "g.json"))
    [hit] = mind.recall("where do tomatoes go", topics=["garden"])
    assert hit.belief.origin == "knodule"
    assert hit.belief.p < publisher.belief(t).p
    assert hit.belief.p <= mind.belief(mind.remember("Peas climb the north fence.", source="agent")).p + 0.1


def test_a_knodule_that_cant_be_mounted_whole_leaves_nothing_behind(publisher, mind, tmp_path):
    # docs/primitives/CHANGE.md: a change that can't be made whole isn't made, so nothing of it is recorded.
    publisher.remember("Slugs stay away from copper tape.", source="user", topics=["garden/pests"])
    k = _published(publisher, tmp_path / "g.json")
    topics, plan = mind.topics(), share.mounting(mind, k)
    mind.db.execute("CREATE TRIGGER full BEFORE INSERT ON knodule_memories BEGIN SELECT RAISE(ABORT, 'disk is full'); END")
    with pytest.raises(sqlite3.IntegrityError, match="disk is full"):
        share.mount(mind, k, plan)
    assert mind.topics() == topics and change.log(mind) == [] and share.mounted(mind) == []
    mind.db.execute("DROP TRIGGER full")
    share.mount(mind, k, plan)
    assert [m["name"] for m in share.mounted(mind)] == [k.name]


def test_mounting_the_same_version_twice_mounts_it_once(publisher, mind, tmp_path):
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    k = _published(publisher, tmp_path / "g.json")
    _mounted(mind, k)
    assert share.mounting(mind, k).nothing
    _mounted(mind, k)
    assert len(mind.memories(["garden"])) == 1


def test_nothing_flows_from_a_mind_into_a_knodule_it_mounts(publisher, mind, tmp_path):
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    path = tmp_path / "g.json"
    k = _published(publisher, path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    _mounted(mind, k)
    [m] = mind.memories(["garden"])
    mind.confirm(m["id"], source="user")
    mind.remember("Tomatoes go in the west bed now.", source="user", topics=["garden"], supersedes=m["id"])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert len(publisher.memories(["garden"])) == 1


def test_a_newer_version_confirms_what_it_repeats_and_supersedes_what_it_replaces(publisher, mind, tmp_path):
    keep = publisher.remember("Peas climb the north fence.", source="user", topics=["garden"])
    old = publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    v1 = _published(publisher, tmp_path / "v1.json", now=1_000.0)
    _mounted(mind, v1)
    publisher.remember("Tomatoes go in the west bed after the last frost.", source="user",
                       topics=["garden"], supersedes=old)
    v2 = _published(publisher, tmp_path / "v2.json", follows=v1, now=2_000.0)
    assert v2.version == 2 and v2.follows == 1
    peas = next(m["id"] for m in mind.memories(["garden"]) if "Peas" in m["content"])
    checked = mind.belief(peas).last_checked
    plan = share.mounting(mind, v2)
    assert plan.repeated == [peas] and len(plan.replaced) == 1 and plan.withdrawn == []
    share.mount(mind, v2, plan)
    assert mind.belief(peas).last_checked > checked
    assert sorted(m["content"] for m in mind.memories(["garden"])) == [
        "Peas climb the north fence.", "Tomatoes go in the west bed after the last frost."]
    assert keep


def test_the_minds_links_to_a_replaced_memory_lead_to_its_replacement(publisher, mind, tmp_path):
    old = publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    v1 = _published(publisher, tmp_path / "v1.json")
    _mounted(mind, v1)
    [mounted] = mind.memories(["garden"])
    mine = mind.remember("Will's neighbour Sam lends the rototiller every April.", source="user",
                         associate=[mounted["id"]])
    publisher.remember("Tomatoes go in the west bed after the last frost.", source="user",
                       topics=["garden"], supersedes=old)
    share.mount(mind, *(lambda k: (k, share.mounting(mind, k)))(_published(publisher, tmp_path / "v2.json", follows=v1)))
    hits = {h.content: h for h in mind.recall("neighbour Sam", topics=["garden"])}
    assert hits["Tomatoes go in the west bed after the last frost."].brought_by == mine


def test_forgetting_a_knodules_memory_keeps_it_out_through_later_versions(publisher, mind, tmp_path):
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    v1 = _published(publisher, tmp_path / "v1.json")
    _mounted(mind, v1)
    [m] = mind.memories(["garden"])
    mind.forget(m["id"])
    publisher.remember("Peas climb the north fence.", source="user", topics=["garden"])
    plan = share.mounting(mind, _published(publisher, tmp_path / "v2.json", follows=v1))
    assert plan.skipped == 1
    share.mount(mind, Knodule.load(tmp_path / "v2.json"), plan)
    assert [m["content"] for m in mind.memories(["garden"])] == ["Peas climb the north fence."]


def test_removing_a_knodule_forgets_only_what_nothing_else_supports(publisher, mind, tmp_path):
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    publisher.remember("Peas climb the north fence.", source="user", topics=["garden"])
    _mounted(mind, _published(publisher, tmp_path / "g.json"))
    peas = next(m["id"] for m in mind.memories(["garden"]) if "Peas" in m["content"])
    mind.confirm(peas, source="user")
    own = mind.remember("The compost bin is behind the shed.", source="user", topics=["garden"])
    plan = share.removing(mind, "garden")
    assert plan.kept == [peas] and len(plan.forgotten) == 1
    share.remove(mind, plan)
    assert sorted(m["id"] for m in mind.memories(["garden"])) == sorted([peas, own])
    assert any(e["source"] == "knodule" for e in mind.evidence(peas))
    assert share.mounted(mind) == [] and mind.recall("compost bin shed", topics=["garden"])[0].knodule is None


def test_what_a_newer_version_no_longer_holds_is_withdrawn_unless_the_mind_supports_it(publisher, mind, tmp_path):
    # docs/capabilities/SHARE.md, docs/primitives/MEMORY.md: withdrawn and kept in history, never forgotten.
    tomatoes = publisher.remember("Tomatoes go in the south bed after the last frost.", source="user",
                                  topics=["garden"])
    peas = publisher.remember("Peas climb the north fence.", source="user", topics=["garden"])
    v1 = _published(publisher, tmp_path / "v1.json")
    _mounted(mind, v1)
    held = {m["content"][:4]: m["id"] for m in mind.memories(["garden"])}
    mind.confirm(held["Peas"], source="user")
    publisher.forget(tomatoes)
    publisher.forget(peas)
    publisher.remember("Beans go along the east wall.", source="user", topics=["garden"])
    v2 = _published(publisher, tmp_path / "v2.json", follows=v1)
    plan = share.mounting(mind, v2)
    assert plan.withdrawn == [held["Toma"]] and plan.kept == [held["Peas"]]
    share.mount(mind, v2, plan)
    assert not mind.current(held["Toma"]) and mind.content(held["Toma"]).startswith("Tomatoes")
    assert mind.current(held["Peas"]) and mind.recall("Peas fence", topics=["garden"])[0].knodule is None


def test_a_memory_an_earlier_version_withdrew_is_current_again_when_a_later_one_holds_it(publisher, mind, tmp_path):
    publisher.remember("Peas climb the north fence.", source="user", topics=["garden"])
    v1 = _published(publisher, tmp_path / "v1.json")
    v2 = Knodule.parse({**v1.as_dict(), "version": 2, "follows": 1, "memories": []})
    v3 = Knodule.parse({**v1.as_dict(), "version": 3, "follows": 2})
    _mounted(mind, v1)
    [peas] = [m["id"] for m in mind.memories(["garden"])]
    _mounted(mind, v2)
    assert not mind.current(peas)
    _mounted(mind, v3)
    assert mind.current(peas) and [m["id"] for m in mind.memories(["garden"])] == [peas]


def _carried(k, path="k.json"):
    return {"path": path, "knodule": k.as_dict()}


def test_a_places_knodules_are_mounted_under_the_places_topic(publisher, mind, tmp_path):
    # docs/capabilities/SHARE.md: mounted under the place's topic, and nowhere else.
    publisher.remember("Peas climb the north fence.", source="user", topics=["garden"])
    mind.topic("atlas", "The atlas project")
    told = share.from_place(mind, "atlas", [_carried(_published(publisher, tmp_path / "g.json"))])
    assert [(m["name"], m["topic"]) for m in share.mounted(mind)] == [("garden", "atlas/garden")]
    assert mind.memories(["garden"]) == [] and len(mind.memories(["atlas/garden"])) == 1
    assert len(told) == 1 and "garden v1" in told[0]


def test_a_place_mounts_only_a_newer_version_and_never_an_older_one(publisher, mind, tmp_path):
    publisher.remember("Peas climb the north fence.", source="user", topics=["garden"])
    v1 = _published(publisher, tmp_path / "v1.json")
    publisher.remember("Beans go along the east wall.", source="user", topics=["garden"])
    v2 = _published(publisher, tmp_path / "v2.json", follows=v1)
    mind.topic("atlas", "The atlas project")
    assert share.from_place(mind, "atlas", [_carried(v2)])
    assert share.from_place(mind, "atlas", [_carried(v2)]) == []
    told = share.from_place(mind, "atlas", [_carried(v1)])
    assert len(told) == 1 and "carries garden v1, but v2 is mounted" in told[0]
    assert share.mounted(mind)[0]["version"] == 2 and len(mind.memories(["atlas"])) == 2


def test_a_newer_version_in_a_place_goes_where_the_knodule_is_mounted_already(publisher, mind, tmp_path):
    publisher.remember("Peas climb the north fence.", source="user", topics=["garden"])
    v1 = _published(publisher, tmp_path / "v1.json")
    _mounted(mind, v1)
    mind.topic("atlas", "The atlas project")
    share.from_place(mind, "atlas", [_carried(_published(publisher, tmp_path / "v2.json", follows=v1))])
    assert [(m["topic"], m["version"]) for m in share.mounted(mind)] == [("garden", 2)]


def test_a_place_never_removes_a_knodule_and_says_when_it_no_longer_carries_one(publisher, mind, tmp_path):
    publisher.remember("Peas climb the north fence.", source="user", topics=["garden"])
    mind.topic("atlas", "The atlas project")
    share.from_place(mind, "atlas", [_carried(_published(publisher, tmp_path / "g.json"))])
    told = share.from_place(mind, "atlas", [])
    assert len(share.mounted(mind)) == 1 and len(mind.memories(["atlas/garden"])) == 1
    assert len(told) == 1 and "garden" in told[0] and "no longer carries" in told[0]


def test_a_knodule_a_place_carries_that_cant_be_read_says_so_and_mounts_nothing(publisher, mind, tmp_path):
    mind.topic("atlas", "The atlas project")
    told = share.from_place(mind, "atlas", [{"path": ".tapestry/knodules/bad.json", "error": "it can't be read"},
                                            {"path": ".tapestry/knodules/odd.json", "knodule": {"format": "nope"}}])
    assert share.mounted(mind) == [] and len(told) == 2
    assert ".tapestry/knodules/bad.json" in told[0] and ".tapestry/knodules/odd.json" in told[1]


def test_a_topic_with_a_knodule_mounted_in_it_cant_be_removed_from_under_it(publisher, mind, tmp_path):
    from tapestry import change
    publisher.topic("herbs", "The herb pots by the door.")
    publisher.remember("Basil wants the sunniest pot.", source="user", topics=["herbs"])
    _mounted(mind, share.publishing(publisher, "herbs", publisher="Will")[0])
    mind.topic("yard", "The yard.")
    with pytest.raises(change.Stale):
        change.move(mind, "herbs", "yard")


def test_the_tool_does_nothing_until_the_user_has_seen_it_and_agreed(publisher, mind):
    from tapestry import tools
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user",
                       topics=["garden", "will"])
    pub = tools.Session(publisher, [])
    seen = json.loads(pub.call("tapestry_knodule", {"action": "publish", "topic": "garden",
                                                    "publisher": "Will"}))
    assert seen["published"] is False and "knodule" not in seen
    assert seen["says"] == ["Tomatoes go in the south bed after the last frost."]
    k = json.loads(pub.call("tapestry_knodule", {"action": "publish", "topic": "garden", "publisher": "Will",
                                                 "confirmed": True}))["knodule"]
    s = tools.Session(mind, [])
    seen = json.loads(s.call("tapestry_knodule", {"action": "mount", "knodule": k}))
    assert seen["mounted"] is False and "not verified" in seen["publisher"] and mind.memories(["garden"]) == []
    assert json.loads(s.call("tapestry_knodule", {"action": "mount", "knodule": k, "confirmed": True}))["mounted"]
    assert [k["name"] for k in json.loads(s.call("tapestry_knodule", {}))["knodules"]] == ["garden"]
    seen = json.loads(s.call("tapestry_knodule", {"action": "remove", "name": "garden"}))
    assert seen["would_forget"] == ["Tomatoes go in the south bed after the last frost."]
    assert len(mind.memories(["garden"])) == 1
    json.loads(s.call("tapestry_knodule", {"action": "remove", "name": "garden", "confirmed": True}))
    assert mind.memories(["garden"]) == []


def test_the_viewer_shows_where_a_knodule_is_mounted_and_which_memories_came_from_it(publisher, tmp_path):
    from tapestry import viewer
    from tapestry.mind import Mind
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    path = tmp_path / "looked-at.db"
    m = _mind(path)
    _mounted(m, share.publishing(publisher, "garden", publisher="Will")[0])
    [mid] = [x["id"] for x in m.memories(["garden"])]
    m.close()
    v = viewer.Viewer(Mind.reading(path, encode=toy_encode, model_tag="toy"))
    topics = {t["name"]: t for t in v.status()["topics"]}
    assert topics["garden"]["knodule"].startswith("garden v1, published by Will")
    assert "knodule" not in topics["garden/pests"]
    assert v.memory(mid)["knodule"] == "garden v1"


def test_the_agents_topic_lists_say_where_a_knodule_is_mounted(publisher, mind, tmp_path):
    from tapestry import served, tools
    from tapestry.state import State
    publisher.remember("Tomatoes go in the south bed after the last frost.", source="user", topics=["garden"])
    _mounted(mind, _published(publisher, tmp_path / "g.json"))
    mind.topic("atlas", "The atlas project.")
    mind.remember("Atlas runs its tests with pytest.", source="user", topics=["atlas"])
    started = served.Attached(mind, State(mind.path), name="mine", draws=lambda: True,
                              start_jobs=lambda: None).session_start(served.Where("s1"))
    assert "- garden (knodule garden v1):" in started and "- atlas:" in started
    listed = {t["name"]: t for t in json.loads(tools.Session(mind, []).call("tapestry_topics", {}))["topics"]}
    assert listed["garden"]["knodule"] == "garden v1" and "knodule" not in listed["atlas"]
