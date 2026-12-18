# Quiz

Tests whether a [knodule](../primitives/KNODULE.md) holds what its sources say, the way a person who studied a subject is tested on it. Questions are written from the sources, each with the answer the sources give. A fresh agent that has nothing but the knodule answers them through [recall](RECALL.md), and each reply is graded against the sources' answer. Beside it, the same agent answers with no memory at all, so what the knodule adds can be told from what the agent knew anyway.

A miss has one of two causes, and each is fixed somewhere different: the knodule never held the fact, or it held it and recall didn't bring it to the agent. A quiz says which.

Writing the questions and grading the replies take judgment, so a model makes both calls. What the agent can reach, and how a failed grade counts, are fixed.

## Invariants

- **Questions come from the sources alone.** Neither the knodule nor anything drawn from the sources shapes them, so a fact the knodule lost is still asked about.
- **The agent answering reaches nothing but the knodule.** It has no web, no files and no other memory: it remembers only what the knodule holds.
- A quiz changes no knodule and no mind that anyone keeps. The memory the agent answers from is made for the quiz and thrown away.
- A reply is graded only against the sources' answer: correct, wrong, or no answer. A grade that couldn't be given is counted as an error, never as correct.
- What a quiz reports is a sample of what the knodule holds, never a proof of it, and says how many questions it rests on. It measures whether the knodule holds what its sources say, never whether the sources are right.
