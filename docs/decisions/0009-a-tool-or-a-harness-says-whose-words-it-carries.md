# A tool or a harness says whose words it carries, in one form any of them can use

## Context and Problem Statement

An agent that works with others is told things by people and agents who aren't its user. Those words came through tool results, which were never recorded, or through prompts, all of which were recorded as the user's. How does Tapestry learn who said what, when neither says so by itself?

## Decision Drivers

* Nothing that isn't known to be the user's words is attributed to the user.
* Tapestry doesn't depend on any tool or harness, or know one by name.
* The same words can reach two sessions of one mind by different ways, and are one thing said.
* Claude Code 2.1.348 hands hooks a content block's `_meta`, or structured content in place of the blocks, and never a result's own `_meta`.

## Considered Options

* One form, `said`, that a tool's result or a mark in text carries
* An adapter in Tapestry for each messaging tool
* Have the drawing model work out who spoke from tool output and prompts

## Decision Outcome

Chosen option: "One form, `said`, that a tool's result or a mark in text carries", because only the tool or the harness knows who spoke, and any of them can say it.

Someone who is neither the user nor the agent is a source of their own, with their name in it. A prompt is the user's only when the host's record says it was sent by hand. One whose sender can't be told is someone's, not known who.

### Consequences

* Good, because a fact someone else stated is their claim, weighed and shown as theirs.
* Good, because a name can't make anyone the user.
* Bad, because a tool that doesn't use the form is still not recorded.
* Bad, because a program that prompts with a person's own words, as `claude -p` does, has them recorded as someone's until it marks them, and even then as that person by name and not as the user.
* Bad, because a hook runs after every call to an MCP tool, about an eighth of a second on the machine it was measured on.

### Confirmation

* `tests/test_claude_code.py`: each kind of prompt, each place the form can be, and words recorded once by id.
* `tests/test_consolidate.py`: who a drawn fact is attributed to, and what someone else can replace.
* `bench/extraction/work-others-messages.toml`.
* [Said](../interfaces/SAID.md), [Hooks](../interfaces/HOOKS.md), [Evidence](../primitives/EVIDENCE.md).

## Pros and Cons of the Options

### An adapter in Tapestry for each messaging tool

* Good, because tools wouldn't change.
* Bad, because Tapestry would know each tool by name and break when one changes its output.

### Have the drawing model work out who spoke from tool output and prompts

* Good, because nothing outside Tapestry changes.
* Bad, because all tool output would be kept and sent to the model, and who spoke would be a guess.
