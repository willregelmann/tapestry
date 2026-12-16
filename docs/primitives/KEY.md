# Key

What lets one agent, on one machine, attach to one [mind](MIND.md). A key comes from the person whose [account](ACCOUNT.md) owns the mind approving an agent that asked to connect, through [sign-in](../interfaces/SIGN_IN.md), and the approval names the mind. Ash on the workstation and Ash on a laptop hold two keys to the same mind. Claude Code and Ash can each hold a key to the same mind, and every entry they write says which of them it came from.

Every session attaches through exactly one key. That is how a mind knows which agent, on which machine, each thing came from, and why one agent or one machine can be cut off without touching anything else.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Requested : an agent on a machine asks to connect
    Requested --> Active : the owner approves it, for a mind
    Requested --> [*] : declined, or not approved in time
    Active --> Revoked : the owner revokes it
    Revoked --> [*]
    note right of Revoked
        What it wrote stays in the mind,
        still attributed to it
    end note
```

## Invariants

- **A key names one agent, one machine and one mind.** It never lists, reads or writes any other mind, even one owned by the same account.
- A session attaches only to a mind its agent holds a key to on that machine.
- A key exists only once the owner approves it, for a mind they choose as they approve. The approval shows the agent and the machine the request names, and the person says whichever it leaves out, so two keys can always be told apart.
- **The host holds a key, and Tapestry never shows it.** It's in no conversation, no tool's answer and no page, so neither the agent nor the owner approving it is given it, and Tapestry keeps only what it needs to recognise it. A host with Tapestry's own adapter keeps it among the files of the operating-system user it runs as, so an agent that can read those files can read its key.
- A key lasts until the owner revokes it. An agent running when nobody is there never needs the owner to approve it again.
- A key reaches its mind either to read only, or to read and write. A session on a read-only key is told that nothing it says will be remembered. It's never shown as remembering when it isn't.
- **Every entry a session writes names the key it attached through**, so which agent wrote it, and from where, is always known, and everything a key wrote can always be found.
- Revoking a key takes effect on the next thing it tries. What it already wrote stays in the mind, still attributed to it.
- An agent whose key is missing, refused or revoked is told so. It's never shown an empty mind in place of one it couldn't reach.
