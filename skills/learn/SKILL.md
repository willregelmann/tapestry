---
name: learn
description: Learns a subject into tapestry memory from sources on the web, so later conversations can answer from memory without looking it up. You choose the sources and tapestry reads each one in full. Use when the user asks you to learn, study or read up on a subject, or to remember what some pages or papers say.
argument-hint: "<subject>"
---

# Learn

Learn `$ARGUMENTS` from sources, so that later conversations can answer about it from memory.

1. **Choose the topic.** Pick the topic the subject belongs in, or create one and describe it with `tapestry_topics`. Tapestry keeps what a source says about the topic's description, so write a description that names what is worth keeping.
2. **Choose the sources.** Search the web, choose the sources most worth learning from, and give each to `tapestry_read` with the topic. Open a source first only when you can't tell from its address and search result whether it's worth reading. Choose each source for the subject: don't follow a site's links just because they're there, since its most linked pages are usually index pages and boilerplate.
3. **Note only what you conclude.** Tapestry reads each source in full and keeps what it says, so don't note it yourself. Use `tapestry_note` only for what you conclude across sources, which no one source says.
4. **Report.** Tell the user what you covered and which sources you gave it. What you asked to be read isn't in memory until it's drawn after this conversation, so recall can't find it yet. If `tapestry_read` said why a source couldn't be read, say so.
