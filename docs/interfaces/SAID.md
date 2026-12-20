# Said

Where the words of others come in. An agent talks with people and agents who aren't its user, and those words reach it inside a tool's result, a prompt, or text a harness or another plugin puts before it. None of these says by itself whose words it holds, so Tapestry has one way to say "these words were said by this person". Anything can use it: Tapestry knows no tool or harness by name.

## What is said about words

| | Means |
|---|---|
| the words | As they were said |
| `by` | The name of whoever said them |
| `self` | The agent said them, in this session or another. In place of `by` |
| `id` | A lasting name for these words, unique to where they live, such as `desk-7/m-41`. Optional. With it, the same words handed over again, by any of these ways and in any session, are recorded once |

## In a tool's result

A list called `said`, each entry one thing someone said:

```json
{"said": [
  {"id": "desk-7/m-41", "by": "Ann", "text": "The launch moved to Friday."},
  {"id": "desk-7/m-42", "self": true, "text": "Thanks, I'll tell the team."}
]}
```

An MCP tool puts it in the `_meta` of a content block, where the model doesn't see it: `{"type": "text", "text": "...", "_meta": {"said": [...]}}`. A result with structured content carries `said` at the top of that content instead, because Claude Code then hands hooks nothing else. `_meta` on the result as a whole never reaches a hook.

A tool that brings messages to the agent lists those it brought. A tool the agent sends with lists what was sent, as `self`.

## In text put before the agent

```html
<said by="Ann" id="desk-7/m-41">The launch moved to Friday.</said>
<said self id="desk-7/m-42">Thanks, I'll tell the team.</said>
```

`&`, `<`, `>` and `"` are escaped as in HTML, in the words and in the names. Marks are read in a prompt, in what a hook adds to the context, and in what a monitor prints. What isn't marked was said by whoever sent the prompt, and in what a hook or a monitor wrote it is nobody's words. A harness that prompts the agent as its user would marks everything that isn't its user's, its own words included, under its own name.

## Invariants

- **Words marked as someone's are never the user's,** whatever name the mark gives.
- Words a tool carries without saying, in this form, whose they are aren't recorded, and the agent is told so.
- [Recall](../capabilities/RECALL.md) before a turn looks for what was said in the prompt, never for the marks or for what a program wrote around them. A program's prompt that holds nobody's words is looked for as it is.
- An id never hides other words. The same id with another speaker or other words is another thing said.
- A name is what the tool or the harness says it is. Tapestry takes their word for who spoke, as it takes a source's address for where a page was found.
- Nothing else in a result, or in what a program wrote, is anyone's words. It never reaches an [episode](../primitives/EPISODE.md).
- What Tapestry itself puts before the agent is never read as someone saying it again.
