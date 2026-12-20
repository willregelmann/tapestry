# Consolidate

The mind's sleep, and the automatic path into memory. It runs occasionally in the background and does two things:
- draws lasting [memories](../primitives/MEMORY.md) from recent [episodes](../primitives/EPISODE.md): what the conversation or the reading taught, who and what it concerns, where it matters, and which memories it builds on or corrects;
- strengthens [associations](../primitives/ASSOCIATION.md) between memories that were in mind together when a moment taught something new, while unused ones weaken.

Deciding what an episode taught, and what each fact builds on, takes judgment, so a model does that part, in the background. A reading can also be drawn in its session, while the conversation goes on, by subagents on a light model that the owner starts: they are shown what the background drawer is shown, and propose what it would. What a drawn memory may claim is fixed by what a memory is, and how it is linked is fixed by what an association is. It runs as a background [job](../interfaces/JOBS.md).

## Invariants

- Consolidation only adds memories, evidence and associations, and adjusts association strengths. It never rewrites or deletes a memory, and never alters an episode. A correction it finds is proposed as a new memory that supersedes the old one, through the same checks as any other.
- **A conversation that taught nothing adds nothing.** Questions, greetings, instructions and replies are not drawn into memories.
- **What a conversation leaves is its gist, never a record of it.** Drawing keeps what will still be true and still matter later, as people do, and not how far some work had got that day. Nothing worth keeping is left out because the conversation was short or because it taught a lot.
- **Whoever draws, the same checks.** What a subagent proposes for a reading is kept or refused by the same rules as what the background job draws, and a subagent writes nothing any other way. What it drew can be recalled as soon as it is kept.
- Only readings are drawn in their session. A conversation is drawn an exchange at a time, once each exchange is over.
- **A reading is drawn in full, not for its gist.** It was chosen to learn from, so it leaves everything it says that is worth knowing later about what it was read for, and a long source leaves as much for its length as a short one. What it says that is off that subject is not drawn.
- What a reading says is its source's claim, filed in the topic it was read for. It is never the user's word, and never the agent's.
- **A reading supersedes only what its own source said before.** Being read later doesn't make a source right: when two sources disagree, each keeps its claim, and both are current. When a source read again says something different from what it said, its new claim supersedes the old one, and what it no longer says at all is [withdrawn](../primitives/MEMORY.md).
- **Someone who is neither the user nor the agent supersedes only what they alone said before.** Their claim is kept beside what others hold, and someone not known by name supersedes nothing.
- Reading a source again draws nothing new from words that haven't changed, and leaves what they said as it was.
- It doesn't add a fact the mind already holds. It adds the conversation as evidence for it, from whoever said it.
- The manual path never waits for it. A fact the agent noted in conversation is in memory at once, and consolidation treats it as a fact the mind already holds.
