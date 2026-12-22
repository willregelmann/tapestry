# Hooks

Where a host hands Tapestry control. The host is the runtime Tapestry lives inside: Hermes Agent, Claude Code or the Claude Agent SDK. The host runs the conversation, and Tapestry remembers it. Each host has hooks of its own, and a thin adapter maps them onto one fixed set.

## Hooks

| Hook | Tapestry does | Hermes | Claude Code / Agent SDK |
|---|---|---|---|
| Session starts | Attaches the session to its [mind](../primitives/MIND.md), mounts the [knodules](../primitives/KNODULE.md) its place carries, opens the session's [topics](../primitives/TOPIC.md) and those knodules, gives standing instructions, and puts the [working memory](../primitives/WORKING_MEMORY.md) of the topics it searches, and [recall](../capabilities/RECALL.md)'s hints for the session's place, into context | Provider start-up | Session-start hook |
| Before a turn | [Recall](../capabilities/RECALL.md), and puts its highlights and hints into context | Prefetch | Prompt-submit hook |
| After a turn | Adds the turn, and what was recalled into it, to the session's [episode](../primitives/EPISODE.md), and has [background jobs](JOBS.md) draw its facts once the conversation goes quiet | Turn sync | Stop hook, reading the new part of the transcript |
| Before context is compacted | Adds anything about to be lost to the episode, so facts can still be drawn from it | Pre-compress | Pre-compact hook |
| Session ends | Adds what is left, closes the episode, and starts background jobs, which draw what is left | Session end | Session-end hook |
| A tool's result carries [what someone said](SAID.md) | Adds each of those words to the episode, as whoever said them, and puts the highlights that what others said [brings to mind](../capabilities/RECALL.md) into context | None: the agent notes what matters | Post-tool hook, for tools of MCP servers |
| The host's built-in memory is written | Adds what was written to the episode, as something the agent wrote | Memory-write notification | Writes to its memory files |

```mermaid
sequenceDiagram
    participant H as Host
    participant T as Tapestry
    participant J as Jobs
    H->>T: Session starts
    T-->>H: Attaches the session to its mind, opens the session's topics, gives standing instructions, and hints for the session's place
    loop Each turn
        H->>T: Before a turn
        T-->>H: Highlights and hints, put into context
        H->>T: After a turn
        Note right of T: Adds the turn and what was recalled to the episode
        T->>J: Starts background jobs, once the conversation goes quiet
    end
    opt A tool's result carries what someone said
        H->>T: The result
        Note right of T: Adds each of those words to the episode, as whoever said them
        T-->>H: Highlights of what they bring to mind, when there are any
    end
    opt Context is about to be compacted
        H->>T: Before context is compacted
        Note right of T: Adds anything about to be lost to the episode
    end
    opt The host's own memory is written
        H->>T: The write
        Note right of T: Adds it to the episode, as the agent's words
    end
    H->>T: Session ends
    Note right of T: Adds what is left, closes the episode
    T->>J: Starts background jobs
```

The agent's [tools](TOOLS.md) are served through each host's own tool surface: provider tools in Hermes, an MCP server in Claude Code and the Agent SDK. Any MCP host can also connect to the tools directly, through [sign-in](SIGN_IN.md), without hooks.

## Which mind a session attaches to

Each adapter tells Tapestry which mind a session attaches to, which topics to open, the place the session happened in, if it has one, and the knodules that place carries:

- **Hermes:** each agent's profile (Ash, Wren) holds its own key on that machine, approved for that agent's mind. It opens no topics by default, and a session has no place.
- **Claude Code and the Agent SDK:** an agent is the configuration directory its Claude Code runs with. Each holds its own key on that machine, approved for that agent's mind, unless the user attaches the session to another of their minds through [commands](COMMANDS.md). The session's place is the current project, named after the repository, whichever of its checkouts on the machine the session is in, and the session opens that topic. The knodules it carries are the files in that checkout's `.tapestry/knodules` folder, and those its `.tapestry/knodules.toml` names in other git repositories, such as ones on GitHub, each at a tag, a branch or a commit. They are read with whatever access the person's own git has on that machine, and naming one can never run anything there.

Subagents use their parent's mind. A session attaches only to a mind its agent holds a [key](../primitives/KEY.md) to on that machine, and the same repository checked out on two machines is one place.

## Invariants

- One core, many adapters. Adapters translate between the host and Tapestry and contain no memory logic. A behaviour that differs by host is a bug.
- **Only what is known to come from the user's own hand is the user's.** A prompt can also come from a program, another agent or the host itself, in the same place and looking the same. The host's record of who sent a prompt decides. One from another agent is that agent's, one whose sender can't be told is someone's, not known who, and what the host wrote itself is nobody's and isn't recorded.
- The host never reaches a mind's storage directly.
- Host quirks are absorbed by the adapter, never by the core. Examples:
  - a loader that only finds plugins by scanning for certain text;
  - a sanitizer that deletes certain text from memory content;
  - a runtime that quietly swallows errors raised during recall.
- A host missing a hook gets a visible fallback, never silent memory loss.
- A session reaches its mind the same way wherever the mind is, on its own machine or on another. What it is told when it can't, and what becomes of its turns, is the same too.
- **What Tapestry keeps running on a machine between hooks answers only the person it runs as.** Nobody else on the machine can reach it, and nothing on a network can. It starts when a hook needs it, stops once it's unused, and gives way to a newer version, with nothing for the person to do. A turn or a request that comes just as it starts, stops or fails is still answered, or the session is told that it wasn't.
- Connecting a host needs no command. A host with no key for its session sends the person to [sign-in](SIGN_IN.md) itself, and until they approve, the session is one that can't reach its mind.
- The host's built-in memory keeps working. What the agent writes there is the agent's own words in the episode, drawn like anything else it said: never a memory on its own, and never a replacement for what the user said.
- Moving between hosts or machines loses nothing. The same mind can be attached to from any host, on any machine, by any agent holding a key to it.
- **A machine that can't reach its mind keeps the session's turns, and adds them to the episode once it can.** Until then, recall says it failed, and kept turns are never shown as remembered. They're only ever added to the mind their session was attached to, with the moments they happened and the key they came from, and a turn added twice is added once. A read-only key keeps nothing.
