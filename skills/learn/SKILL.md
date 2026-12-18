---
name: learn
description: Learns a subject into tapestry memory from sources on the web, so later conversations can answer from memory without looking it up. You choose the sources and tapestry reads each one in full. Use when the user asks you to learn, study or read up on a subject, or to remember what some pages or papers say.
argument-hint: "[--review] <subject>"
---

# Learn

Learn `$ARGUMENTS` from sources, so that this conversation and later ones can answer about it from memory. If the arguments start with `--review`, or the user asked to see the sources first, they review the sources before anything is learned from them.

1. **Choose the topic.** Pick the topic the subject belongs in, or create one and describe it with `tapestry_topics`. Tapestry keeps what a source says about the topic's description, so write a description that names what is worth keeping.
2. **Choose the sources.** Search the web, choose the sources most worth learning from, and give each to `tapestry_read` with the topic, and with `review: true` when the user is reviewing them. Open a source first only when you can't tell from its address and search result whether it's worth reading. Choose each source for the subject: don't follow a site's links just because they're there, since its most linked pages are usually index pages and boilerplate.
3. **Review, only when asked.** Show the user each source read: its title, address, number of passages and why you chose it. When they've said which to keep, call `tapestry_commit` with the ones to keep and the ones to discard.
4. **Draw them now.** For each reading kept, start the `tapestry:drawer` subagent in the background, one for each, with the reading's id and the model it runs on (sonnet unless you chose another). They draw while the conversation goes on. Without subagents, skip this: the readings are drawn once the conversation goes quiet.
5. **Note only what you conclude.** Tapestry reads each source in full and keeps what it says, so don't note it yourself. Use `tapestry_note` only for what you conclude across sources, which no one source says.
6. **Report.** Tell the user what you covered and which sources you gave it. A reading can be recalled once its drawer says it's drawn; a reading no drawer finished is drawn after the conversation. If `tapestry_read` said why a source couldn't be read, or a drawer stopped early, say so.
