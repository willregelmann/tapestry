# Episode

Something a mind met, as it happened: a conversation, or a reading. A conversation is what was said in one session by the user, the agent and anyone else whose words reached it, word for word, attributed to whoever said it. A reading is a source chosen to learn from, by the agent or the owner, such as a web page, a paper or a document, as it read when it was read, attributed to the source. Both are the same kind of thing: what separates them is who was speaking and how much of it is worth keeping. An episode is a mind's short-term record, the way a person remembers a conversation or an article for a while but keeps what it taught. It is not a [memory](MEMORY.md): memories are drawn from it, and then its words are allowed to fade.

A conversation can end, or go on for as long as the agent does. Either way it is made of exchanges: what was said without a long pause. Facts are drawn from each exchange once it is over, and each goes in its own time.

An episode is source material. It's used for two things: drawing facts from it, and showing where a fact came from. Recall never returns it, and no agent is shown one as something remembered.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Open : a session begins, or a source is asked to be read
    Open --> Closed : the session ends, or the source has been read
    Closed --> Open : the conversation is taken up again
    Open --> [*] : all its words have gone
    Closed --> [*] : all its words have gone
    Open --> [*] : forgotten
    Closed --> [*] : forgotten
```

## Invariants

- **An episode is never a memory, and is never recalled.** Its words reach an agent only as the source of a fact, while the episode is still kept.
- A conversation records what the user, the agent and [others](../interfaces/SAID.md) said, attributed to each by name, and which memories were recalled into each moment. Words the user pasted from someone else belong to that someone. Words nobody is known to have said are someone's, never the user's.
- **A reading's words belong to its source, never to the user or the agent.** It records where the source is found and when it was read, and its words as they stood then.
- A reading is asked for by the agent in a session, or by the owner through a [command](../interfaces/COMMANDS.md), and only for a source they chose. It knows who asked, the session when there was one, and the topic it was read for. A source is read when it is asked for, so a source that can't be read says so then, and is never silently left unread.
- A reading the owner asked to review is held: nothing draws it until it is committed. A reading the owner turns down before it is drawn goes, words and all, and nothing is drawn from it. Every other reading is committed when it is read.
- **A reading is drawn by one drawer at a time.** Whoever draws it, a subagent in its session or the background job, claims it first, and a claim lasts a limited time unless it is renewed. A reading someone holds a claim on is left to them, and one whose claim ran out is drawn by the background job.
- **Readings of one source are that source at different times.** Whoever asked and whenever, a later reading is what the source says now, and the earlier ones are what it used to say.
- An episode is added to while it is open and is never edited. Adding the same turn twice adds it once, and a turn that can't be added is reported, never silently lost.
- A conversation taken up again after its session ended is open again, and is the same episode.
- **What was said is kept for a limited time, then it is gone entirely,** whether or not the conversation goes on, and an episode goes with its last words. The limit is a tuning decision.
- While an episode is kept, its owner can have it drawn again: what drawing the words it still keeps gave is taken back, and they wait to be drawn as though they never had been. What came from words that have gone stays.
- **No words go before facts have been drawn from them.** Nothing a conversation or a reading taught is lost to the passing of time unread.
- An episode knows the session it belongs to and the place the session happened in, so the facts drawn from it can be filed where they matter.
- **Forgetting a memory removes the words it came from out of every episode that holds them.** Afterward no episode says what was forgotten.
