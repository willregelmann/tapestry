# A conversation is drawn an exchange at a time, once each exchange is over

## Context and Problem Statement

Facts were drawn from a conversation once its session ended or had been untouched for half an hour, and only a session's end started the job that draws. An agent that is woken by messages keeps one conversation for weeks: its session doesn't end, so nothing it was told became a memory, and the episode, kept for a limited time after it ends, never went either. When is something said ready to be drawn, what starts the job, and when do the words go?

## Decision Drivers

* A job never holds up a conversation, and never draws from words still being answered, corrected or added to.
* The last thing said in a conversation is drawn even when nothing follows it.
* A mind on one machine has no server and no daemon, and behaves as one on a server does.
* The drawer is told one date for what it reads, and turns "next Friday" into a date from it.
* Words are let go after a limited time. That is a promise to the person, however long their agent's conversation runs.

## Considered Options

* Draw each exchange once it is over, started by a timer that a turn sets going
* Draw what was said before a pause when the next turn arrives
* Ask each host to end and reopen the session from time to time
* A daemon, or the operating system's scheduler

## Decision Outcome

Chosen option: "Draw each exchange once it is over, started by a timer that a turn sets going", because it is the only one that draws the last thing said without installing anything.

A conversation is made of exchanges: turns with no long pause between them. An exchange is over once the conversation has been quiet for a while or its session has ended, and one that goes on without a pause is over after a day. `episodes.drawn_through` already lets an episode be drawn in parts, so no schema changes.

When turns are added and a model is chosen, a detached process (a thread on the server) waits for the conversations in progress to go quiet, runs the job, and stops when none is in progress. One waits for each mind.

Each turn goes once it has been drawn and its time, counted from when it was said, is up. The episode goes with its last turn. A turn added to a conversation that had ended opens it again.

A reading is complete once it has been read, so it waits for the next run and not for the session that asked for it. This replaces that part of [0003](0003-a-source-is-fetched-when-asked-and-drawn-by-the-background-job.md).

### Consequences

* Good, because a conversation that never ends is remembered and fades like any other.
* Good, because each exchange is dated by the day it happened. A conversation resumed a week later was dated by its first turn.
* Bad, because an exchange is read without the ones before it, so "do that one instead" after a long pause can't be resolved from the window. Memories recalled into those turns are still shown.
* Bad, because a conversation with several pauses costs a model call for each part.
* Bad, because a timer is lost when the machine or the server restarts. The next turn in any conversation on that mind starts another, and what was waiting is drawn then.
* Bad, because drawing a conversation again takes back only what its kept words gave.

### Confirmation

* `tests/test_consolidate.py`: an exchange in progress is not drawn from; a conversation that never ends or never goes quiet is; each thing said is drawn once, dated by its own day; the last thing said is drawn with no session ending; old words fade while later ones stay.
* `tests/test_claude_code.py` and `tests/test_server.py`: what is said starts the wait on a machine and on a server.
* [Jobs](../interfaces/JOBS.md), [Episode](../primitives/EPISODE.md), [Hooks](../interfaces/HOOKS.md).

## Pros and Cons of the Options

### Draw what was said before a pause when the next turn arrives

* Good, because it needs no timer.
* Bad, because what was said last waits for the next turn, which may never come, and other sessions on the mind don't know it meanwhile.

### Ask each host to end and reopen the session from time to time

* Good, because nothing in Tapestry changes.
* Bad, because every host would have to know about it, and a host that didn't would lose memory silently.

### A daemon, or the operating system's scheduler

* Good, because it survives a restart.
* Bad, because it has to be installed, kept running and removed on each machine, and minds on one machine need nothing installed today.
