# The person always says which mind a key reaches

## Context and Problem Statement

A person who owned exactly one mind approved every later agent into it without choosing. Tapestry and Front Desk serve the same agents and the same people, and each asks the person at the same moment, approving a client, which of their minds or identities it gets. They asked in different ways: Tapestry picked the only mind, and Front Desk picked the person themselves. The agents are persistent, so each is approved rarely and keeps what it was given until it is revoked. How should the person say what a client gets?

## Decision Drivers

* The same person approves the same agent in both, and the choice should work the same way.
* A persistent agent is approved once for each machine, so a choice costs little.
* A second agent approved into the first one's mind writes into it, and what it wrote has to be found and taken out again.

## Considered Options

* Nothing is chosen until the person chooses it
* The only mind is chosen, and a new one is offered beside it
* The mind is chosen by the name the client gives itself

## Decision Outcome

Chosen option: "Nothing is chosen until the person chooses it", because the owner asked for both projects to choose in the same way, and this is the one rule that fits a person with no mind, one or several, and Front Desk's identities as well.

### Consequences

* Good, because approving a second agent never joins it to the first one's mind by default.
* Good, because the rule has no case for how many minds a person owns.
* Bad, because connecting another machine to a person's only mind takes one more click.

### Confirmation

* [Sign-in](../interfaces/SIGN_IN.md), [Key](../primitives/KEY.md).

## Pros and Cons of the Options

### The only mind is chosen, and a new one is offered beside it

* Good, because a person with one mind approves with one click.
* Bad, because a second persistent agent joins the first one's mind unless the person notices.

### The mind is chosen by the name the client gives itself

* Good, because an agent that names itself would reach its own mind on every machine.
* Bad, because most MCP hosts send the host's name, not the agent's, and a client can give any name.
