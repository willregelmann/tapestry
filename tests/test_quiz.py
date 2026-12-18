"""Quizzing a knodule on its sources (docs/capabilities/QUIZ.md). The agent that answers is
Claude Code, which these tests stand in for; `tapestry knodule quiz` runs the real one."""

import json

import pytest

from tapestry import embed, quiz
from tapestry.build import Source
from tapestry.knodule import FORMAT, Knodule
from tests.test_mind import toy_encode

HIVES = Source("https://example.org/hives.md", "Hives", (("Hives", "A Langstroth hive has movable frames."),))
SWARMS = Source("https://example.org/swarms.md", "Swarms", (("Swarms", "A colony swarms when it outgrows its hive."),))
BEES = Knodule.parse({
    "format": FORMAT, "name": "bees", "description": "How to keep bees.", "publisher": "Will", "version": 1,
    "follows": None, "published_at": 1_000.0, "topics": [{"name": "", "description": "How to keep bees."}],
    "memories": [{"id": "a1", "content": "A Langstroth hive has movable frames.", "volatility": None,
                  "topics": [""], "replaces": []}], "associations": []})


class Writer:
    """Writes one question per source it is shown, from the source's own words."""

    def __init__(self):
        self.asked = []

    def ask(self, system, message, schema):
        self.asked.append(message)
        said = message.rsplit("\n", 1)[-1]
        return {"questions": [{"question": f"What does the source say? ({said})", "answer": said}]}


def test_questions_come_from_the_sources_and_are_kept_while_their_words_dont_change(tmp_path):
    kept, writer = tmp_path / "bees.questions.json", Writer()
    first = quiz.questions([HIVES, SWARMS], "How to keep bees.", 2, writer, kept)
    assert [q["source"] for q in first] == [HIVES.address, SWARMS.address] and len(writer.asked) == 2
    assert quiz.questions([HIVES, SWARMS], "How to keep bees.", 2, writer, kept) == first and len(writer.asked) == 2
    changed = Source(SWARMS.address, "Swarms", (("Swarms", "A colony swarms in spring."),))
    again = quiz.questions([HIVES, changed], "How to keep bees.", 2, writer, kept)
    assert len(writer.asked) == 3 and again[0] == first[0] and again[1]["answer"] == "A colony swarms in spring."


class Judge:
    """Grades by whether the reply contains the reference answer, and says a fact is held when the
    knodule's closest memories contain it."""

    def __init__(self, fails=False):
        self.fails = fails

    def ask(self, system, message, schema):
        if self.fails:
            raise RuntimeError("the judge timed out")
        ref = message.split("Reference answer: ", 1)[1].split("\n", 1)[0]
        if "held" in schema["properties"]:
            return {"held": ref in message.split("Facts:", 1)[1]}
        reply = message.split("Assistant's reply:\n", 1)[1]
        return {"grade": "correct" if ref in reply else "none"}


def test_a_grade_that_couldnt_be_given_is_an_error_never_correct():
    q = {"question": "What frames does a Langstroth hive have?", "answer": "movable"}
    assert quiz.grade(q, quiz.Answer("movable frames"), Judge(fails=True)).startswith("error")
    assert quiz.grade(q, quiz.Answer(error="claude gave no result"), Judge()).startswith("error")
    r = quiz.Result("bees", 1, [{"knodule": "error: the judge timed out", "closed": "none"},
                                {"knodule": "correct", "closed": "none"}])
    assert r.count("knodule") == {"correct": 1, "wrong": 0, "none": 0, "errors": 1} and r.added() == 1


def test_the_agent_answering_reaches_only_its_throwaway_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TAPESTRY_HOME", "/home/will/.tapestry")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_SERVER", "https://tapestry.example.org")
    env = quiz._env(tmp_path / "home")
    assert env["TAPESTRY_HOME"] == str(tmp_path / "home") and "CLAUDE_PLUGIN_OPTION_SERVER" not in env


@pytest.fixture
def toy(monkeypatch):
    monkeypatch.setattr(embed, "Encoder", lambda: toy_encode)
    monkeypatch.setattr(embed, "MODEL_TAG", "toy")


def test_a_miss_says_whether_the_knodule_held_the_answer(tmp_path, toy, monkeypatch):
    monkeypatch.setattr(quiz, "answer", lambda room, n, q, model: quiz.Answer("I don't know."))
    monkeypatch.setattr(quiz, "closed_book", lambda root, n, q, model: quiz.Answer("I don't know."))
    qs = [{"question": "What frames does a Langstroth hive have?", "answer": "A Langstroth hive has movable frames.",
           "source": HIVES.address},
          {"question": "When does a colony swarm?", "answer": "A colony swarms when it outgrows its hive.",
           "source": SWARMS.address}]
    result = quiz.run(BEES, qs, answerer="toy", judge=Judge(), workers=1)
    assert [(r["knodule"], r["held"]) for r in result.rows] == [("none", True), ("none", False)]


def test_a_quiz_changes_no_knodule(tmp_path, toy, monkeypatch):
    path = tmp_path / "bees.json"
    BEES.dump(path)
    before = path.read_bytes()
    monkeypatch.setattr(quiz, "answer", lambda room, n, q, model: quiz.Answer("movable frames"))
    quiz.run(Knodule.load(path), [{"question": "?", "answer": "movable", "source": HIVES.address}],
             answerer="toy", judge=Judge(), closed=False, workers=1)
    assert path.read_bytes() == before and json.loads(before)["version"] == 1
