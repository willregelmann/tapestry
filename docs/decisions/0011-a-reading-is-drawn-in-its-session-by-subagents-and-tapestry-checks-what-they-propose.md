# A reading is drawn in its session by subagents, and Tapestry checks and writes what they propose

## Context and Problem Statement

An agent asked to learn a subject chooses sources and has Tapestry read them ([0001](0001-the-agent-chooses-sources-and-tapestry-reads-them-as-episodes.md)). A reading is fetched when asked for and drawn by the background job ([0003](0003-a-source-is-fetched-when-asked-and-drawn-by-the-background-job.md)), at its next run ([0008](0008-a-conversation-is-drawn-an-exchange-at-a-time.md)). That run waits for the conversations in progress to go quiet, so nothing a source says can be recalled in the session that asked for it. The owner wants to learn a subject and use it in the same session: to have the topic built while the work goes on, and recall it when it's ready. Who draws a reading during its session, and how do the rules that hold for drawing still hold?

## Decision Drivers

* What a source says can be recalled in the session that asked for it, while that session goes on.
* What is drawn meets the same rules wherever it was drawn: each fact cites the passages it came from, is its source's claim and never the user's or the agent's, is filed in the topic the source was read for, supersedes only what its own source said before, and leaves everything worth knowing, not a gist.
* The asking agent's context doesn't carry the sources' words.
* Nothing is lost when drawing in the session fails, and nothing is drawn twice.
* The owner chooses the model that reads their sources.
* Hosts that can't run subagents still learn, as they do today.
* The owner can see which sources were chosen before drawing them costs anything, when they want to.

## Considered Options

* Subagents draw each reading in the session, propose the facts, and Tapestry checks and writes them
* The same, with the subagents writing memories themselves through `note`
* The asking agent draws each reading itself
* The background job draws a reading as soon as it has been read, without waiting for the conversation to go quiet
* Draw in the tool call that reads the source

## Decision Outcome

Chosen option: "Subagents draw each reading in the session, propose the facts, and Tapestry checks and writes them", because the owner chose it. It is the only option that gives recall in the same session while keeping the sources out of the asking agent's context and the checks in Tapestry.

How it works:

* **The asking agent chooses the sources,** as [0001](0001-the-agent-chooses-sources-and-tapestry-reads-them-as-episodes.md) says. A subagent never chooses what to read, so the owner can review what was chosen.
* **A reading is committed before it is drawn.** By default the agent commits each reading as it is read. When the owner asks to review, readings are fetched first and shown with their titles, addresses and sizes. Only the ones the owner keeps are committed, and the rest are discarded without being drawn. Neither the background job nor a subagent draws an uncommitted reading.
* **Each subagent draws one reading, or one window of a long one.** It takes the passages from Tapestry itself, so they never pass through the asking agent's context. It runs in the background.
* **A subagent proposes; Tapestry writes.** It hands its facts to Tapestry, each citing the passages it came from. Tapestry checks them as it checks what the background job draws, keeps the ones that pass and says why it refused the rest. A subagent has no way to write a memory without those checks.
* **A reading is claimed while a subagent draws it.** Its state goes read, committed, drawing (claimed, for a limited time), drawn. The background job skips a reading that is drawn or claimed. A claim that runs out leaves the reading to the job, which draws it at its next run as [0008](0008-a-conversation-is-drawn-an-exchange-at-a-time.md) says. This narrows that rule for readings: a reading being drawn in its session isn't drawn by the job.
* **Without subagents nothing changes.** A host that can't run them, or a reading no subagent took, is drawn by the background job.
* Conversations are not drawn this way. An exchange can't be drawn until it is over ([0008](0008-a-conversation-is-drawn-an-exchange-at-a-time.md)), so only readings, which are complete once read, can be.

Which model a subagent draws on is a setting, chosen by the owner. Measured in `bench.study draw` against the background job's drawer, a Haiku subagent answered worse than the job (0.65 and 0.77 of questions right on two subjects, against 0.77 and 0.90), and halving its window didn't close the gap. A Sonnet subagent matched or beat the job (0.84 and 0.90), so the drawer runs on Sonnet.

### Consequences

* Good, because a subject learned in a session can be used in that same session.
* Good, because the checks on drawn facts live in one place, whoever drew them, so swapping the drawer's model changes nothing else.
* Good, because the asking agent spends its context on choosing sources and on the work, not on the sources' words.
* Good, because a subagent that fails costs only time: its reading is drawn by the job.
* Bad, because a source's words now also go to the host's model, run by the owner's agent, not only to the model chosen where the mind lives. The owner starts these subagents and chooses their model, so the [Jobs](../interfaces/JOBS.md) rule, which is about what runs outside any conversation, still holds. But it is a second route out for the words of a reading.
* Bad, because drawing costs the owner's host usage, not the mind's model budget, and on Sonnet it costs about fifteen times what the job's Haiku drawer does: $0.20 to $0.35 a source as measured.
* Bad, because subagents drawing in parallel don't see each other's facts. Two sources saying the same thing may leave two memories until consolidation finds they are one.
* Bad, because the drawing instructions now live in two places, the job and the subagent's prompt, and can drift apart. Tapestry's checks catch what breaks a rule, not what a weaker prompt misses.

### Confirmation

To be confirmed when it is built:

* A test that a fact proposed without passages it cites, credited to anyone but its source, or filed outside the reading's topic is refused, and a refusal says why.
* A test that a claimed reading isn't drawn by the job, that a claim that runs out leaves it to the job, and that a reading is drawn once whichever of them draws it.
* A test that an uncommitted reading is drawn by neither, and a discarded one never is.
* A `bench.study draw` arm for each drawer (Haiku subagent, Sonnet subagent, background job) scoring questions right, facts drawn that shouldn't be, cost, the time until the first memory can be recalled, and the asking agent's context.
* [Episode](../primitives/EPISODE.md), [Consolidate](../capabilities/CONSOLIDATE.md), [Jobs](../interfaces/JOBS.md), [Tools](../interfaces/TOOLS.md).

## Pros and Cons of the Options

### The same, with the subagents writing memories themselves through `note`

* Good, because no new tool is needed.
* Bad, because `note` is for what the agent concluded. A fact noted is the agent's claim, not the source's, and nothing checks that it cites the passages it came from.
* Bad, because every subagent would have to follow the drawing rules by itself, and a lighter model is the likeliest to miss one.

### The asking agent draws each reading itself

* Good, because nothing new runs.
* Bad, because every source's words fill the asking agent's context, the one the work needs.
* Bad, because it draws with the asking agent's model, usually the largest and costliest, and nothing goes on while it does.

### The background job draws a reading as soon as it has been read, without waiting for the conversation to go quiet

* Good, because the drawing path and the chosen model stay as they are.
* Neutral, because it is still allowed: a reading is complete once read, so drawing it sooner breaks no rule of [0008](0008-a-conversation-is-drawn-an-exchange-at-a-time.md).
* Bad, because a mind on one machine has no process waiting to start it, and a run is limited in what it does. Readings would still arrive as the job gets to them, not while the session needs them.

### Draw in the tool call that reads the source

Turned down in [0003](0003-a-source-is-fetched-when-asked-and-drawn-by-the-background-job.md).

* Good, because what was read can be recalled as soon as the call returns.
* Bad, because the call waits minutes on a long source, and the session waits with it.

## More Information

The owner set the direction on 2026-12-18: subagents build the topic while the session goes on, Haiku first, compared with Sonnet. Once measured, the owner chose Sonnet: the cost was acceptable, and Haiku lost to the job. The asking agent, not a subagent, chooses the sources, because the owner may want to review them before committing to them, and that review is opted into, not asked every time.
