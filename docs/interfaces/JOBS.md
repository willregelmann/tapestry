# Jobs

What runs in the background, outside any conversation. [Consolidate](../capabilities/CONSOLIDATE.md), which draws [memories](../primitives/MEMORY.md) from conversations and readings, and clearing out old episodes are background jobs, and they don't run on any host's terms. Hosts differ here: some have a scheduler, some have no notion of "idle". So Tapestry starts its own jobs, when a session ends through the [hooks](HOOKS.md) and from a timer of its own.

| Job | Starts when |
|---|---|
| Consolidate | A session ends and enough new material has built up, or a reading is waiting to be drawn |
| Old episodes go | A session ends and some [episodes](../primitives/EPISODE.md) have outlasted their time |

## Invariants

- **A job never draws from a conversation that is still going, and never holds up one that is.** A conversation in progress, in any session, carries on as if no job were running.
- A job never runs continuously. Each run does a strictly limited amount of work on one mind, and only one runs on a mind at a time. A run on one mind never holds up another's.
- Jobs run where the mind lives, never on the machines that reach it. The only thing they reach outside is a model chosen where the mind lives, and it is sent no more than its question needs. The owner chooses it for minds on their own machine, and whoever runs a server chooses it for every mind there. With no model chosen, nothing leaves where the mind lives, and the next session is told what is waiting and who chooses one. The choice as it stands when a job runs decides: once it's withdrawn, no job sends anything, whatever was chosen when its session began.
- A job that fails partway says so. The next session on the mind it was working on is told that background work is behind, and no other mind's session is, rather than being shown results as if they were current.
- Running a job twice over the same material changes nothing the second time.
- A job never asks the user anything. Questions wait for the next conversation, where [Verify](../capabilities/VERIFY.md) decides whether they're worth asking.
