# Surprise, noticed as it happens

An exploration, written 2026-12-19. Nothing here is built or decided, and nothing is measured unless it says so, and the map in `docs/` doesn't follow it. The psychology was first written from general knowledge, then checked against the sources behind the `human-memory` knodule. Where a claim rests on one of them, it's linked. What follows for Tapestry is our inference, not theirs.

## The idea

A small model, Haiku, follows a conversation turn by turn and asks one thing: *was that expected?* When surprise passes a threshold, two things can happen:

1. **The moment is drawn** into memory, without waiting for the conversation to go quiet.
2. **If it contradicts a memory, the agent is told**, then and there. The agent can ask whoever it is talking to, look for itself, or carry on.

Today neither happens. Conversations are drawn after 30 quiet minutes, by a model asked which kinds of fact are worth keeping and never what was unexpected. A contradiction surfaces during the conversation only if recall happens to highlight the old memory and the agent notices the clash.

## Why people suggest it

- **Surprise is when there is something to learn.** What we predicted correctly teaches us little.
- **Noticing is cheap and constant, and working out why is slow and occasional.** A small model that notices and a larger one that draws have the same split.
- **Surprise is remembered along with what surrounds it.** See [below](#surprise-need-not-end-anything).
- **Confident mistakes are the ones best corrected.** Told the right answer, people fix errors they were sure of more often than errors they were unsure of ([Metcalfe & Finn, 2011](https://pmc.ncbi.nlm.nih.gov/articles/PMC3079415/)). Surprise drawing attention is one explanation. Already half-knowing the answer is another, and the authors favour giving it a part.
- **The wrong belief is the cue.** "We blamed the CDN and it was the connection pool" is useful when someone next suspects the CDN, so the memory has to hold the expectation as well as the truth.

When surprised, people ask what they expected, what happened, why they were wrong, what should have tipped them off, and when they'd get it wrong again. The small model only has to notice. The drawer can answer the rest, from what was said.

## Surprise need not end anything

An earlier version of this note suggested that surprise should *end* an exchange, because people divide experience where their predictions fail. That is one theory, and it's too simple:

- **Surprise isn't the only divider.** Error and *uncertainty* about what comes next each predict where people see a new event begin, and uncertainty was the stronger predictor in the one study we read ([Nguyen et al.](https://elifesciences.org/articles/107955)). Together they still leave some of it unexplained.
- **Surprise and prediction error may not be the same thing.** Whether one causes the other is unsettled ([Ofen & Chen, 2025](https://pmc.ncbi.nlm.nih.gov/articles/PMC12880735/)).
- **A striking event can strengthen what lies on both sides of it.** Weak memories from before and after can be kept because of it, best at a gap of about 30 minutes to 2 hours ([Dunsmoor et al., 2022](https://pmc.ncbi.nlm.nih.gov/articles/PMC9378568/)). A cut at the surprise would separate it from what it ought to preserve. Surprise can also help memory within seconds or minutes, which this mechanism is too slow to explain ([Quent et al., 2021](https://pmc.ncbi.nlm.nih.gov/articles/PMC8024513/)).
- **A boundary didn't stop a correction landing.** Moving people to another room between a false claim and its correction did no detectable harm to the correction ([Sanderson et al., 2022](https://pmc.ncbi.nlm.nih.gov/articles/PMC9292086/)). So boundaries may matter less here than we assumed.

None of these tests our question directly. Together they suggest keeping two things apart: **where an exchange ends**, and **which moments in it deserve drawing now**. Surprise marks a moment and its surroundings, and the exchange carries on.

## Three kinds of surprise

| Kind | Example | What it's compared with | What should follow |
|---|---|---|---|
| **Against a memory** | "Pickup is Thursdays now" | Memories near the turn | Tell the agent; draw |
| **Against something said earlier** | "It wasn't the CDN, it was the pool" | The last few turns | Draw what was expected and what was true |
| **Shown by the speaker** | "No, I already told you this" | The turn alone | Draw; perhaps look for a memory that should have come to mind |

Something merely new is not a surprise. Most turns should score near zero.

A surprise against a memory has several causes, and the small model shouldn't choose between them: the world changed, the memory was always wrong, the new claim is wrong, or both are true in different settings. That is why the agent may need to ask.

## How it might work

```mermaid
flowchart LR
    U[A turn arrives] --> R[Recall finds nearby memories]
    R --> J{Small model:<br/>was that expected?}
    J -- yes --> Q[Nothing happens]
    J -- surprise --> M[Mark the moment]
    M --> D[Draw, once it settles]
    J -- contradicts a memory --> A[Tell the agent]
    A --> C[Ask, check or carry on]
    C --> E[The answer is evidence]
```

**Where it looks.** After each turn, at everything said in it: the user's words, the agent's and tool results, beside the memories recall already found for it. The agent hears of a conflict at the next turn. Hearing before it answers would be better, but would hold up every reply by about two seconds.

**Two thresholds.** Drawing early costs a fraction of a cent, so it can fire easily. Interrupting costs attention and trust, so it needs more certainty.

**Mark first, then draw.** The surprising turn is often not the one that explains it: "that's odd" comes before "found it". Drawing at once would keep the puzzle and miss the answer. A surprise could mark the moment and be drawn a few turns later, or once surprise falls again. How to tell that it has settled is open.

**Draw around it, and carry on.** The drawer gets the marked moment with the turns before and after it. The exchange stays open, and the quiet pass still comes later for the rest. Two ways to do it:

- *Draw everything up to the settled point.* Each turn is still drawn once, and the next pass starts from there. This is the simpler one, since an episode can already be drawn in parts.
- *Draw only the surroundings, then the whole exchange later.* The later pass sees the full story, but must recognise what was already drawn.

**What the agent is told.** Something like: *"This may conflict with #412, 'Trash is collected on Tuesdays' (the user said it, 5 months ago)."* It's a possibility, not a finding. The agent already has the means to act: `tapestry_note` with `supersedes` when something changed, or `confirms` when the memory still holds.

**Whom to ask.** Whoever can settle it, if anyone can. When someone other than the user contradicts something the user said, they aren't in a position to overrule it, so it may have to wait for the user. With nobody there to ask, as in a scheduled run, the agent checks another way or leaves both claims standing.

## What we already know

From `PLAN.md`, on LongMemEval knowledge updates, held-out set of 30 statements with 10 candidate memories each:

| | Old values found, of 31 | False conflicts, of 248 | Median time | Cost a statement |
|---|---|---|---|---|
| Jev, cut-off 0.7 | 15 | 0 | 0.28s | $0.000074 |
| Haiku, low effort | 17 | 3 | 5.3s | $0.00048 |

- **Haiku is too slow to run before every turn,** at 5.3s here and 2.0s in [the first result](#the-first-result). Jev is quick enough, but the owner chose to stay with one provider. So Haiku checks after the turn, and the agent hears at the next one.
- **Either would miss about half.** That is tolerable for a nudge, so long as silence is never read as "nothing conflicts".
- **Few false alarms, but the sample is small.** Even Jev's none in 248 is still consistent with a true rate of about 1.2% a pair. At 10 candidates a turn, that could be a false alarm on roughly one turn in nine.
- **Only the first kind of surprise was tested,** on tidy statements. The first result below tests the others.
- **A warning from Jev.** An early wording of its "replaces" question retired about 19 unrelated memories per question. How the question is put matters a great deal.

## What it strains in the map

- **[Jobs](../docs/interfaces/JOBS.md): a job never draws from an exchange still in progress.** This rule may simply be wrong. What it protects is worth keeping: a conversation is never held up, and a half-told story isn't drawn as if it were finished. Neither needs the whole exchange to be over, only the moment to have settled. The rule already bends, since an exchange that never pauses is drawn after a day. It could become: *a job never holds up a conversation, and draws from one in progress only around a moment that has settled.* That would go through `map-project`, with a successor to [decision 0008](../docs/decisions/0008-a-conversation-is-drawn-an-exchange-at-a-time.md), once a measurement supports it. [The second result](#the-second-result) doesn't: drawing early gained too little to tell from chance, and ending the exchange at the surprise did worse.
- **[Episode](../docs/primitives/EPISODE.md): facts are drawn from each exchange once it is over.** This would change with the Jobs rule. What an exchange *is* would not.
- **Episode: no words go before facts have been drawn from them.** Surprise should add an early path, not replace the quiet one. Plenty worth keeping surprises nobody, such as a plan or a name.
- **[Verify](../docs/capabilities/VERIFY.md): a memory is checked only when it's about to be relied on, and the user is not nagged.** A contradiction alone isn't a reason to ask. The fixed limits on questions aren't built, and this would need them.
- **[Memory](../docs/primitives/MEMORY.md): only what happens outside the mind moves belief.** The small model's opinion is never evidence. The answer is.
- **[Topic](../docs/primitives/TOPIC.md): an unopened topic leaves no trace beyond a hint.** A conflict found there could name the topic, never the memory. Simplest is to check only what the session can already search.
- **Privacy.** With Haiku, nothing goes to a new provider: an owner who chose Claude to draw already sends it their conversations. But each message would be sent again, as it is said, with the memories near it. That should come under the same choice, and the owner should be told.

## What could go wrong

- **Nagging**, the likeliest way this ends up switched off.
- **Planting doubt.** A false alarm could lead the agent to distrust or replace a good memory.
- **Missing what's quiet.** "Four bikes now", said in passing, sounds unremarkable. It is a surprise only beside the memory that says three.
- **Surprise that teaches nothing.** Debugging is full of it: a typo, a test that failed once. Coding sessions could fire constantly while a home assistant's hardly ever do.
- **Half a story.** Drawn too soon, a wrong guess is stored as the answer. The later pass has to be able to replace it.
- **Leaning on reconsolidation.** It's tempting to say surprise opens an old memory to change. One small set of experiments supports that ([Sinclair & Barense, 2018](https://pmc.ncbi.nlm.nih.gov/articles/PMC6049395/)), but there it let *false* details in, and the wider theory is disputed: of 168 human studies reviewed, none met every proposed criterion ([Schroyens et al., 2022](https://doi.org/10.3758/s13423-022-02173-2)). Nothing here should depend on it.
- **Hindsight.** The drawer may invent an expectation nobody held. It should have to cite the turn where the expectation was voiced, before the turn that broke it.

## Finding out cheaply

Each step can end the idea, and the first three change nothing in how Tapestry behaves.

1. **Can it notice?** *Haiku can. See [below](#the-first-result).* Label surprising messages in the existing fixtures and some new conversations, across home, personal and work, including trivial surprises and quiet updates. Compare Haiku with embedding distance and with a plain search for words like "no" and "actually". If the word search does as well, use that.
2. **How often would it fire?** Replay conversations in order and count, for each kind of session. The owner's real ones need their consent first. Read a sample: would a person have been surprised there?
3. **Does it find what matters?** *A little, perhaps; not enough to change the rule. See [below](#the-second-result).* See whether marked moments are where the worthwhile facts came from, and whether pointing the drawer at them draws better memories from the same budget. Compare three ways on the same conversations: drawing when quiet, as now; drawing around a surprise while the exchange goes on; and ending the exchange there. This is the test of the Jobs rule.
4. **Does telling the agent help?** In `bench.scenario`, with real and false conflicts: does it ask when it should, stay quiet when it shouldn't, and leave good memories alone? `no-nag` has to hold, and it already fails in a quarter of runs on Sonnet.
5. **Does a later agent avoid the same mistake?** The result that matters most.

The two halves stand alone. Telling the agent about a contradiction needs no change to drawing, and drawing from surprise needs no interruption.

## The first result

`bench/surprise.py`, run once on 2026-12-19: 520 messages from 28 invented conversations, 51 of them surprising.

| | Surprises caught, of 51 | False alarms, of 469 | Median time | Cost a message |
|---|---|---|---|---|
| Search for words like "no" | 19 | 140 | none | none |
| Embedding distance, cut-off 0.5 | 33 | 273 | not measured | none |
| Haiku, low effort | 42 | 17 | 2.0s | $0.0005 |

- **The cheap tricks don't work.** Words are barely better than chance and distance is no better. Something that contradicts a memory is *like* the memory, which is probably why distance says nothing.
- **Noticing is possible.** Of Haiku's 17 false alarms, 11 came within two messages of a real surprise, mostly someone acknowledging it. Marking a moment rather than a message would fold those in.
- **Quiet contradictions are the hard part.** Haiku caught 22 of 24 surprises of the other kinds, and 20 of 27 against a memory. Most it missed were said in passing, such as "Cora took her car… we sang most of the way" when the memory says the user and Cora haven't spoken since 2023. These are also the ones the agent would most need to hear about.
- **Telling the agent is further off.** Asked only whether a message contradicts a memory, Haiku found 20 of 27 and was wrong 15 times. Ten of those followed a real surprise, when the memory had just been corrected and would no longer be there to contradict.

**How far to trust it.** One run. The conversations were written by one Claude agent and labelled by Claude twice, apart (they agreed on 520 of 525), so a person might label them differently. One message in ten is surprising here, probably more than in real conversations, so real alarms would be wrong more often. Every memory was in view, as recall wouldn't manage.

## The second result

`bench/moments.py`, 2026-12-19: 17 invented conversations in which Haiku's marks settled, each drawn three times in each of five ways, 255 drawings in all. An answer key of 91 facts and 57 claims that must not be stored was written by one Claude agent and checked by another before anything ran. 42 of the facts rest on a surprise. "Elsewhere" is a control: the same as "around", at moments picked at random.

| | Facts found | Facts about a surprise found | Memories stored | Forbidden claims stored, of 171 | Old memories replaced, of 63 |
|---|---|---|---|---|---|
| Quiet, as now | 92% | 90% | 326 | 2 | 30 |
| Around a surprise, then the whole | 95% | 94% | 414 | 6 | 27 |
| In parts, up to where each surprise settles | 90% | 89% | 362 | 8 | 27 |
| Ending the exchange at the surprise | 87% | 79% | 361 | 8 | 18 |
| Elsewhere, then the whole | 93% | 88% | 410 | 5 | 24 |

- **Ending the exchange at a surprise is worse.** It found 10 points fewer of the facts about surprises (95% interval 5 to 17) and replaced fewer old memories. The cut parts the surprise from what it goes against, so an early guess is stored as the truth ("reports-1 is the only host that runs the renderer") and what follows makes less sense.
- **Drawing around a surprise doesn't clearly help.** Against quiet it found 3 points more (0 to 6), for 27% more memories, three times the repeats and a few more forbidden claims. The quiet drawing already finds 92%, so there was little left to gain.
- **Where it looks may matter.** Against looking at random moments, it found 6 points more of the facts about surprises (2 to 11). That is one comparison of many, so it's a hint.
- **Reading each message once loses some context.** The simpler of the two designs, in parts, did no better than quiet on anything.
- **The real gap is replacing.** However it is drawn, fewer than half of the old memories that a conversation made out of date were replaced. Drawing once quiet stored 52 of the 63 new facts but replaced only 30 old ones, so the rest stand side by side. Sometimes the drawer has noticed: one stored fact says the count of 230 "differs from the 212 species recorded in an earlier memory", and still replaced nothing. Looking sooner doesn't fix that. Asking separately, once the facts are drawn, found more here but retired good memories on LongMemEval, so it wasn't adopted, and telling it that one occasion doesn't undo another didn't help (`bench/replacing.py`, in `PLAN.md`). Some of these are debatable (is someone who ate octopus still a vegetarian?), so the true figure is somewhat better.

**So the Jobs rule stands for now**, on the quality of what is drawn. The case left for drawing mid-exchange is time: a memory that another conversation could use before this one ends. This didn't measure that.

**How far to trust it.** Conversations of 17 to 48 messages, invented by Claude, and scored by Claude. The intervals come from drawing the 17 conversations again and don't correct for how many comparisons were made. Surprise might matter more in sessions long enough for the quiet drawing to miss things.

## Open questions

1. Does surprise build up over several turns and drain away, or is each turn judged alone? Alone is simpler to start with.
2. What tells us a surprise has settled? And how far on each side of it should the drawer look?
3. Should a highly surprising memory start out easier to recall, as it does in people? It mustn't start out more *believed*.
4. Should surprise spend the ordinary drawing budget or have its own?
5. Can a model that runs locally do this well enough? Does every message need a call, or would one a turn do?
6. If a memory was in view and the agent still got it wrong, is that a surprise about the memory or about the agent?
