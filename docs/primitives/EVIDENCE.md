# Evidence

The mind's notebook. Each entry records that something observed, confirmed, contradicted or superseded a memory, or that a source no longer says it, and where that came from. Memories are fallible and associations fade, so evidence is how a mind stays accountable anyway, the way people keep notes because they know their memory won't. It's the one part of a mind that sits outside the web of associations.

## Invariants

- **Evidence is never edited.** Entries are only ever added. The only removals are the owner's explicit requests: forgetting takes a memory and its evidence together, and drawing a conversation again takes back the entries drawing it added.
- Every entry names its source and the moment it came from, and the episode when it came from one. The source might be:
  - the owner, directly, through the [viewer](../interfaces/VIEWER.md)
  - the user, speaking unprompted
  - the user, answering a question
  - a tool or file
  - a source read for the mind, named by where it is found and when it was read
  - someone else, a person or another agent, named when it's known who
  - a [knodule](KNODULE.md), naming its publisher and version
  - the agent's own inference
- Every entry written from a session also names the [key](KEY.md) it attached through, and every entry the owner made directly says so, so which agent and which machine it came from is always known, and one agent's inference is never read as another's report.
- Sources aren't equal. What the owner or the user says outweighs what the agent infers, and a direct answer to a direct question outweighs everything.
- An agent's own use, repetition or echo of a memory is not evidence, however long after in the same conversation. Repeated reports of the same thing from the same source in one conversation count once, for as long as an exchange can last. Said again after that, or in another conversation, it counts again. Two people are two sources.
- Silence is weak evidence at best. A question nobody answered is no evidence at all.
- A memory's confidence can be rebuilt entirely by replaying its evidence. The evidence is the record, and confidence is only a summary of it.
- A model's judgment is recorded with what it was asked, which model answered and what it said, so any judgment can be revisited when the model changes. A model states its confidence in coarse categories, never as a precise number.
- Evidence never depends on an [episode](EPISODE.md) still being kept. Once the words have gone, a memory can still say who said it and when.
- **"Why do you believe this?" always has an answer**, taken from evidence alone, even after the associations that once led to the memory's source have faded.
