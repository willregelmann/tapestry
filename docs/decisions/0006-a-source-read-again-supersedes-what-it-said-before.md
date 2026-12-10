# A source read again supersedes what it said before, and withdraws what it no longer says

## Context and Problem Statement

A reading never superseded anything, so that a source read later couldn't overrule an earlier, different source. But some sources change: a team's wiki, a house's manual, a project's specs. Read again after an edit, a spec that dropped a requirement still left the old requirement current, beside whatever the spec says now. A mind kept in step with a folder of documents, and a knodule published from that mind, then holds everything the folder ever said. What happens to what a source said when the same source is read again?

## Decision Drivers

* A source read later must not overrule a different source.
* A mind kept in step with a changing source holds what the source says now, and keeps what it used to say only as history.
* A knodule published from such a mind keeps its memories' identities across versions, so a mounting mind keeps its own evidence and filing on what didn't change.
* Reading a source whose words didn't change changes nothing.

## Considered Options

* A source read again speaks for itself as it stands now: its new claim supersedes its old one, and what only it said and no longer says is withdrawn
* Readings never supersede, and a mind kept in step with a source is rebuilt from scratch each time
* Readings never supersede, and old claims are left to fade

## Decision Outcome

Chosen option: "A source read again speaks for itself as it stands now", because the owner chose it: it gives a changing source the same shape that removing a knodule already has, where whatever only that source gave goes, and it keeps one source from overruling another.

A withdrawn memory is kept in history like a superseded one, never deleted, and a memory something else also said stays current.

### Consequences

* Good, because a mind can be kept in step with documents that change, and so can a knodule published from it.
* Good, because only the words that changed are drawn again, so what didn't change keeps its identity and evidence.
* Bad, because Memory gains a second way to stop being current, and recall, the viewer and publishing all have to treat a withdrawn memory as they treat a superseded one.
* Bad, because the model drawing a changed passage has to say which of the source's earlier claims it corrects, and a claim it misses is withdrawn and drawn again as new, losing its identity.

### Confirmation

* [Consolidate](../capabilities/CONSOLIDATE.md), [Memory](../primitives/MEMORY.md), [Episode](../primitives/EPISODE.md), [Commands](../interfaces/COMMANDS.md).

## Pros and Cons of the Options

### Readings never supersede, and a mind kept in step with a source is rebuilt from scratch each time

* Good, because nothing in the map changes.
* Bad, because every version of a knodule published from it replaces every memory, so mounting minds lose their own evidence, filing and associations on all of them.
* Bad, because the whole source is drawn again on every change.

### Readings never supersede, and old claims are left to fade

* Good, because nothing in the map changes.
* Bad, because a spec's dropped requirement stays current, fading only as fast as its kind of fact does, and a knodule publishes it until then.
