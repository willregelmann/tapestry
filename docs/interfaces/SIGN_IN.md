# Sign-in

The pages a person opens in their own browser to sign in to Tapestry, and to approve an agent that asks to connect to one of their [minds](../primitives/MIND.md). On the other side is a person, and the agent's host waiting to be approved: a host with Tapestry's own adapter, which gets the [hooks](HOOKS.md) and the [tools](TOOLS.md), or any MCP host that connects to the tools directly. This is where [accounts](../primitives/ACCOUNT.md) are opened and [keys](../primitives/KEY.md) come to exist.

## What passes

| Page | What it does |
|---|---|
| Sign in | Proves who the person is, with an identity they already have somewhere else. Their first sign-in opens their account |
| Approve an agent | Shows the agent and the machine asking, and what will be sent from them and kept. The person picks the mind, one they own or a new one they name there, and whether the key reads and writes or only reads, then approves or declines |

## Invariants

- Only people that whoever runs the server lets in can sign in. Anyone else is told so, and no account is opened for them.
- **A key comes to exist only here, by the account's person approving it.** Approving a key for a new mind creates that mind in their account.
- **The person always says which mind.** The page shows every mind they own and a new one they name there, and none is chosen until they choose it, however few there are.
- The approval says what will be sent from the agent's machine, how long it is kept, and whether it goes on to a model. It never promises more is remembered than the host can send: a host without Tapestry's hooks gets the tools, and nothing from its conversations is remembered on its own.
- The approval says whether the minds it offers are kept encrypted, naming any that aren't, and that whoever runs the server can read them either way. It says only what is true of that server as it stands.
- What the host is given goes to the host alone. No page shows it, and no tool ever does.
- The person's browser can be on another machine than the agent. They carry the answer back, and the host takes it only as the answer to its own request.
- A request lapses unless it's approved within a strictly limited time.
- Only the person in front of the page can approve. A page on another site can never sign in, approve or decline on their behalf.
- The pages show only the signed-in person's minds, and never reveal that other accounts or their minds exist.
- A sign-in or approval that couldn't be completed says so, and the host is given nothing.
