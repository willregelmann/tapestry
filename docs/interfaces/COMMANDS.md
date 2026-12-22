# Commands

Where an owner manages their [minds](../primitives/MIND.md), outside any conversation. The owner is on the other side: a person, not an agent. Everything a mind learns reaches it in conversation, through the agent's [tools](TOOLS.md), or is drawn in the [background](JOBS.md) from conversations and the sources it reads, and the owner looks at and changes what it remembers through the [viewer](VIEWER.md). Commands are for the minds themselves: which exist, which agents hold [keys](../primitives/KEY.md) to them, which come to exist through [sign-in](SIGN_IN.md), which one a session attaches to, which sources they read, which [knodules](../primitives/KNODULE.md) they publish and mount, and redoing what the background drew.

## What an owner can do

| Command | Does |
|---|---|
| Create a mind | Makes a new, empty mind with a name the owner gives it |
| List minds | Shows each mind the owner has, the agents holding keys to it, and whether it is behind |
| Attach | Sets which mind, among those an agent holds keys to, its sessions on a machine, or in one place, attach to |
| Keys | Shows each key's agent, machine and mind, what it may do, and when it was last used |
| Revoke | Cuts a key off. The mind, and what the key wrote, are untouched |
| Disconnect | Has an agent on this machine give up its key, which revokes it. Its sessions here attach to the mind kept on this machine |
| History | Every change to what the owner's [account](../primitives/ACCOUNT.md) owns, and any reading of a mind by whoever runs Tapestry |
| Status | Shows whether a mind is behind, and whether [background work](JOBS.md) is behind |
| Model | Chooses the model that draws facts in the [background](JOBS.md) for the minds on the owner's own machine, or none, after saying what it would send where |
| Read | Has sources the owner chose read into a topic of a mind, as the agent's `read` [tool](TOOLS.md) does, or says that a source is gone, so that what only it said is [withdrawn](../primitives/MEMORY.md) |
| Redraw | Takes back what was drawn from chosen [conversations](../primitives/EPISODE.md), or every one still kept, so the background draws them again. Shows what would go and asks first |
| Reembed | Makes a mind searchable again after Tapestry changes how it tells what memories mean, by reading every memory's meaning again. Nothing a memory says, and no evidence, changes. The mind can be used meanwhile, and stopping it leaves the mind as it was |
| Destroy | Deletes a mind completely, on the owner's explicit confirmation |
| Publish | [Shares](../capabilities/SHARE.md) a topic of a mind as a knodule, or a new version of one, after showing every memory that would go |
| Build | Makes a knodule, or a newer version of it, from sources the owner chooses: has them read into a mind kept for that knodule alone, draws what they say, and publishes it after showing every memory that would go |
| Quiz | [Quizzes](../capabilities/QUIZ.md) a knodule on the sources it was built from, and says what it answered, what it got wrong and why it missed |
| Mount | Mounts a knodule, or a newer version of it, into a topic of a mind, showing its name, description, publisher and size, and what a newer version would withdraw |
| Remove | Removes a knodule from a mind, showing what would be forgotten and asking first |

## Invariants

- **No session is ever attached to a mind its owner didn't choose.** Attaching is explicit, and a session can always tell which mind it is attached to.
- An agent with no choice made gets one default mind of its own, so ordinary use never needs a command.
- Commands never write or rewrite a memory or its evidence. The only ones that take anything away, destroying a mind, redrawing its conversations and removing a knodule, say what will go and ask the owner first.
- A mind a knodule is built in holds only what the knodule's sources say. No session attaches to it, and nothing else is read into it.
- Redrawing never runs alongside background work on the same mind, so no conversation is taken back halfway through being drawn.
- Disconnecting always leaves the machine without its key. When the key couldn't be revoked, it says that the key still stands, and how to revoke it.
- Revoking a key never takes anything from a mind. Only destroying does.
- A model that can't run on the owner's machine is never chosen. Choosing it says why, and changes nothing.
- Commands show only the signed-in owner's minds, and never reveal that other accounts or their minds exist.
- Destroying a mind is complete, the way forgetting a memory is: its memories, episodes, associations and evidence all go. Afterward nothing says what it held.
- A command that can't finish says so, and leaves every mind as it was. A mind is never left half-created or half-attached.
- Commands act only on minds the owner owns.
