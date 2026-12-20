"""Knodules a project names rather than holds: each is a file in a git repository, read at the ref the
project gives, on the machine of the session (docs/capabilities/SHARE.md, docs/interfaces/HOOKS.md).

A project's `.tapestry/knodules.toml` has a table for each, under the knodule's name:

    [style]
    github = "atlas-team/handbook"          # or git = "<any https or ssh address>"
    ref = "v3"                              # a tag, a branch or a whole commit hash; left out, the default branch
    path = ".tapestry/knodules/style.json"  # where it is there; this is where it is looked for when left out

git does the reading, so a private repository opens with whatever sign-in git already has here. A commit
never changes, so one read before is never asked for again. Anything else is asked for each time, and
when that fails, the copy read last is used and the failure is said.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

# The file comes with the repository, so it can't be let choose a transport that runs a command (ext::)
# or reads this machine's own files.
PROTOCOLS = "https:ssh"
WAIT = 8.0   # seconds for one knodule, all told: a session's start waits for it
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_KEYS = {"github", "git", "ref", "path"}


class Unread(Exception):
    """The knodule couldn't be read from its repository."""


@dataclass(frozen=True)
class Named:
    name: str
    url: str
    ref: str    # "" for the default branch
    path: str

    @classmethod
    def parse(cls, name: str, raw: object) -> "Named":
        if not isinstance(raw, dict) or not all(isinstance(v, str) for v in raw.values()):
            raise Unread("it needs a table of text: github or git, and ref and path if wanted")
        if extra := set(raw) - _KEYS:
            raise Unread(f"it takes {', '.join(sorted(_KEYS))}, not {', '.join(sorted(extra))}")
        if bool(raw.get("github")) == bool(raw.get("git")):
            raise Unread("it names its repository with either github or git")
        if raw.get("github") and not re.fullmatch(r"[\w.-]+/[\w.-]+", raw["github"]):
            raise Unread(f"github is \"owner/repository\", not {raw['github']!r}")
        ref = raw.get("ref", "")
        if "ref" in raw and not re.fullmatch(r"[^\s:*?\[\\^~]+", ref):
            raise Unread(f"{ref!r} is not a tag, a branch or a commit")
        return cls(name, raw.get("git") or f"https://github.com/{raw['github']}.git", ref,
                   raw.get("path") or f".tapestry/knodules/{name}.json")

    def __str__(self) -> str:
        return f"{self.name} ({self.url} at {self.ref or 'its default branch'})"


def carried(file: Path, kept: Path) -> list[dict]:
    """What each knodule `file` names holds, as share.from_place takes them. What was read is kept in `kept`."""
    try:
        tables = tomllib.loads(file.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        return [{"path": file.name, "error": f"it can't be read ({e})"}]
    if not tables:
        return []
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(lambda t: _carried(*t, kept), tables.items()))


def _carried(name: str, raw: object, kept: Path) -> dict:
    said = {"name": name, "path": name}
    try:
        named = Named.parse(name, raw)
        said["path"] = str(named)
        text, behind = read(named, kept)
        return {**said, "knodule": json.loads(text), **({"behind": behind} if behind else {})}
    except (Unread, OSError, ValueError) as e:
        return {**said, "error": f"it can't be read ({e})"}


def read(named: Named, kept: Path) -> tuple[str, str | None]:
    """The file as it is at the ref, and why the ref couldn't be asked for when this is the copy read last."""
    repo = kept / hashlib.sha256(named.url.encode()).hexdigest()[:24]
    here = "refs/tapestry/" + hashlib.sha256(named.ref.encode()).hexdigest()[:24]
    until = time.monotonic() + WAIT
    if not (repo / "HEAD").exists():
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, until, "init", "--quiet", "--bare")
    behind = None
    if not (_COMMIT.fullmatch(named.ref) and _holds(repo, until, here)):
        try:
            # Only this ref's newest commit, and no file until it is asked for.
            _git(repo, until, "fetch", "--quiet", "--no-tags", "--depth=1", "--filter=blob:none", "--end-of-options",
                 named.url, f"+{named.ref or 'HEAD'}:{here}")
        except Unread as e:
            if not _holds(repo, until, here):
                short = re.fullmatch(r"[0-9a-f]{7,39}", named.ref)
                raise Unread(f"{e}; a commit is named by its whole hash" if short else str(e)) from e
            behind = str(e)
            until = time.monotonic() + 1   # what is here already is read without waiting on the network
    return _git(repo, until, "cat-file", "blob", f"{here}:{named.path}"), behind


def _holds(repo: Path, until: float, ref: str) -> bool:
    try:
        _git(repo, max(until, time.monotonic() + 1), "rev-parse", "--quiet", "--verify", ref)
        return True
    except Unread:
        return False


def _git(repo: Path, until: float, *args: str) -> str:
    """One git command in `repo`, which never asks the person anything."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    env |= {"GIT_ALLOW_PROTOCOL": PROTOCOLS, "GIT_TERMINAL_PROMPT": "0", "SSH_ASKPASS_REQUIRE": "never", "LC_ALL": "C"}
    try:
        done = subprocess.run(["git", "--git-dir", str(repo), *args], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=max(until - time.monotonic(), 0.1),
                              start_new_session=True)
    except subprocess.TimeoutExpired:
        raise Unread("git took too long to answer") from None
    except OSError as e:
        raise Unread(f"git couldn't run ({e})") from e
    if done.returncode:
        raise Unread(" ".join(done.stderr.split()) or f"git {args[0]} failed")
    return done.stdout
