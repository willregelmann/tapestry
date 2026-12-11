# Sign-in

The pages a person opens in their own browser to sign in to Tapestry, and to approve an agent that asks to connect to one of their [minds](../primitives/MIND.md). On the other side is a person, and the agent's host waiting to be approved: a host with Tapestry's own adapter, which gets the [hooks](HOOKS.md) and the [tools](TOOLS.md), or any MCP host that connects to the tools directly. This is where [accounts](../primitives/ACCOUNT.md) are opened and [keys](../primitives/KEY.md) come to exist.

## What passes

| Page | What it does |
|---|---|
| Sign in | Proves who the person is, with an identity they already have somewhere else. Their first sign-in opens their account |
| Approve an agent | Shows the agent and the machine asking, and what will be sent from them and kept. The person picks the mind, one they own or a new one they name there, and whether the key reads and writes or only reads, then approves or declines |

## Invariants

- **A key comes to exist only here, by the account's person approving it.** Approving a key for a new mind creates that mind in their account.
- **A person who owns no mind, or exactly one, approves without choosing a mind.** Their first approval makes their mind, and every later one reaches it unless they ask for a new one.
- The approval says what will be sent from the agent's machine, how long it is kept, and whether it goes on to a model. It never promises more is remembered than the host can send: a host without Tapestry's hooks gets the tools, and nothing from its conversations is remembered on its own.
- What the host is given goes to the host alone. No page shows it, and no tool ever does.
- A request lapses unless it's approved within a strictly limited time.
- Only the person in front of the page can approve. A page on another site can never sign in, approve or decline on their behalf.
- The pages show only the signed-in person's minds, and never reveal that other accounts or their minds exist.
- A sign-in or approval that couldn't be completed says so, and the host is given nothing.
