# What a place carries is open in its sessions

## Context and Problem Statement

A place's knodules are mounted under the place's topic, so that they come to mind where that topic is searched (ADR-0010). But a mind mounts a knodule once, where it was first mounted. One mounted by hand, or first by another project, sits elsewhere, and a session in a project that carries it started with it closed. The owner asked that a knodule included in a project be open by default.

## Considered Options

* Open the topic of each knodule the place carries, wherever it is mounted
* Move the knodule under the place's topic
* Mount it again under each place that carries it

## Decision Outcome

Chosen option: "Open the topic of each knodule the place carries, wherever it is mounted", because opening a topic is already how a session says what it searches, and it changes nothing for any other session. A session can still close one.

### Consequences

* Good, because carrying a knodule means the same thing in every project that carries it.
* Bad, because a large knodule is searched at every prompt in those sessions, wanted or not.

### Confirmation

* [Share](../capabilities/SHARE.md): what a place carries is open there.

## Pros and Cons of the Options

### Move the knodule under the place's topic

* Bad, because two projects that carry it would take it from each other at every session start.

### Mount it again under each place that carries it

* Bad, because a mind would hold each of its facts several times, with evidence about one copy unknown to the others.
