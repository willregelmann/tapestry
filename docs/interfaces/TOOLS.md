# Tools

What the agent holds: the manual path into and out of memory. The model in conversation reaches its [mind](../primitives/MIND.md) through these tools, which are the same in every host, and through the highlights and hints that the [hooks](HOOKS.md) put into its context before each turn, which these tools follow up.

The user doesn't call them. Whatever the user wants from their memory, they ask the agent for. An owner can also look at a mind and change it themselves, through the [viewer](VIEWER.md).

## Tools

Tools are grouped by what they're allowed to do. Exact inputs and outputs belong to the contracts.

**Read** (these never change anything)

| Tool | Returns |
|---|---|
| `recall` | A deliberate search beyond what arrived automatically, with the same labels. It can name topics to search alongside the general topic |
| `why` | The evidence behind a memory: who said it, when, what has confirmed or contradicted it since, and, while its [episode](../primitives/EPISODE.md) is kept, the words |
| `introspect` | What stands out across the whole mind, or inside one topic: [counted, never judged](../capabilities/INTROSPECT.md), and only when the user asks for their memory to be looked over |
| `topics` | The topics at the top, or the topics under one it names, each with its description, how much it holds and how many topics sit under it, and which are open. Never their contents |

**Session**

| Tool | Effect |
|---|---|
| `open` / `close` | Opens a topic for every lookup in this session, or closes it |
| `describe` | Creates a topic, at the top or under another, or rewrites its description, as a change |
| `move` | Moves a topic and everything under it, or onto another topic, after the user confirms, as a change |

**Changes** (each recorded, and able to be undone)

| Tool | Effect |
|---|---|
| `associate` | Links two memories it already holds, or strengthens or weakens what links them, with its reason |
| `changes` | Lists the [changes](../primitives/CHANGE.md) made to the mind, and undoes one, or everything a session changed |

**Working memory** (never evidence)

| Tool | Effect |
|---|---|
| `working` | Lists the [working memory](../primitives/WORKING_MEMORY.md) in view, writes one in a topic with or without an end, rewrites one, optionally with a new end, or removes one |

**Sharing** (only when the user asks, after they agree to what it shows)

| Tool | Effect |
|---|---|
| `knodule` | [Shares](../capabilities/SHARE.md) a topic as a [knodule](../primitives/KNODULE.md), or mounts, updates or removes one, as the owner's [commands](COMMANDS.md) do |

**Evidence** (every call carries its source)

| Tool | Effect |
|---|---|
| `read` | Has a source the agent chose read into memory, by where it is found: a web page, a paper or a document, for a topic. It reads the source at once, and says what it is or why it can't be read. What it teaches is [drawn](../capabilities/CONSOLIDATE.md) by a subagent in the session or in the background, and recall can't find it until then. When the user asked to review the sources, the reading is held |
| `commit` | Keeps or discards readings held for the user's review, once the user has said which |
| `draw` | Draws a reading now, for a subagent in the session: claims it, gives it a window of the source at a time with the instructions the background drawer is given, and keeps what it proposes for each window through the same checks |
| `note` | Records a fact deliberately ("remember that…"), from whoever said it, optionally filed under topics, [associated](../primitives/ASSOCIATION.md) with the recalled memories it builds on, and superseding one it corrects. It also records the user's answer that a memory they were asked about is still true |
| `file` | Files memories it already holds in other topics, or takes them out, as a change |
| `forget` | [Forgets](../primitives/MEMORY.md) a memory completely, after the user confirms |

## Invariants

- The agent reaches its mind only through these tools and the recall that arrives each turn.
- It can reach only the mind its session is attached to, and only the general topic plus the topics it names or opens.
- **The agent's use of a memory is never evidence.** Recalling, repeating or relying on a memory doesn't make it more believed.
- **Whatever the user asks of their memory, the tools can do:** say what's remembered about something, say why it's believed, correct it, or forget it. A correction from the user supersedes the memory and is never argued with.
- Ordinary use never requires the user to learn Tapestry. What is remembered changes through the agent, in conversation, unless the owner chooses to change it themselves. Outside conversation, the owner chooses among minds, which agents reach them and which knodules they mount, through [commands](COMMANDS.md), and looks at and changes one, through the [viewer](VIEWER.md).
- The agent is told how to read what it recalls: how well it matches, how much it's believed, and when to consider reconfirming. It is expected to say what a memory does and doesn't establish, rather than asserting it.
- The agent is told what working memory is for wherever it can write one: what has to outlast the session, and nothing that matters only within it.
- **The agent chooses what to read, and Tapestry does the reading.** The agent is never asked to note what a source it can have read says, and is told that what it asked to be read isn't in memory until it is drawn. A subagent drawing a reading proposes facts and never writes a memory by any other way, and it never chooses what is read.
- A reading is held for review only when the user asked to review the sources. Reviewing is never a step every reading waits on.
- A source is fetched from where the mind is. A server fetches only what is on the public web, never what only its own machine or network can reach, and says so when it refuses.
- Tool output stays within the agent's budget. It never drops the labels on what it returns.
