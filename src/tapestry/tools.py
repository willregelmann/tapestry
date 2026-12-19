"""The agent's tools, identical in every host (docs/interfaces/TOOLS.md).

Hosts expose these however they expose tools (Hermes provider tools, an MCP
server for Claude Code and the Agent SDK) and pass calls through here. Every
result is JSON. Failures say what did and didn't happen, so an error can never
be read as "memory holds nothing".
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Callable

from tapestry import belief, change, consolidate, draw, introspect, render, said, share, sources, working
from tapestry.knodule import Invalid, Knodule
from tapestry.episode import Episode
from tapestry.memory import NotCurrent
from tapestry.mind import Mind
from tapestry.recall import RecallFailed
from tapestry.topic import GENERAL, within

_TOPICS_ARG = {"type": "array", "items": {"type": "string"},
               "description": "Topics to search alongside the general topic and the "
                              "session's open ones, e.g. [\"finance\"]. See tapestry_topics."}

NOTED = ("user", "agent", "tool", "web", said.SOMEONE)   # who a note can come from

# Recall output has to fit the agent's budget (docs/interfaces/TOOLS.md).
MAX_LIMIT = 20

SCHEMAS = [
    {"name": "tapestry_recall",
     "description": "Search your long-term memory. Use it when an answer could depend on what you "
                    "know about the user, the people around them or their work and what you were "
                    "shown doesn't cover it; when a hint says more memories match or names a topic; "
                    "and before telling the user you don't know something about them. It searches "
                    "the general topic, the topics open in this session and any you name; a topic "
                    "that isn't open is searched only when named. Results carry the same labels as "
                    "the memories shown before a prompt. Nothing found means nothing in the topics "
                    "searched, not that nothing is remembered.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "What to recall, in plain language."},
         "topics": _TOPICS_ARG,
         "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": MAX_LIMIT,
                   "description": f"Maximum memories, 1 to {MAX_LIMIT}."}},
         "required": ["query"]}},
    {"name": "tapestry_why",
     "description": "Show the evidence behind a memory: who said it, when, which topics it was "
                    "filed under, and what has superseded it since. Use it when two memories "
                    "disagree, or before relying on one for something that matters. A memory you "
                    "recalled by naming a topic needs that topic named here too.",
     "parameters": {"type": "object", "properties": {
         "memory": {"type": "integer", "description": "The #number of a recalled memory."},
         "topics": _TOPICS_ARG},
         "required": ["memory"]}},
    {"name": "tapestry_note",
     "description": "Remember a fact now, rather than leaving it to be drawn once the conversation "
                    "goes quiet. Use it when the user asks you to remember something, when they correct "
                    "or update something you recalled (pass that memory's #number as supersedes), "
                    "or when you reach a conclusion worth knowing in a later conversation. When you "
                    "asked the user whether a memory is still true and they said it is, pass it as "
                    "confirms, with no content. Write "
                    "one fact as a standalone statement that makes sense without this conversation, "
                    "and file it under the topics where it matters. Not for what only matters to "
                    "this conversation. If your host has a memory of its own, prefer this one: a "
                    "fact kept only there has no source, topic or belief.",
     "parameters": {"type": "object", "properties": {
         "content": {"type": "string", "description": "The memory, as a standalone statement."},
         "topics": {**_TOPICS_ARG, "description":
                    "Where to file it, e.g. [\"will\", \"finance\"]. Omit to file it where this "
                    "session happens (its project); pass [] for the general topic, which "
                    "every session searches."},
         "source": {"type": "string", "enum": list(NOTED),
                    "description": "Who it came from: 'user' only for what the user said, "
                                   "'agent' for what you concluded or restated, 'tool' or "
                                   "'web' for what those reported, 'someone' for what another "
                                   "person or agent said."},
         "who": {"type": "string", "description": "With source 'someone', their name."},
         "volatility": {"type": "string", "enum": list(belief.HALF_LIFE), "description":
                        "How quickly this kind of thing changes, which sets how fast belief in "
                        "it fades without new evidence: immutable (a name), stable, preference, "
                        "project (a plan), transient (what you're in the middle of). Omit if unsure."},
         "supersedes": {"type": "integer", "description":
                        "The #number of a recalled memory this note corrects or replaces. "
                        "That memory stops being recalled; tapestry_why still shows it. "
                        "Saying 'this replaces...' in the text doesn't do this."},
         "builds_on": {"type": "array", "items": {"type": "integer"}, "description":
                       "The #numbers of recalled memories this note adds to or depends on, "
                       "so recalling one brings the other to mind."},
         "confirms": {"type": "integer", "description":
                      "The #number of a memory you asked the user about, when they said it is "
                      "still true. Nothing new is saved: their answer is recorded against it. Only "
                      "for a real answer from the user, never for silence or your own use of a "
                      "memory. When they say it changed, save what is true now with supersedes."}},
         "required": ["source"]}},
    {"name": "tapestry_read",
     "description": "Have a source read into your long-term memory: a web page, a wiki article, an "
                    "arXiv paper or a PDF, by its address. Use it for a source worth learning from in "
                    "full; you choose what to read, and Tapestry does the reading, so you don't need "
                    "to note what it says yourself. It is read now, and you are told its title and "
                    "how many passages it has, or why it can't be read. Everything it says that is "
                    "worth knowing about the topic it was read for is then drawn into memory, each fact "
                    "citing the source: now, by a subagent that draws it with tapestry_draw, or else once "
                    "this conversation goes quiet. Until it is drawn recall won't find it.",
     "parameters": {"type": "object", "required": ["url"], "properties": {
         "url": {"type": "string", "description": "The source's address."},
         "review": {"type": "boolean", "default": False, "description":
                    "True only when the user asked to review the sources before they are learned: the "
                    "reading is held, and nothing draws it until tapestry_commit keeps it."},
         "topic": {"type": "string", "description": "The topic it is read for, whose description "
                   "says what is worth keeping, and where what it teaches is filed. Omit for where "
                   "this session happens; \"general\" for the general topic."}}}},
    {"name": "tapestry_commit",
     "description": "Keep or discard readings held for the user's review (tapestry_read with review), "
                    "once the user has said which. A kept reading is drawn like any other; a discarded "
                    "one goes unread, and nothing is drawn from it.",
     "parameters": {"type": "object", "properties": {
         "keep": {"type": "array", "items": {"type": "string"}, "description": "Readings to keep, as tapestry_read named them."},
         "discard": {"type": "array", "items": {"type": "string"}, "description": "Readings to discard."}}}},
    {"name": "tapestry_draw",
     "description": "Draw a reading into memory now, one window of passages at a time, so recall finds "
                    "what it says in this conversation. For a subagent given a reading to draw. Call it "
                    "with the reading: it claims it, and gives instructions and the first window. Answer "
                    "each window by calling it again with the reading, the claim, the window and the "
                    "facts; Tapestry checks and keeps them and gives the next window, until it says the "
                    "reading is drawn.",
     "parameters": {"type": "object", "required": ["reading"], "properties": {
         "reading": {"type": "string", "description": "The reading, as tapestry_read named it."},
         "claim": {"type": "string", "description": "The claim the first call gave."},
         "window": {"type": "integer", "description": "The window being answered, as given."},
         "facts": {"type": "array", "items": draw.READ_FACT, "description":
                   "The facts drawn from that window, as its instructions say."},
         "drawer": {"type": "string", "description": "The model drawing, such as haiku, kept with what it draws."}}}},
    {"name": "tapestry_forget",
     "description": "Forget a memory completely, when the user asks you to: its evidence, its "
                    "associations and anything inferred only from it go too, and it can't be "
                    "undone. Call it first without confirmed to see what would go, tell the user, "
                    "and call it again with confirmed=true only after they agree.",
     "parameters": {"type": "object", "properties": {
         "memory": {"type": "integer", "description": "The #number of a recalled memory."},
         "confirmed": {"type": "boolean", "default": False,
                       "description": "True only once the user has agreed to forget it."},
         "topics": _TOPICS_ARG},
         "required": ["memory"]}},
    {"name": "tapestry_working",
     "description": "Working memory: what you are keeping in view for now, such as today's to-do "
                    "list, what you are waiting on, or where a piece of work was left. It is shown "
                    "at the start of every session that searches its topic, without being looked "
                    "for, until you rewrite or remove it or its end passes. Use it only for what "
                    "has to outlast this session: what matters only within this session doesn't "
                    "belong here, and a lasting fact belongs in tapestry_note. It is not a memory: "
                    "it is never believed, recalled or kept once gone. Rewrite it as things "
                    "change, and remove it when it's done or stale.",
     "parameters": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "write", "rewrite", "remove"], "default": "list"},
         "id": {"type": "string", "description": "For rewrite and remove: its handle, such as \"w3\"."},
         "content": {"type": "string", "description": "For write and rewrite: what it says, whole. "
                     "A rewrite replaces everything it said."},
         "topic": {"type": "string", "description": "For write: the topic it is shown in. Omit for "
                   "the general topic, where it is shown in every session."},
         "until": {"type": "string", "description": "For write and rewrite: when it ends, as a day "
                   "(\"2026-11-20\", meaning the end of that day) or a time (\"2026-11-20T17:00\"). "
                   "Omit on write for no end. Omit on rewrite to leave its end where it was; "
                   "\"never\" takes the end away."}}}},
    {"name": "tapestry_topics",
     "description": "List the topics at the top with their descriptions (never their contents), or "
                    "the topics under one you name; open or close one for the rest of this session; "
                    "or describe one, which creates it when it doesn't exist yet. A topic can sit "
                    "under another, named with a "
                    "slash (\"atlas/billing\"): searching or opening a topic covers everything "
                    "under it, and never what is above or beside it. A topic is a boundary on "
                    "what is searched, not a category: make one only where a session would want "
                    "what is inside without what is beside it. That is a new person, subject or "
                    "project that keeps coming up, or under an existing topic a part of it that "
                    "is wanted without the rest. Kinds of thing asked about together stay in one "
                    "topic however different they are, since splitting them means opening them "
                    "all every time; recall sorts within a topic. Describe what a topic will hold "
                    "so it can be found without opening it. Move gives a topic and everything "
                    "under it a new name, which is where it sits (\"billing\" to "
                    "\"atlas/billing\"), or onto a topic that exists, which takes in what it "
                    "holds. It changes what every later session finds, so the first call only "
                    "says what would change: tell the user and ask before confirming.",
     "parameters": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "open", "close", "describe", "move"],
                    "default": "list"},
         "topic": {"type": "string", "description": "Topic name, for open, close, describe or "
                   "move. For list: the topic whose topics to list."},
         "to": {"type": "string", "description": "For move: the topic's new name, or the "
                "existing topic that takes it in."},
         "confirmed": {"type": "boolean", "default": False, "description": "For move: true "
                       "only after the user has seen what would change and agreed."},
         "reason": {"type": "string", "description": "Why, in a few words. Kept with the change "
                    "so it can be understood, and undone, later."},
         "description": {"type": "string", "description": "For describe: what the topic "
                         "holds, in one line, so it can be found without opening it."}}}},
    {"name": "tapestry_file",
     "description": "Change where memories you already hold are filed: add them to topics, take "
                    "them out, or both, each change recorded as evidence. For a memory in the "
                    "wrong topic, in the general topic when it matters only somewhere, or in a "
                    "topic above the one it belongs to. A memory taken out of its last topic is "
                    "in the general topic, which every session searches, so take one out only "
                    "when that is meant or another topic is added. Says nothing new: use "
                    "tapestry_note for that.",
     "parameters": {"type": "object", "required": ["memories"], "properties": {
         "memories": {"type": "array", "items": {"type": "integer"},
                      "description": "The memories' #numbers. Each must be in the general topic, "
                                     "an open topic, or a topic named in remove."},
         "add": {"type": "array", "items": {"type": "string"}, "description": "Topics to file them in."},
         "remove": {"type": "array", "items": {"type": "string"},
                    "description": "Topics to take them out of."},
         "reason": {"type": "string", "description": "Why, in a few words. Kept with the change "
                    "so it can be understood, and undone, later."}}}},
    {"name": "tapestry_associate",
     "description": "Link two memories you already hold, so recalling one brings the other to "
                    "mind, or strengthen or weaken what links them. For memories that belong "
                    "together but share no words, which a search for one would never find the "
                    "other by; memories that say similar things are found together anyway. When "
                    "there is something to say about how they relate, note that instead with "
                    "tapestry_note and builds_on: it links them and says why in words that can "
                    "be recalled. Recorded with your reason, and it can be undone.",
     "parameters": {"type": "object", "required": ["memories", "reason"], "properties": {
         "memories": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2,
                      "description": "The two memories' #numbers. Both must be in topics this "
                                     "session searches, or named in topics."},
         "how": {"type": "string", "enum": ["link", "strengthen", "weaken"], "default": "link"},
         "reason": {"type": "string", "description": "Why these two belong together, or don't. "
                    "Required: nothing else records why recall goes from one to the other."},
         "topics": _TOPICS_ARG}}},
    {"name": "tapestry_changes",
     "description": "The record of what you have deliberately changed in your memory: topics "
                    "created, described, moved or merged, memories refiled, associations made "
                    "or adjusted. List the latest, or undo one change or everything a session "
                    "changed. Undoing puts back what was there and is itself a change, so it "
                    "can be undone in turn; it refuses, and says why, where memory has moved on "
                    "since. Notes, corrections and forgetting are not here: a note is corrected "
                    "by superseding it, and forgetting can't be undone.",
     "parameters": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "undo"], "default": "list"},
         "change": {"type": "integer", "description": "For undo: the change's number."},
         "session": {"type": "string", "description": "A session's id, as a listed change or the "
                     "list's this_session gives it. For undo: undo everything that session "
                     "changed that still stands. For list: only that session's changes."},
         "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
         "reason": {"type": "string", "description": "Why, in a few words. Kept with the change "
                    "so it can be understood, and undone, later."}}}},
    {"name": "tapestry_knodule",
     "description": "Knodules: a whole topic published for other minds to mount, the way a "
                    "skill is installed, and mounted read-only here as a topic of its own. Use it only "
                    "when the user asks to publish, mount, update or remove one, never on your own. "
                    "Every action but list first says what it would do (for publish, every memory "
                    "that would go; for mount, what it would add, replace and withdraw; for remove, "
                    "what would be forgotten): tell "
                    "the user, and call again with confirmed=true only after they agree. A "
                    "knodule's memories are believed only as far as another agent's word, and "
                    "always say which knodule they came from.",
     "parameters": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "publish", "mount", "remove"], "default": "list"},
         "topic": {"type": "string", "description": "For publish: the topic to publish, with what is "
                   "under it. For mount: the topic to mount it in, if not its own name."},
         "knodule": {"type": "object", "description": "For mount: the knodule, whole, as publish "
                     "gave it, or a newer version of one mounted already."},
         "publisher": {"type": "string", "description": "For publish: who it says published it, as "
                       "the user wants to be named."},
         "name": {"type": "string", "description": "For publish: its name, if not the topic's. For "
                  "remove: the mounted knodule's name."},
         "follows_knodule": {"type": "object", "description": "For publish: the version this one "
                             "follows, whole, so its memories keep their identities and "
                             "replacements are named."},
         "confirmed": {"type": "boolean", "default": False,
                       "description": "True only once the user has seen what it would do and agreed."}}}},
    {"name": "tapestry_introspect",
     "description": "Look at your memory as a whole instead of searching it: topics that hold "
                    "much the same or almost nothing, memories filed apart from everything they "
                    "resemble, memories that say the same thing or are doubted, and "
                    "memories that are alike but were never associated. It reads every topic, "
                    "open or not, so use it only when the user asks you to look over or tidy "
                    "your memory. Counted from what is stored, with no judgment: each thing it "
                    "lists is a place to look, not a finding. With no section it gives only how "
                    "much each section found; ask for one section at a time.",
     "parameters": {"type": "object", "properties": {
         "section": {"type": "string", "enum": list(introspect.SECTIONS),
                     "description": "Which part to list. Omit for the counts alone."},
         "topic": {"type": "string", "description": "Look only inside this topic and what is under "
                   "it. With section \"topics\": what this one topic typically holds, to "
                   "describe it from."},
         "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 30,
                   "description": "How many of each kind to list."}}}},
]

# The arguments that hold a whole knodule.
KNODULE_CONTENT = ("knodule", "follows_knodule")
_KNODULE_ARGS = {a for t in SCHEMAS if t["name"] == "tapestry_knodule" for a in t["parameters"]["properties"]}


class Refused(Exception):
    """What was asked can't be done, in words for whoever asked: why, and that nothing was."""


class Session:
    """What a tool call needs: the mind, the session's open topics, the place it happens
    in, and its episode when the host keeps one."""

    def __init__(self, mind: Mind, open_topics: list[str], *,
                 place: str | None = None, episode: Episode | None = None,
                 on_change: Callable[[list[str]], None] | None = None,
                 by: str = "agent",
                 read: Callable[[str], dict] = lambda url: sources.read(url)) -> None:
        self.mind = mind
        self.by = by          # who makes the calls: the agent, or the owner in the viewer
        self.open = open_topics
        self.place = place
        self.episode = episode
        self._changed = on_change
        self._read_source = read

    def searched(self, extra: list[str] = ()) -> list[str]:
        """What this session sees besides the general topic: its open topics, and any
        named for one lookup."""
        return list(dict.fromkeys([*self.open, *extra]))

    def call(self, name: str, args: dict[str, Any] | None) -> str:
        args = args or {}
        try:
            return json.dumps(self._call(name, args))
        except RecallFailed as e:
            return json.dumps({"error": f"recall failed ({e}); no memories were searched"})
        except Refused as e:
            return json.dumps({"error": str(e)})
        except NotCurrent as e:
            return json.dumps({"error": f"{e}; nothing was changed"})
        except Exception as e:
            why = "this key reads only" if self.mind.refused(e) else f"{type(e).__name__}: {e}"
            return json.dumps({"error": f"{why}; nothing was changed"})

    def _kept(self, topics: list[str]) -> list[str]:
        """The working memory of these topics and what is under them, as it's shown."""
        now = time.time()
        return [render.working_line(w, now) for w in working.held(self.mind, topics, now=now)]

    def _logged(self, args: dict[str, Any]) -> dict:
        """What every change this session makes is recorded with."""
        return {"reason": str(args.get("reason") or ""), "session": self.episode.id if self.episode else None,
                "by": self.by}

    def _unknown(self, names: list[str]) -> list[str]:
        known = {t["name"] for t in self.mind.topics()}
        return [n for n in names if n not in known]

    def _topics(self, names: Any, nothing: str = "nothing was changed") -> list[str]:
        """The topics a call names, all of which exist."""
        names = list(names or [])
        if missing := self._unknown(names):
            raise Refused(f"no topic {', '.join(missing)}; {nothing}. tapestry_topics lists the ones that exist.")
        return names

    def _seen(self, refs: list, what: str, topics: list[str], nothing: str = "nothing was changed", *,
              named_in: str = "topics") -> list[int]:
        """The memories a call gives as `what`, all of which this session can see, with the `topics`
        it names in `named_in` searched for this one call. One it can't see gets the same answer as
        one that doesn't exist, so a topic that isn't searched leaves no trace (docs/primitives/TOPIC.md)."""
        ids = [self._memory_id(r) for r in refs]
        if None in ids:
            raise Refused(f"{what} takes memories by #number, got {', '.join(map(repr, refs))}; {nothing}")
        if hidden := [m for m in ids if not self.mind.visible(m, self.searched(topics))]:
            if forgotten := [m for m in hidden if self.mind.was_forgotten(m)]:
                raise Refused(f"already forgotten: {', '.join(f'#{m}' for m in forgotten)}; {nothing}")
            raise Refused(f"no memory {', '.join(f'#{m}' for m in hidden)} in the topics searched; if it's filed in "
                          f"another, name that one in {named_in} or open it; {nothing}")
        return ids

    def _read(self, args: dict) -> dict:
        """Read a source the agent chose, now, as a reading of this session
        (docs/primitives/EPISODE.md). It waits for the next background run."""
        if self.episode is None:
            return {"error": "a source is read for a session, and this one keeps no episode; nothing was read"}
        url = str(args.get("url") or "").strip()
        topic = (args.get("topic") or "").strip() or self.place or GENERAL
        if topic != GENERAL and self._unknown([topic]):
            return {"error": f"no topic {topic!r}; describe it first with tapestry_topics, saying what "
                             "is worth keeping from what you'll read. Nothing was read."}
        try:
            page = self._read_source(url)
        except sources.Unreadable as e:
            return {"error": f"{e}; nothing was read"}
        held = args.get("review") is True
        ep = Episode.read(self.mind, self.episode.id, address=page["url"], title=page["title"],
                          topic=topic, place=self.place, passages=page["sections"], held=held)
        note = ("Held for review: nothing draws it until tapestry_commit keeps it, once the user has said which "
                "sources to keep." if ep.held else
                "Read. A subagent can draw it into memory now with tapestry_draw; otherwise it's drawn once this "
                "conversation goes quiet. Recall won't find it until it's drawn.")
        return {"read": page["title"], "url": page["url"], "passages": len(page["sections"]),
                "topic": topic, "reading": ep.id, "held": ep.held, "note": note}

    def _reading(self, ref: Any, nothing: str) -> Episode:
        """The reading a call names."""
        rid = str(ref or "").strip()
        row = self.mind.db.execute("SELECT kind FROM episodes WHERE id=?", (rid,)).fetchone()
        if row is None or row[0] != "reading":
            raise Refused(f"no reading {rid!r}; {nothing}")
        return Episode._load(self.mind, rid)

    def _commit(self, args: dict) -> dict:
        """Keep or discard readings held for review (docs/primitives/EPISODE.md)."""
        nothing = "nothing was kept or discarded"
        keep, discard = list(args.get("keep") or []), list(args.get("discard") or [])
        if not keep and not discard:
            return {"error": f"name readings to keep or discard; {nothing}"}
        if set(keep) & set(discard):
            return {"error": f"a reading can't be both kept and discarded; {nothing}"}
        readings = [(self._reading(r, nothing), r in keep) for r in [*keep, *discard]]
        if drawn := [ep.address for ep, kept in readings if not kept and not ep.held]:
            return {"error": f"already committed, so it can't be discarded: {', '.join(drawn)}; {nothing}"}
        with self.mind.transaction():
            for ep, kept in readings:
                ep.commit() if kept else ep.discard()
        return {"kept": [ep.id for ep, kept in readings if kept],
                "discarded": [ep.id for ep, kept in readings if not kept],
                "note": "Kept readings can be drawn now with tapestry_draw, or wait for the background job."}

    def _draw(self, args: dict) -> dict:
        """Draw a reading now, a window at a time, for a subagent in this session
        (docs/capabilities/CONSOLIDATE.md). The subagent proposes; what it proposes goes through the
        same checks as what the background job draws."""
        ep = self._reading(args.get("reading"), "nothing was drawn")
        if ep.held:
            return {"error": "this reading is held for review; tapestry_commit keeps it first. Nothing was drawn."}
        claim = str(args.get("claim") or "").strip()
        drawer = "".join(c for c in str(args.get("drawer") or "") if c.isalnum() or c in "-._")[:40] or "unnamed"
        recorded = None
        if not claim:
            claim = f"agent:{drawer}:{uuid.uuid4().hex[:12]}"
            if not ep.claim(claim):
                return {"error": f"{ep.address} is being drawn by {ep.claimed_by() or 'someone else'}; "
                                 "nothing was drawn. Leave it to them."}
        else:
            if not ep.claim(claim):
                return {"error": "this claim has run out and another holds the reading now; nothing was "
                                 "recorded. Stop drawing it."}
            shown = consolidate.next_window(self.mind, ep)
            if shown is None or args.get("window") != shown.through:
                return {"error": "that window isn't the one waiting to be drawn, so nothing was recorded.",
                        **self._window(ep, claim, shown)}
            reasoner = f"subagent:{claim.split(':')[1]}"
            recorded = consolidate.record_window(self.mind, ep, shown, args.get("facts") or [], reasoner=reasoner)
            if recorded["refused"] and len(recorded["refused"]) == recorded["proposed"]:
                # Nothing was drawn from these passages, so they still wait: for this drawer to answer
                # again, or for the job once the claim runs out.
                return {"error": "every fact was refused, so nothing was recorded and this window still waits. "
                                 "Answer it again with the facts put right, or with an empty list if it says "
                                 "nothing worth keeping.",
                        "refused": recorded["refused"], **self._window(ep, claim, shown)}
            ep.mark_drawn(shown.through)
        out = self._window(ep, claim, consolidate.next_window(self.mind, ep))
        return {**({"recorded": recorded} if recorded else {}), **out}

    def _window(self, ep: Episode, claim: str, shown) -> dict:
        """The window to draw next, or the reading finished when none is left."""
        if shown is None:
            withdrawn = consolidate.finish_reading(self.mind, ep)
            ep.release(claim)
            return {"drawn": True, "reading": ep.id, "withdrawn": withdrawn,
                    "note": "The reading is drawn: recall finds what it says now. Stop here."}
        return {"reading": ep.id, "claim": claim, "window": shown.through, **draw.read_window(**shown.asked)}

    def _confirm(self, args: dict) -> dict:
        """Record the user's answer that a memory is still true, with nothing else asked of the
        same note."""
        if args.get("source") not in (None, "user"):
            return {"error": "a confirmation is the user's answer: source is 'user'. Nothing recorded."}
        if (args.get("content") or "").strip() or args.get("supersedes") is not None:
            return {"error": "confirms records that the memory is still true, so it takes no content "
                             "or supersedes; to save what changed, note it with supersedes instead. "
                             "Nothing recorded."}
        names = [self.place] if args.get("topics") is None and self.place else self._topics(args.get("topics"))
        [mid] = self._seen([args["confirms"]], "confirms", names)
        self.mind.confirm(mid, source="user_confirmed", episode=self.episode.id if self.episode else None)
        return {"recorded": "confirmed", "memory": mid, "belief": self._belief(mid)}

    def _belief(self, memory_id: int) -> dict:
        b = self.mind.belief(memory_id)
        return {"label": b.label, "because": belief.why(b, time.time())}

    def _knodule(self, args: dict) -> dict:
        """Publish, mount or remove a knodule, only once the user has seen what it would do
        (docs/capabilities/SHARE.md). This may run on a machine that only serves the mind, so it
        takes and gives what a knodule holds, and never opens a file."""
        if extra := set(args) - _KNODULE_ARGS:
            return {"error": f"a knodule is passed whole here, and this takes no {', '.join(sorted(extra))}; "
                             "nothing was changed"}
        action, confirmed = args.get("action") or "list", args.get("confirmed") is True
        says = lambda ids: [self.mind.content(m) for m in ids]
        given = lambda arg: Knodule.parse(args[arg]) if args.get(arg) is not None else None
        try:
            if action == "publish":
                topic, publisher = (args.get("topic") or "").strip(), (args.get("publisher") or "").strip()
                if not topic or not publisher:
                    return {"error": "publish needs a topic and the publisher's name; nothing was published"}
                self._topics([topic], "nothing was published")
                k, left_out = share.publishing(self.mind, topic, publisher=publisher,
                                               name=(args.get("name") or "").strip() or None,
                                               follows=given("follows_knodule"))
                if not confirmed:
                    return {"published": False, "name": k.name, "version": k.version, "publisher": k.publisher,
                            "description": k.description,
                            "topics": [k.name + ("/" + t["name"] if t["name"] else "") for t in k.topics],
                            "memories": len(k.memories), "says": [m["content"] for m in k.memories],
                            **({"left_out_from_other_knodules": left_out} if left_out else {}),
                            "note": "Nothing has been published. These are every memory that would go, "
                                    "including any also filed in other topics. Tell the user and ask; "
                                    "call again with confirmed=true only after they agree."}
                return {"published": True, "name": k.name, "version": k.version,
                        "memories": len(k.memories), "knodule": k.as_dict()}
            if action == "mount":
                k = given("knodule")
                if k is None:
                    return {"error": "mount needs the knodule; nothing was mounted"}
                plan = share.mounting(self.mind, k, topic=(args.get("topic") or "").strip() or None)
                if plan.nothing:
                    return {"mounted": False, "note": f"{k.name} v{k.version} is mounted already; nothing changed"}
                shown = {"name": k.name, "version": k.version, "was": plan.was, "topic": plan.topic,
                         "publisher": f"{k.publisher} (as the knodule says; not verified)",
                         "description": k.description, "memories": len(k.memories),
                         "adds": len(plan.new), "confirms": len(plan.repeated) + len(plan.adopted) + len(plan.said_again),
                         "replaces": len(plan.replaced),
                         **({"withdraws": says(plan.withdrawn)} if plan.withdrawn else {}),
                         **({"keeps_as_your_own": len(plan.kept)} if plan.kept else {}),
                         **({"stays_forgotten": plan.skipped} if plan.skipped else {})}
                if not confirmed:
                    return {"mounted": False, **shown,
                            "note": "Nothing has been mounted. Tell the user what it is and what would "
                                    "change; call again with confirmed=true only after they agree."}
                logged = self._logged(args)
                share.mount(self.mind, k, plan, by=logged["by"], session=logged["session"])
                return {"mounted": True, **shown}
            if action == "remove":
                name = (args.get("name") or "").strip()
                if not name:
                    return {"error": "remove needs the knodule's name; nothing was removed"}
                plan = share.removing(self.mind, name)
                shown = {"name": name, "topic": plan.topic, "would_forget": says(plan.forgotten),
                         "keeps_as_your_own": len(plan.kept)}
                if not confirmed:
                    return {"removed": False, **shown,
                            "note": "Nothing has been removed. Forgetting can't be undone: tell the user "
                                    "what would go and ask; call again with confirmed=true only after they agree."}
                share.remove(self.mind, plan)
                return {"removed": True, "name": name, "forgotten": len(plan.forgotten),
                        "kept_as_your_own": len(plan.kept)}
            return {"knodules": [{**k, "publisher": f"{k['publisher']} (as the knodule says)",
                                  "published": render.learned(k["published_at"])}
                                 for k in share.mounted(self.mind)]}
        except (Invalid, KeyError, ValueError) as e:
            return {"error": f"{e.args[0] if e.args else e}; nothing was changed"}

    @staticmethod
    def _memory_id(ref: Any) -> int | None:
        """A memory's #number from an int or "#N"/"N" (the descriptions say "#number").
        None for anything else, bools included (True would otherwise be #1)."""
        if isinstance(ref, str):
            ref = ref.strip().removeprefix("#")
            return int(ref) if ref.isascii() and ref.isdigit() else None
        return ref if isinstance(ref, int) and not isinstance(ref, bool) else None

    def _call(self, name: str, args: dict[str, Any]) -> dict:
        if name == "tapestry_recall":
            query = args.get("query")
            if not isinstance(query, str) or not query.strip():
                return {"error": "no query received, so no search ran"}
            extra = self._topics(args.get("topics"), "nothing was searched")
            searched = self.searched(extra)
            try:
                limit = int(args.get("limit") or 5)
            except (TypeError, ValueError):
                return {"error": f"limit must be a whole number from 1 to {MAX_LIMIT}; "
                                 "nothing was searched"}
            limit = max(1, min(limit, MAX_LIMIT))
            hits = self.mind.recall(query, topics=searched, k=limit)
            result = {"searched": ["general", *searched]}
            # A topic named for this one lookup is searched now, so what it keeps in view is shown now:
            # the session was already shown that of the general topic and the open ones.
            named = self._kept([t for t in extra if not any(within(t, o) for o in self.open)])
            if named:
                result["working"] = named
            if not hits:
                return {**result, "memories": "", "note": "searched; nothing related found"}
            shown = render.budgeted(hits, render.PROMPT_BUDGET, via_tool=False)
            if self.by == "agent":
                self.mind.surface(h.id for h in hits[:render.fitting(hits, render.PROMPT_BUDGET)])
            return {**result, "memories": shown}
        if name == "tapestry_why":
            # Like recall, why can name topics for this one lookup: naming one IS searching
            # it, so a memory recall just returned from there can be explained ("Why do you
            # believe this?" always has an answer, docs/primitives/EVIDENCE.md).
            nothing = "nothing was looked up"
            [mid] = self._seen([args.get("memory")], "memory", self._topics(args.get("topics"), nothing), nothing)
            return {"memory": mid, "belief": self._belief(mid),
                    "evidence": [{**e, "when": render.learned(e["ts"])} for e in self.mind.evidence(mid)]}
        if name == "tapestry_read":
            return self._read(args)
        if name == "tapestry_commit":
            return self._commit(args)
        if name == "tapestry_draw":
            return self._draw(args)
        if name == "tapestry_forget":
            [mid] = self._seen([args.get("memory")], "memory", self._topics(args.get("topics")))
            plan = self.mind.forgetting(mid)
            if args.get("confirmed") is not True:
                return {"forgotten": False, "memory": mid,
                        "says": self.mind.content(mid),
                        "would_also_forget": len(plan.ids) - 1,
                        "would_become_current_again": plan.restored,
                        "note": "Nothing has been forgotten yet. Tell the user what will go and ask; "
                                "call again with confirmed=true only after they agree."}
            done = self.mind.forget(mid)
            return {"forgotten": True, "memories": len(done.ids),
                    "became_current_again": done.restored}
        if name == "tapestry_note":
            content = args.get("content")
            if args.get("confirms") is not None:
                # They said it's still true: their answer is recorded against it, and there is
                # nothing new to keep.
                return self._confirm(args)
            if not isinstance(content, str) or not content.strip():
                return {"error": "empty note; nothing saved"}
            source = args.get("source")
            if source not in NOTED:
                return {"error": "every note says who it came from: source is 'user' (the "
                                 "user said it), 'agent' (you concluded or restated it), "
                                 "'tool', 'web' or 'someone' (named in who). Nothing saved."}
            if source == said.SOMEONE:
                source = said.someone(args.get("who"))
            names = ([self.place] if self.place else []) if args.get("topics") is None \
                else list(args["topics"])
            old = args.get("supersedes")
            if old is not None:
                [old] = self._seen([old], "supersedes", names)
            builds_on = self._seen(args.get("builds_on") or [], "builds_on", names)
            # Born linked to what it builds on and corrects, and to whatever else was noted in
            # this moment of the conversation (docs/primitives/ASSOCIATION.md).
            moment = self.episode.noted_this_moment() if self.episode else []
            # Whoever said the new thing, deciding that it replaces the old one was the
            # caller's call, so the supersede evidence is the agent's, or the owner's.
            mid = self.mind.remember(content.strip(), source=source, topics=names,
                                     supersedes=old, superseded_by_judgment_of=self.by,
                                     volatility=args.get("volatility"),
                                     episode=self.episode.id if self.episode else None,
                                     associate=[*moment, *builds_on, *([old] if old is not None else [])])
            out = {"saved": mid, "topics": names or ["general"]}
            return {**out, "supersedes": old} if old is not None else out
        if name == "tapestry_topics":
            action, topic, made = args.get("action") or "list", (args.get("topic") or "").strip(), None
            if action != "list" and not topic:
                return {"error": f"{action} needs a topic name"}
            if action == "describe":
                if not (args.get("description") or "").strip():
                    return {"error": "describe needs a description"}
                made = change.describe(self.mind, topic, args["description"], **self._logged(args))
            elif action == "open":
                if self._unknown([topic]):
                    return {"error": f"no topic {topic!r}; describe it first to create it"}
                fresh = [] if any(within(topic, o) for o in self.open) else self._kept([topic])
                if topic not in self.open:
                    self.open.append(topic)
            elif action == "close":
                self.open[:] = [n for n in self.open if n != topic]
            elif action == "move":
                to = (args.get("to") or "").strip()
                if not to:
                    return {"error": "move needs to: the topic's new name; nothing was changed"}
                if args.get("confirmed") is not True:
                    return {"would_move": self.mind.moving(topic, to), "moved": False,
                            "note": "Nothing has moved yet. Tell the user what will change and ask; "
                                    "call again with confirmed=true only after they agree."}

                plan = self.mind.moving(topic, to)
                made = change.move(self.mind, topic, to, **self._logged(args))
                self.open[:] = list(dict.fromkeys(plan["renamed"].get(n, n) for n in self.open))
            if action in ("open", "close", "move") and self._changed:
                self._changed(self.open)
            under = topic if action == "list" and topic else None
            if under and self._unknown([under]):
                return {"error": f"no topic {under!r}; tapestry_topics lists the ones at the top"}
            made = made if isinstance(made, list) else [made] if made else []
            return {"topics": share.marked(self.mind, self.mind.topics_under(under)), "open": self.open,
                    **({"under": under} if under else {}),
                    **({"changes": [m["change"] for m in made]} if made else {}),
                    **({"working": fresh} if action == "open" and fresh else {}),
                    "note": "The general topic is always searched. A topic with topics under it "
                            "says how many; name it here to list them."}
        if name == "tapestry_file":
            add, remove = self._topics(args.get("add")), self._topics(args.get("remove"))
            if not add and not remove:
                return {"error": "name topics to add, to remove, or both; nothing was changed"}
            ids = self._seen(args.get("memories") or [], "memories", remove, named_in="remove")
            if not ids:
                return {"error": "name the memories to file, by #number; nothing was changed"}
            made = change.file(self.mind, ids, add=add, remove=remove, **self._logged(args))
            now = {m: self.mind.memory(m)["topics"] or ["general"] for m in ids}
            return {"filed": len(ids), "now_in_general": [m for m, t in now.items() if t == ["general"]],
                    **({"change": made["change"]} if made else {})}
        if name == "tapestry_associate":
            pair = self._seen(args.get("memories") or [], "memories", self._topics(args.get("topics")))
            if len(pair) != 2:
                return {"error": "name two memories, by #number; nothing was changed"}
            how = args.get("how") or "link"
            made = change.associate(self.mind, *pair, how, **self._logged(args))
            return {"associated": pair, "how": how, **made}
        if name == "tapestry_changes":
            mine = self._logged(args)
            if (args.get("action") or "list") == "undo":
                if isinstance(args.get("change"), int) and not isinstance(args.get("change"), bool):
                    try:
                        return {"undone": [args["change"]], **change.undo(self.mind, args["change"], **mine)}
                    except change.Stale as e:
                        return {"undone": [], "refused": [{"change": args["change"], "why": str(e)}]}
                if args.get("session"):
                    return change.undo_session(self.mind, args["session"], **mine)
                return {"error": "undo needs a change's number or a session; nothing was changed"}
            limit = args.get("limit") if isinstance(args.get("limit"), int) else 20
            return {"changes": [{**c, "at": render.ago(c["at"], time.time())}
                                for c in change.log(self.mind, limit=min(max(limit, 1), 100),
                                                    session=args.get("session") or None)],
                    "this_session": mine["session"]}
        if name == "tapestry_knodule":
            return self._knodule(args)
        if name == "tapestry_introspect":
            topic = (args.get("topic") or "").strip() or None
            self._topics([topic] if topic else [], "nothing was looked at")
            limit = args.get("limit")
            found = introspect.digest(self.mind, section=args.get("section") or None, topic=topic,
                                      limit=min(max(int(limit), 1), 30) if isinstance(limit, int) else 10)
            return {**found,
                    "read": "every topic, open or not" if not topic else f"{topic} and what is under it",
                    "note": "Counted, not judged: each item is a place to look."}
        if name == "tapestry_working":
            action, now = args.get("action") or "list", time.time()
            shown = lambda w: render.working_line(w, now)
            if action in ("rewrite", "remove"):
                ref = str(args.get("id") or "").strip().lower().removeprefix("w")
                if not (ref.isascii() and ref.isdigit()):
                    return {"error": f"{action} needs the working memory's handle, such as \"w3\"; nothing was changed"}
                if action == "remove":
                    working.remove(self.mind, int(ref), now=now)
                    return {"removed": f"w{ref}"}
                until = args.get("until")
                until = working.KEEP if until in (None, "") else None if str(until).strip().lower() == "never" else until
                return {"rewritten": shown(working.rewrite(self.mind, int(ref), args.get("content") or "",
                                                           until=until, now=now))}
            if action == "write":
                return {"written": shown(working.write(self.mind, args.get("content") or "", now=now,
                                                       topic=(args.get("topic") or "").strip() or None,
                                                       until=args.get("until") or None))}
            return {"working": [shown(w) for w in working.in_view(self.mind, self.open, now=now)],
                    "note": "The working memory of the general topic and the open ones. That of another "
                            "topic is in view when the topic is open."}
        return {"error": f"unknown tool {name}"}
