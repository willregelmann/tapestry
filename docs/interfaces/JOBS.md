# Jobs

What runs in the background, outside any conversation. [Consolidate](../capabilities/CONSOLIDATE.md), which draws [memories](../primitives/MEMORY.md) from conversations and readings, and clearing out old episodes are background jobs, and they don't run on any host's terms. Hosts differ here: some have a scheduler, some have no notion of "idle". So Tapestry starts its own jobs, when a session ends through the [hooks](HOOKS.md) and from a timer of its own, which a turn sets going and which stops once no conversation is in progress.

| Job | Starts when |
|---|---|
| Consolidate | A conversation has gone quiet or its session has ended, and something said in it, or a reading that is committed and that no one else is drawing, is waiting to be drawn |
| Old words go | With each run: what was said in [episodes](../primitives/EPISODE.md) and has outlasted its time |

## Invariants

- **A job never holds up a conversation, and never draws from an exchange still in progress.** An exchange is over once the conversation has been quiet for a while or its session has ended. A conversation in progress, in any session, carries on as if no job were running.
- **A conversation that never ends is drawn from all the same.** What was said is drawn once it has gone quiet, with no session ending and nothing more being said, and what is said later is drawn later. One that never goes quiet is drawn from after a limited time.
- A job never runs continuously. Each run does a strictly limited amount of work on one mind, and only one runs on a mind at a time. A run on one mind never holds up another's.
- A job claims a reading before it draws it, and leaves one a subagent in its session holds a claim on, so nothing draws a reading twice. What a claim that ran out left undrawn, the job draws.
- Jobs run where the mind lives, never on the machines that reach it. The only thing they reach outside is a model chosen where the mind lives, and it is sent no more than its question needs. The owner chooses it for minds on their own machine, and whoever runs a server chooses it for every mind there. With no model chosen, nothing leaves where the mind lives, and the next session is told what is waiting and who chooses one. The choice as it stands when a job runs decides: once it's withdrawn, no job sends anything, whatever was chosen when its session began.
- A job that fails partway says so. The next session on the mind it was working on is told that background work is behind, and no other mind's session is, rather than being shown results as if they were current.
- Running a job twice over the same material changes nothing the second time.
- A job never asks the user anything. Questions wait for the next conversation, where [Verify](../capabilities/VERIFY.md) decides whether they're worth asking.
