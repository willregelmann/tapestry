# Recall

Given the current moment in a conversation, brings back what the agent remembers that bears on it. It happens on two paths. Asked by the agent through a [tool](../interfaces/TOOLS.md), it returns what it finds. On the automatic path, before every turn without being asked, it shows only highlights, the few memories that clearly bear on the moment, and hints at where more may be: further matches it found, and unopened topics that hold something bearing on it. Context is the agent's to spend, so the automatic path stays small and the agent looks further when it decides to. At the start of a session nothing has been asked yet, so nothing can clearly bear on the moment: recall shows no highlights then, only hints at where memory holds something about the session's place, or about the mind as a whole when the session has no place. Where a piece of work was left is what [working memory](../primitives/WORKING_MEMORY.md) keeps in view, and the first prompt brings its own highlights. A few [memories](../primitives/MEMORY.md) are reached directly. [Associations](../primitives/ASSOCIATION.md) then carry recall outward to what those memories bring to mind. What it can reach is set by the [topics](../primitives/TOPIC.md) being searched.

The judgment lies with the agent that receives the results, which weighs what came back and decides whether to follow a hint. Recall's job is to make that weighing honest.

## Invariants

- **Automatic recall shows highlights and hints, never everything it found.** Highlights are strictly few, each shown in full with its labels. A loose match is never a highlight, and a moment that nothing clearly matches gets none.
- What someone says to the agent partway through a turn, through a tool, brings memories to mind as a prompt does: highlights only, never one the session has had already, and nothing at all when none clearly bears on it.
- A hint says where more may be, never what it says, and following it with a lookup shows what it pointed at.
- **A session never starts as a stranger by default.** Before its first turn, it is shown the topics it can search, the working memory in view, and hints at where memory holds something about its place, from the general topic and the topics the session opens, so the agent starts knowing where to look.
- A session start shows no highlights. A memory first comes into a session because the conversation clearly bears on it, or because the agent looked for it.
- What a session starts with is never a separate summary kept beside the mind. Its hints come from recall like any others, and are as current as the mind is.
- A memory reached through an association, rather than matched to the moment, says so, and names the memory that brought it to mind.
- **Every result carries two labels that can't be mistaken for each other:**
  - how well it matches the moment;
  - how much it's believed, and why ("you said it, last confirmed five months ago").

  They're never merged into one number or described in the same words.
- **A result never implies more certainty than its memory's evidence supports**, in its wording, its ordering or its labels.
- A memory that is only loosely related is labelled that way. It's never passed off as an answer.
- Recall never settles a disagreement. When two current memories that disagree both come to mind, each is shown as its own evidence supports, and neither is hidden or marked down because of the other.
- Recall never presents a superseded or withdrawn memory as current. When the history matters, one can be shown, marked as superseded or withdrawn.
- **Recall that fails says it failed.** An agent is never shown "nothing relevant" when the mind wasn't searched.
- Recall fits the agent's budget. When it has to leave things out, it drops the weakest matches first, never the labels on what it keeps.
