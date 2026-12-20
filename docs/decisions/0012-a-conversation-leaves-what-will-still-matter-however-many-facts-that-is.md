# A conversation leaves what will still matter, however many facts that is

## Context and Problem Statement

Drawing kept about one fact for every turn of a real conversation, and much of it was narration. So what a conversation could leave was limited by its length: one fact for every four turns. That stopped the flood, and it also decided how much was worth remembering before anyone had read the conversation. What should hold drawing to the gist?

## Decision Drivers

* People keep the gist of a conversation because most of it stops mattering, not because they run out of room. A short conversation can teach ten things and a long one nothing.
* What is left out is lost without a word: neither the agent nor the person learns that a fact didn't fit.
* What is recalled has to be worth reading, so drawing more of everything is no answer.
* The owner accepts a higher cost for a better memory.

## Considered Options

* Say what is worth keeping, with no limit, and draw with a stronger model
* Say what is worth keeping, with no limit, and keep the light model
* Keep the limit
* A second pass that drops facts already drawn

## Decision Outcome

Chosen option: "Say what is worth keeping, with no limit, and draw with a stronger model", because it keeps far more of what is worth knowing with no more noise among it.

The drawer is told to keep what will still be true, and still matter, in a few months, and that how far the work had got that day isn't that. Reading what real conversations had left, this was most of what nobody would want later: not narration, but the state of a task, a change or a check, true when it was said and stale within days. What is drawn about such a state anyway is labelled as passing, and fades.

### Consequences

* Good, because on five conversations kept aside for the test, 80% and 92% of what was worth keeping was kept in two drawings, against 58% and 64% with the limit.
* Good, because nothing is left out for want of room.
* Bad, because drawing costs about fifteen times as much.
* Bad, because over 40% of what is kept still says how some work stood.
* Bad, because how much a conversation leaves now rests on the model's judgment alone, so it has to be measured again when the model or what it is told changes.

### Confirmation

* `tests/test_consolidate.py`: nothing worth keeping is left out for the length of a conversation.
* `bench.extract fixtures` (a conversation that taught nothing leaves nothing; forbidden facts; precision), `bench.later` and `bench.replay`.
* [Consolidate](../capabilities/CONSOLIDATE.md).

## Pros and Cons of the Options

### Say what is worth keeping, with no limit, and keep the light model

* Good, because it costs little more than before.
* Good, because it keeps as much of what is worth knowing: 92% and 90%.
* Bad, because it also keeps everything else, about three times as many facts, and more of what it brings to mind later is unwanted.

### Keep the limit

* Good, because what is kept is cheap, and a little more of it lasts.
* Bad, because it lost two facts in five that were worth keeping.

### A second pass that drops facts already drawn

* Good, because the first pass can be generous.
* Bad, because no model tried told the facts worth keeping from the rest when shown them without their conversation.

## More Information

The owner decided on 2026-12-19 that a limit like this points at a weakness in the design or in what the model is told, and accepted the cost. The measurements are in PLAN.md (Refinement, B).
