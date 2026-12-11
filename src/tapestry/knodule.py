"""Knodule: a topic published for other minds to mount, the way a skill is installed
(docs/primitives/KNODULE.md).

Rules this module enforces:
- A knodule carries facts, never their history: memories, how quickly each kind of thing
  changes, the associations among them and its topics' descriptions. Loading refuses anything
  else, so evidence, belief, episodes, anyone's words or other topics a memory was filed in
  can't travel inside one.
- Every memory is one fact in words of its own, with an identity it keeps across versions.
- A version says which version it follows and which earlier memories it replaces.
- A knodule's associations join only its own memories, and say which memories are associated, never
  how strongly: strength is one mind's use of a link, so a mounting mind starts each one fresh.
- A knodule is never written to by a mind that mounts it: nothing here changes a file once read.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from tapestry import belief
from tapestry.mind import topic_name

FORMAT = "tapestry-knodule/2"
# How many items each format's associations have. The first gave each the publisher's strength as a
# third, which is read and ignored.
_READS = {"tapestry-knodule/1": 3, FORMAT: 2}
_TOP = {"format", "name", "description", "publisher", "version", "follows", "published_at",
        "topics", "memories", "associations"}
_TOPIC = {"name", "description"}
_MEMORY = {"id", "content", "volatility", "topics", "replaces"}


class Invalid(ValueError):
    """What was given isn't a knodule this version can mount."""


@dataclass(frozen=True)
class Knodule:
    name: str
    description: str
    publisher: str            # who it says published it; nothing here verifies that
    version: int
    follows: int | None       # the version this one follows
    published_at: float
    topics: tuple[dict, ...]  # {"name": under the knodule's own topic ("" for that topic), "description"}
    memories: tuple[dict, ...]  # {"id", "content", "volatility", "topics", "replaces"}
    associations: tuple[tuple[str, str], ...]   # each pair once, in sorted order

    def as_dict(self) -> dict:
        return {"format": FORMAT, "name": self.name, "description": self.description,
                "publisher": self.publisher, "version": self.version, "follows": self.follows,
                "published_at": self.published_at, "topics": [dict(t) for t in self.topics],
                "memories": [dict(m) for m in self.memories],
                "associations": [list(a) for a in self.associations]}

    def dump(self, path: Path | str) -> None:
        Path(path).write_text(json.dumps(self.as_dict(), indent=1, ensure_ascii=False) + "\n")

    @classmethod
    def load(cls, path: Path | str) -> "Knodule":
        try:
            raw = json.loads(Path(path).read_text())
        except (OSError, ValueError) as e:
            raise Invalid(f"{path} can't be read as a knodule ({e})") from e
        return cls.parse(raw)

    @classmethod
    def parse(cls, raw: dict) -> "Knodule":
        try:
            return cls._parse(raw)
        except Invalid:
            raise
        except (ValueError, TypeError, KeyError) as e:
            raise Invalid(f"not a knodule this version can mount ({e})") from e

    @classmethod
    def _parse(cls, raw: dict) -> "Knodule":
        if not isinstance(raw, dict) or raw.get("format") not in _READS:
            raise Invalid(f"not a knodule this version reads (expected format {FORMAT!r})")
        if extra := set(raw) - _TOP:
            raise Invalid(f"a knodule carries facts, never {', '.join(sorted(extra))}")
        name = topic_name(str(raw.get("name") or ""))
        if "/" in name:
            raise Invalid(f"a knodule's name is one word, not {name!r}")
        version, follows = raw.get("version"), raw.get("follows")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise Invalid("a knodule's version is a whole number from 1")
        if follows is not None and (not isinstance(follows, int) or not 1 <= follows < version):
            raise Invalid("a knodule follows an earlier version, or none")
        if not str(raw.get("publisher") or "").strip():
            raise Invalid("a knodule names its publisher")
        topics = []
        for t in raw.get("topics") or []:
            if not isinstance(t, dict) or set(t) - _TOPIC:
                raise Invalid(f"a topic has a name and a description, got {t!r}")
            topics.append({"name": _under(t.get("name") or ""), "description": str(t.get("description") or "")})
        known_topics = {t["name"] for t in topics} | {""}
        memories, ids = [], set()
        for m in raw.get("memories") or []:
            if not isinstance(m, dict) or set(m) - _MEMORY:
                extra = sorted(set(m) - _MEMORY) if isinstance(m, dict) else m
                raise Invalid(f"a memory in a knodule carries only what it says, never {extra}")
            mid, content = str(m.get("id") or ""), str(m.get("content") or "").strip()
            if not mid or mid in ids:
                raise Invalid("every memory in a knodule has an identity of its own")
            if not content:
                raise Invalid(f"memory {mid} says nothing")
            vol = m.get("volatility")
            if vol is not None and vol not in belief.HALF_LIFE:
                raise Invalid(f"memory {mid} has an unknown volatility {vol!r}")
            where = [_under(t) for t in m.get("topics") or []]
            if missing := set(where) - known_topics:
                raise Invalid(f"memory {mid} is filed in {sorted(missing)}, which the knodule doesn't describe")
            ids.add(mid)
            memories.append({"id": mid, "content": content, "volatility": vol, "topics": where or [""],
                             "replaces": [str(r) for r in m.get("replaces") or []]})
        associations = set()
        for a in raw.get("associations") or []:
            if len(a) != _READS[raw["format"]]:
                raise Invalid(f"an association in a {raw['format']} knodule is {_READS[raw['format']]} items, not {a!r}")
            src, dst = a[:2]
            if src not in ids or dst not in ids:
                raise Invalid("a knodule's associations join only its own memories")
            associations.add(tuple(sorted((str(src), str(dst)))))
        return cls(name=name, description=str(raw.get("description") or "").strip(),
                   publisher=str(raw["publisher"]).strip(), version=version, follows=follows,
                   published_at=float(raw.get("published_at") or 0.0), topics=tuple(topics),
                   memories=tuple(memories), associations=tuple(sorted(associations)))


def _under(name: str) -> str:
    """A topic's name under the knodule's own topic: "" for that topic itself."""
    name = name.strip().strip("/")
    return topic_name(name) if name else ""
