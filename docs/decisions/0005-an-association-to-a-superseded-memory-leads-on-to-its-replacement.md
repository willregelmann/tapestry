# An association to a superseded memory leads on to its replacement

## Context and Problem Statement

When a memory is superseded, the associations other memories have with it stay on it, and recall never shows a superseded memory as current. So every correction strands the links that led to what it corrected: the new memory is linked only to the one it replaces, and nothing that used to bring the old fact to mind brings the new one. Mounting a newer version of a [knodule](../primitives/KNODULE.md) makes this happen many times at once, to links a mind made itself. How should a link to a superseded memory behave?

## Decision Drivers

* A correction never costs the mind what it had learned about how a fact connects to others.
* One rule for every supersession, whether a user's correction, a drawn one, or a knodule's newer version.
* Rules loosened to fit a new case, rather than exceptions added to them.

## Considered Options

* Links to a superseded memory lead on to the memory current in its place
* A knodule's newer version passes the mind's links from a replaced memory to its replacement
* Links to a superseded memory stay where they are

## Decision Outcome

Chosen option: "Links to a superseded memory lead on to the memory current in its place", because it fixes stranded links for every correction with one rule, and needs no exception in [Association](../primitives/ASSOCIATION.md), which says every association is born with a fact or made by hand.

The same change reworded rules in Mind and Memory that named who holds a knodule's memories, so they say what ownership protects instead, and none of them needs an exception for knodules.

### Consequences

* Good, because a correction keeps what its predecessor was connected to, in every mind and for every kind of supersession.
* Good, because no association is created or moved, so nothing new has to be recorded or undone.
* Bad, because a superseded memory's links now shape recall of its replacement, so a link that only fit the old value still pulls on the new one until it fades.

### Confirmation

* [Association](../primitives/ASSOCIATION.md): an association that leads to a superseded memory leads on to the memory current in its place.
* It changes recall, so it is benchmarked before it merges.

## Pros and Cons of the Options

### A knodule's newer version passes the mind's links to the replacement

Written into [Share](../capabilities/SHARE.md) first, then dropped.

* Good, because it touches only knodules.
* Bad, because it creates associations between memories that already exist, which Association allows only by hand.
* Bad, because a user's own corrections still strand their links.

### Links stay where they are

* Good, because nothing changes.
* Bad, because every correction quietly loses what led to the fact it corrects.
