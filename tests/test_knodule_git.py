"""Knodules a project names in a git repository, and opening what a project carries
(docs/capabilities/SHARE.md, docs/interfaces/HOOKS.md)."""

import json
import subprocess

import pytest

from tapestry import knodule_git, share
from tapestry.hosts import claude_code as cc
from tapestry.knodule import FORMAT
from tapestry.mind import Mind
from tests.test_claude_code import hook, repo, temp_home  # noqa: F401
from tests.test_mind import toy_encode


def style(version, *says):
    return {"format": FORMAT, "name": "style", "description": "How code is written.", "publisher": "the team",
            "version": version, "follows": version - 1 or None, "published_at": 1_000.0 * version,
            "topics": [{"name": "", "description": "Style."}], "associations": [],
            "memories": [{"id": s, "content": s, "volatility": None, "topics": [""], "replaces": []} for s in says]}


class Upstream:
    """A repository elsewhere that publishes the knodule."""
    def __init__(self, root):
        self.root = root
        root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        self.git("config", "uploadpack.allowFilter", "true")

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=self.root,
                              check=True, capture_output=True, text=True).stdout.strip()

    def publish(self, k, tag=None):
        f = self.root / ".tapestry" / "knodules" / "style.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(k))
        self.git("add", ".")
        self.git("commit", "-q", "-m", f"v{k['version']}")
        if tag:
            self.git("tag", "-a", tag, "-m", tag)
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    monkeypatch.setattr(knodule_git, "PROTOCOLS", "file")
    return Upstream(tmp_path / "upstream")


def names(repo, upstream, **more):
    (repo / ".tapestry").mkdir(exist_ok=True)
    table = {"git": f"file://{upstream.root}", **more}
    (repo / ".tapestry" / "knodules.toml").write_text("[style]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in table.items()))


def start(repo, session="s1"):
    return hook("SessionStart", cwd=str(repo), session_id=session)["hookSpecificOutput"]["additionalContext"]


def held(repo):
    m = cc.open_mind(str(repo))
    try:
        return [(k["version"], k["topic"]) for k in share.mounted(m)]
    finally:
        m.close()


def opened(repo, session="s1"):
    return cc.state().open_topics.get(session, cc.project_topic(str(repo)))


@pytest.mark.parametrize("pin", ["tag", "commit"])
def test_a_place_carries_the_knodule_it_names_at_the_ref_it_names(repo, upstream, pin):
    commit = upstream.publish(style(1, "Use tabs."), tag="v1")
    upstream.publish(style(2, "Use spaces."))
    names(repo, upstream, ref={"tag": "v1", "commit": commit}[pin])
    assert "Mounted style v1 from this place in atlas/style" in start(repo)
    start(repo, "s2")
    assert held(repo) == [(1, "atlas/style")]


def test_a_place_that_names_no_ref_follows_the_newest(repo, upstream):
    upstream.publish(style(1, "Use tabs."))
    names(repo, upstream)
    start(repo)
    upstream.publish(style(2, "Use spaces."))
    assert "Mounted style v2" in start(repo, "s2")


def test_a_commit_read_before_is_never_asked_for_again(repo, upstream, monkeypatch):
    names(repo, upstream, ref=upstream.publish(style(1, "Use tabs.")))
    start(repo)
    ran, git = [], knodule_git._git
    monkeypatch.setattr(knodule_git, "_git", lambda repo, until, *a: ran.append(a[0]) or git(repo, until, *a))
    assert cc.carried(str(repo))[0]["knodule"]["version"] == 1
    assert ran and "fetch" not in ran


def test_a_named_knodule_that_cant_be_reached_says_so_and_the_copy_read_last_is_carried(repo, upstream):
    upstream.publish(style(1, "Use tabs."))
    names(repo, upstream)
    start(repo)
    upstream.root.rename(upstream.root.with_name("gone"))
    said = start(repo, "s2")
    assert "couldn't be looked up" in said and "no longer carries" not in said
    assert opened(repo, "s2") == ["atlas", "atlas/style"]


def test_a_named_knodule_never_read_says_why_and_mounts_nothing(repo, upstream):
    upstream.publish(style(1, "Use tabs."))
    for wrong in ({"ref": "v9"}, {"path": "nowhere.json"}, {"ref": "a b"}, {"github": "a/b"}, {"branch": "main"}):
        names(repo, upstream, **wrong)
        assert "couldn't be mounted" in start(repo), wrong
    (repo / ".tapestry" / "knodules.toml").write_text("[style")
    assert "knodules.toml" in start(repo)
    assert held(repo) == []


def test_a_name_that_isnt_the_knodules_own_is_refused(repo, upstream):
    upstream.publish(style(1, "Use tabs."))
    names(repo, upstream, path=".tapestry/knodules/style.json")
    f = repo / ".tapestry" / "knodules.toml"
    f.write_text(f.read_text().replace("[style]", "[taste]"))
    assert "what is there is the knodule 'style'" in start(repo) and held(repo) == []


def test_a_mounted_knodule_whose_ref_cant_be_read_is_still_carried_and_open(repo, upstream):
    upstream.publish(style(1, "Use tabs."))
    names(repo, upstream)
    start(repo)
    names(repo, upstream, ref="v9")
    said = start(repo, "s2")
    assert "couldn't be mounted" in said and "no longer carries" not in said
    assert opened(repo, "s2") == ["atlas", "atlas/style"]


def test_a_place_cant_have_a_command_run_by_naming_a_knodule(repo, tmp_path, monkeypatch):
    # Even where the person's own git is set to allow it.
    for k, v in {"COUNT": "1", "KEY_0": "protocol.allow", "VALUE_0": "always"}.items():
        monkeypatch.setenv(f"GIT_CONFIG_{k}", v)
    ran, here = tmp_path / "ran", Upstream(tmp_path / "upstream")
    here.publish(style(1, "Use tabs."))
    (repo / ".tapestry").mkdir()
    for url in (f"ext::touch {ran}", f"--upload-pack=touch {ran}", f"file://{here.root}", str(here.root)):
        (repo / ".tapestry" / "knodules.toml").write_text(f"[style]\ngit = {json.dumps(url)}\n")
        assert "couldn't be mounted" in start(repo), url
    assert not ran.exists() and held(repo) == []


def carries(repo, k):
    (repo / ".tapestry" / "knodules").mkdir(parents=True, exist_ok=True)
    (repo / ".tapestry" / "knodules" / "style.json").write_text(json.dumps(k))


def test_what_a_place_carries_is_open_there_wherever_it_is_mounted(repo, tmp_path):
    # Another project mounted it first, under its own topic.
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    for r in (other, repo):
        carries(r, style(1, "Use tabs."))
    start(other, "s0")
    assert held(repo) == [(1, "other/style")]
    assert "plus atlas, other/style" in start(repo)
    said = hook("UserPromptSubmit", cwd=str(repo), session_id="s1", prompt="Use tabs.")
    assert "Use tabs." in said["hookSpecificOutput"]["additionalContext"]


def test_a_carried_knodule_the_session_closed_stays_closed_when_it_resumes(repo):
    carries(repo, style(1, "Use tabs."))
    start(repo)
    assert opened(repo) == ["atlas", "atlas/style"]
    cc.state().open_topics.save("s1", "atlas", ["atlas"])
    start(repo)
    assert opened(repo) == ["atlas"]
    start(repo, "s2")
    assert opened(repo, "s2") == ["atlas", "atlas/style"]


def test_a_session_that_only_reads_has_what_its_place_carries_open(repo):
    from tapestry.served import Attached, Where
    carries(repo, style(1, "Use tabs."))
    start(repo)
    with_reading = Mind.reading(cc.mind_path(), encode=toy_encode, model_tag="toy")
    try:
        a = Attached(with_reading, cc.state(), name="m", draws=lambda: False, start_jobs=lambda q: None)
        said = a.session_start(Where(session="r", place="atlas", carries=tuple(cc.carried(str(repo)))))
    finally:
        with_reading.close()
    assert "plus atlas, atlas/style" in said
