# Tapestry: build plan

How we build what [`docs/`](docs/INTENT.md) describes. The map says *what* must hold, and this plan says *how* and *in what order*. If the plan and the map disagree, the map wins, and this plan gets fixed.

## Context

Tapestry replaces `mnemonic` (`~/.hermes/plugins/mnemonic/`), a single-file Hermes memory provider. mnemonic stores facts in SQLite, finds them with MiniLM ONNX embeddings plus FTS5 keyword search, and labels each result with a cosine "confidence band". It works, but it has several gaps:
- no scoping
- no model of how a fact changes over time
- no way to verify or retire a fact
- no structure between memories
- only one host

Mnemosyne was reviewed as a fork candidate and rejected. Its defaults work against strict isolation, and it has no belief maintenance.

## Architecture

### Packages
- **`tapestry` core:** a Python library that holds all the logic. Hosts never talk to storage directly.
- **Hermes adapter:** a `MemoryProvider` that calls the core in-process. Mnemosyne's `MnemosyneMemoryProvider` is the wiring reference.
- **Claude Code plugin:** hooks that call a `tapestry` command-line tool at each [moment](docs/interfaces/HOOKS.md), plus an MCP server for the [agent tools](docs/interfaces/TOOLS.md). The Agent SDK loads the same hooks and MCP server. Neither `plugin.json` nor the marketplace entry sets a version, so Claude Code takes the commit as the plugin's version and every merge to `main` reaches `/plugin update`. CI (`.github/workflows/ci.yml`) runs the tests, with the pinned embedding model, on the oldest Python `pyproject.toml` accepts and on a current one, and `claude plugin validate` on both manifests.
- **Scheduler:** a small runner triggered at session end, plus a lightweight timer. It runs [background jobs](docs/interfaces/JOBS.md) independently of the host.
- **Viewer:** `tapestry view` serves one static page and a little JSON from a stdlib HTTP server on 127.0.0.1 (`tapestry.viewer`, `viewer.html`), for the [viewer](docs/interfaces/VIEWER.md). The server serves the same page and the same JSON to the owner, able to change a mind (stage 6, step 5); `tapestry view` stays read-only for a mind on this machine. The mind is opened with `Mind.reading`: SQLite `mode=ro` plus `query_only`, so the store refuses every write, and a mind on another schema version, or missing a table this version would add, is refused rather than migrated. Labels come from the same `render` and `belief` functions as the agent's; Try recall runs `recall.before_turn` and shows `render.automatic` verbatim, beside a deliberate `Mind.recall` at the tool's limit. Notices about work that is behind are read with `Ledger.peek`, so the next session is still told. Every request carries a random token and a loopback `Host`, and the page's CSP allows connecting only to itself. The web view is a hand-written canvas force layout: no third-party script to vendor, and nothing fetched. Every memory pushes every other away, through a Barnes-Hut quadtree, associations pull, and memories are kept from overlapping, so a densely associated topic shows its groups rather than one even disc; the view refits whenever the memories shown change. In Claude Code, the `view` skill (`/tapestry:view`) runs `bin/tapestry --plugin-data ${CLAUDE_PLUGIN_DATA} view --detach`, since a skill's command can't set the environment: the launcher takes the data dir as an argument. `--detach` starts the server in its own session, prints its address, and the server shuts down after 30 minutes without a request. The launcher's source fingerprint covers `.html` as well as `.py`, so a change to the page rebuilds the runtime.

### Storage
Each [mind](docs/primitives/MIND.md) is its own SQLite file, e.g. `~/.tapestry/minds/<owner>.db`. Owners are Ash and Wren (Hermes profiles) and Will (Claude Code and the SDK). Owner keypairs, signed writes and per-mind encryption are deferred. Stages 6 and 7 move minds off the machines that use them, into one place that serves each mind.

| Primitive | Storage |
|---|---|
| [Memory](docs/primitives/MEMORY.md) | `memories`: id, content (never edited, by trigger), embedding + model tag, volatility class, superseded_by, created_at. `drawn_from` names the episode turns a memory came from, so forgetting it can take their words |
| [Episode](docs/primitives/EPISODE.md) | `episodes`: session id, place, started_at, ended_at, `drawn_through` (the last turn facts were drawn from). `turns`: one row per thing the user or the agent said, never edited, keyed so a transcript read twice adds it once. `recalled`: which memories were in mind at each moment. `spent_turns` keeps only the keys of turns that expired or were forgotten, so they never come back |
| [Association](docs/primitives/ASSOCIATION.md) | `associations`: src, dst, strength (0–1), last_used_at. Directed, one kind, unlabeled. Written by `Mind.remember`, both ways, at 0.5, and by hand through `change.associate` |
| [Evidence](docs/primitives/EVIDENCE.md) | `evidence`: memory_id, kind (observe / confirm / contradict / supersede / file / unfile), source, strength, episode ref, trigger, reasoner model if any, ts. Only ever added to |
| [Change](docs/primitives/CHANGE.md) | `changes`: act, what was there before and after as numbers and names, reason, session, who, when, and the change it undoes if any; only the reason can be blanked, by trigger. `change_memories` names the memories each touches, so forgetting one takes those reasons. Both tables are made the first time a change is, and are not part of the mind's schema |
| [Topic](docs/primitives/TOPIC.md) | `topics`: id, name, description. `memory_topics` joins memories to any number of them; a memory in none is in the general topic, which every lookup searches. "general" is never a topic name |
| [Knodule](docs/primitives/KNODULE.md) | A JSON file, never written by a mind that mounts it. In a mind: `knodules` (name, version, publisher, description, published_at, the topic it sits in) and `knodule_memories` (memory, knodule, identity), both made on first mount; its memories are rows in `memories` |

A mind written by version 2, which kept turns as memories in `session.*` namespaces, is migrated the first time it's opened (`tapestry.migrate`): a copy is kept, each turn moves into its session's episode, and the namespace tables become topic tables. A view named `scopes` makes runtimes from before refuse the file rather than recreate their old tables in it.

### Belief

The belief model was chosen from the comparison in `research/confidence_sim.py`.

```
p_now = σ(L) · 2^(−(t − t_L)/h_class)                 # right when last checked × still true now
on evidence: L ← clamp(logit(p⁻) ± w·logit(r_source), ±6);  t_L ← t_evidence
```

- **Half-lives by volatility class:**
  - immutable: 50y
  - stable: 3y
  - preference: 1y
  - project: 60d
  - transient: 3–14d
  - dated: an explicit end date
- **Source reliability defaults:**
  - user confirmed when asked: .98
  - user said it: .95
  - tool: .90
  - web: .75
  - another agent: .70
  - agent inference: .65
  - silence after a stated assumption: .60
  - the agent's own use of a memory: 0
- Nothing is cached: belief is replayed from evidence on every read.

### Judgment
A model proposes and the mind decides ([Memory](docs/primitives/MEMORY.md)). The judge is Jev through the Vercel AI Gateway, pinned to `typesafe-ai/jev-1.13.0` and restricted to TypeSafe on every request. Will agreed to memories going to it (2026-10-20), for judging only. The consent in `bench/gate/README.md` for Foil's transcripts still stands as written for that experiment. No zero-data-retention flag is sent, because the gateway refuses it on the plan the key is on, so protection rests on Vercel's and TypeSafe's published terms.
- **Conflicts.** The background run (`tapestry jobs`, started by the session-end hook in Claude Code and in Hermes, whatever other sessions are open; one at a time, under a file lock, and capped per run) compares each current memory with its nearest neighbours. A pair Jev rates at 0.7 or more, or Claude calls a conflict, is recorded as `contradict` evidence on both memories, from the other one's source, naming the prompt and the model. Neither is superseded: which is right takes more than the model's say-so. Recall shows the pair together and labels each CONFLICTS with the other, only when both are visible to the lookup.
- **Who judges, in the plugin.** The plugin's `userConfig` (`judge`, `jev_key`) reaches the hooks, and so the job, as `CLAUDE_PLUGIN_OPTION_JUDGE` and `CLAUDE_PLUGIN_OPTION_JEV_KEY`, and it takes precedence over the file and the command. The runtime is built by `bin/tapestry` into `${CLAUDE_PLUGIN_DATA}` and rebuilt when a fingerprint of `pyproject.toml` and `src/` changes; minds and the model stay in `~/.tapestry`.
- **Who judges.** `tapestry judge-with jev|claude|none` writes `~/.tapestry/config.json` and prints what is sent where. With no choice, Jev is used for conflicts if its key is there (`$TAPESTRY_JEV_KEY_FILE`, or `~/.tapestry/jev.key`), since placing the key is the owner's act; Claude is used only when chosen; otherwise nothing is sent. A model that was chosen but can't run is reported to the next session and never swapped for another.
- **Measured twice** (`bench/judge_compare.py`; 30 LongMemEval knowledge-update statements with 10 candidates each, then 30 different ones, settings fixed before the second; 31 real old-value turns each; the labels count a changed value as a conflict, which understates every judge). On the held-out set: Jev at a 0.7 cut-off found 15 of 31 with 0 false conflicts in 248, at 0.28s median and $0.000074 a statement; Haiku through `claude -p --effort low` found 17 with 3 false, at 5.3s and $0.00048; Haiku at default effort found 17 with 6 false, at 5.7s and $0.00077. Jev at 0.9 found 2 on both sets, so 0.9 was wrong and the cut-off is now 0.7. Haiku at low effort is the default for `ClaudeJudge`. Neither judge is wired as the default yet.
- **Not done.** Spend isn't tracked beyond a cap of 25 memories and 10 episodes per run.

### Drawing facts
[Consolidate](docs/capabilities/CONSOLIDATE.md) is `tapestry.consolidate`, run by `tapestry jobs`. Only Claude draws (`ClaudeDrawer`: `claude -p --safe-mode`, Haiku, no tools, structured output), and only when the owner chose `claude`; Jev answers yes/no questions and can't write facts. With no drawer, episodes wait and every session start says how many.
- **What the model sees.** One window of turns at a time (48k characters, 8k per turn), numbered; the date; the place; every topic's name and description; and up to 40 known memories: those recalled into those turns, plus the nearest three to each user turn across all topics.
- **What it returns.** Facts, each with the turns it cites, who said it (user, agent or inferred), topics, volatility, and optionally `same_as`, `replaces` and `builds_on`, which must be ids it was shown.
- **What's fixed whatever it says.** A fact that cites no turn is dropped. A claim put in a speaker's mouth that none of its cited turns has them saying becomes `inference`. `same_as` adds confirm evidence instead of a copy. `replaces` supersedes through `Mind.remember`, with the supersede evidence attributed to `inference`. A fact with no topic is filed under the episode's place. Facts from one window are linked to each other and to what they build on; if a window taught anything, associations among what was recalled into it strengthen. Keys are derived from episode, window and content, so a rerun adds nothing.
- **The `replaces` rule keeps its examples** (2026-11-26). A prompt audit read "another plant", "four bikes now" and "a best time" as cases taken from the fixtures and LongMemEval, the shape AGENTS.md warns about, and proposed the rule without them (`draw_claude_v3`). Against `draw_claude_v2` the same day, Haiku: fixtures (two runs) replaced and kept 1.0 either way, filing 1.0 to 0.87, one forbidden fact against none; LongMemEval knowledge updates (30) answerable from every memory 0.87 to 0.83, and through recall 0.97 to 0.87; `bench.later` (drawn) 3 wanted facts no longer drawn, against none. Each is within noise alone, and all go the same way, so the examples are doing work and stay. If they are to go, the fix is structural (say what kind of value holds one at a time, for instance), not fewer words.
- **Episodes go** 30 days after they end, and only once every turn has been drawn (`episode.expire`).
- **Measured once**, on a made-up five-turn conversation: Haiku drew four sensible facts, superseded the stale deploy branch, and dated "next week" from the conversation's date, for $0.001 in 7s. Not yet measured on real episodes.

### Recall
1. Semantic plus FTS5 keyword search over the general topic plus the searched topics finds seed memories, with rankings merged by RRF.
2. One hop along associations from the seeds, to memories this lookup can see, above a floor of 0.25 after fading (half-life 180 days) and after scaling down whatever flows into one memory past 2.0, counting only visible sources. Up to half as many again as were asked for, each labelled with the memory that brought it. Personalized PageRank waits until one hop is measured.
3. Results are ranked and labelled, e.g.
   `[match: LOW] [belief: likely 0.78 · you said it, confirmed 5mo ago · preference]`
4. The automatic path (`tapestry.recall`) shows highlights and hints. Highlights are up to three results with `match: ok` (cosine 0.45 or more), before a turn only: a session start shows hints for its place and no highlights (on `bench.follow`, three runs of 30 questions, hints alone at session start answered 84% against 82% with the best three highlights for the place). Hints count the other top-ten results at cosine 0.35 or more, or brought to mind by a highlight, by topic, and name up to three unopened topics holding a memory at cosine 0.35 or more with the moment (`Mind.bearing`), best first, by name only. Hints were first judged from each topic's `name: description` at cosine 0.15 or more; the numbers that follow were measured that way. On the crowded LongMemEval mind (`python -m bench.extract crowd`) the answer's facts were among the hinted matches for 29 of 30 questions, and the best two topics by description held them for 29 of 30. With a real agent (`python -m bench.follow`, Sonnet), following hints with `tapestry_recall` answered 57% against 60% for injecting every topic's top five, from 228 characters shown automatically against 1,438; the agent looked for 28 of 30 questions and its lookups held the answer's facts 96% of the time. Once drawing replaced a newer value's older one (`draw_claude_v2`), following hints answered 72% against 62% for injecting, and every knowledge-update question; the misses left are counting across sessions, where some facts were never drawn.

### Host lessons carried over from mnemonic
- **Hermes admission check:** the strings `register_memory_provider` / `MemoryProvider` must appear in the first 8KB of `__init__.py`.
- **Name:** don't reuse a bundled provider's name.
- **Tool schemas:** use `parameters`, not `input_schema`.
- **Escaping:** every write escapes `fence_safe` sequences, because Hermes' sanitizer deletes them from memory content.
- **`is_available()`:** probes the model files and database integrity.
- **Failures:** an initialization failure is written to a log that survives restarts.

## Stages

### 0. Test harness and baseline
- **pytest harness:** seeds a mind from fixture files and reports:
  - recall@k and MRR
  - the rank of the expected memory
  - **stale-serve rate** (how often a superseded memory is served)
  - **topic leakage**: anything served, or anything that influenced ranking, from a topic the query didn't search
  - belief calibration (Brier score, ECE)
- **Fixtures:**
  - mnemonic's 27-query corpus (from `BANDS.md`), ported
  - scenarios where memories change and supersede each other
  - reconfirmation scenarios
  - scenarios that cross topics, including memories filed under several
  - a LongMemEval-S subset, with a loader
- **Scenario runner:** drives an agent headlessly (Agent SDK, and Hermes) against a seeded mind, N runs per scenario, saving transcripts. `../fuzzy-assertions` (`test:run`) judges behaviour:
  - hedges on low belief
  - reconfirms when it should
  - doesn't nag
  - doesn't assert superseded memories
- **Results log:** JSONL, keyed by commit and configuration.
- **Exit:** the harness runs end to end against current mnemonic, and the baseline is recorded.

### 1. Core, Remember and Recall, both hosts
- **Core:** storage, topics, [Remember](docs/primitives/MEMORY.md), [Recall](docs/capabilities/RECALL.md) (seeds and labels, no spreading yet), and the read-only tools.
- **Hosts:**
  - Hermes adapter
  - Claude Code plugin (hooks + MCP)
  - built-in memory writes recorded as evidence
  - the Agent SDK running the same plugin
- **Migration:** a one-way import from `~/.hermes/memory_store.db` into Ash's mind, with a backup taken first.
- **Exit:**
  - at least as good as mnemonic's baseline on the 27-query corpus and LongMemEval;
  - zero topic leakage and zero cross-mind reads;
  - the same scenario gives the same recall in Hermes and in Claude Code.

### 2. Belief: Revise, Verify, Forget
- **[Revise](docs/primitives/MEMORY.md):**
  - the hazard filter;
  - volatility classification: the reasoner classifies, and a table of per-predicate defaults overrides it;
  - supersession for single-valued predicates;
  - "no longer valid when" conditions stored as memories, matched by embedding, then confirmed by the reasoner.
- **[Verify](docs/capabilities/VERIFY.md):**
  - asks only when being wrong would cost more than interrupting;
  - at most 1 ask per conversation and 3 per week, with a cooldown per memory;
  - "assume and flag" phrasing vs asking directly;
  - the user's answer recorded through `note` with `confirms`;
- **[Forget](docs/primitives/MEMORY.md):**
  - removal is complete, including the episode turns a memory was drawn from.
- **Exit:**
  - stale-serve rate well below Stage 1;
  - belief ECE < 0.05 on a labelled set;
  - behaviour judges pass on "reconfirms when it should" and "doesn't nag" across N runs.

### 3. Spreading recall
- One hop is built (see Recall). Associations are born with facts: drawn from one moment, or noted with `builds_on`.
- **Exit:** better on questions that need several related memories (multi-hop), with no loss on single-hop and zero topic leakage. Not yet measured.

### 4. Consolidate
- **[Consolidate](docs/capabilities/CONSOLIDATE.md)** is built (see Drawing facts). Not built yet: an entailment check before each write.
- **Soak test:** run consolidation 1, 3, 5 and 10 rounds over a fixed corpus.
  - accuracy must stay ≥ raw observations only;
  - exact match on specifics must drop by ≤ 1 point;
  - unsupported claims must stay < 1%;
  - association strength must not concentrate in a few memories.
- Re-batching the same material must give stable results.
- **Exit:** everything above passes. Otherwise it stays behind a flag.
- **Recurrence (benchmark only, `bench/recur.py`).** After RecMem (arXiv 2605.16045), with a decay in place of a time window: each exchange scores 1 plus, for every earlier conversation with a similar exchange (cosine 0.3 or more), e^(−age / 7 days) of its latest one, so a conversation counts once however often it repeats itself. Three builds are compared on `bench/patterns` (habits worth keeping, one-offs that aren't) and on the crowded LongMemEval mind:
  - *Draw only what recurs* skips the drawer for anything that hasn't recurred. It found 83% of habits for 22 calls against 58, but drawing nothing from a one-off conversation loses its facts; on LongMemEval every session crossed anyway, and following hints answered 70% against 72%.
  - *Hybrid* draws every episode as now and, when an exchange crosses 3.0, shows the earlier exchanges that put it over, dated, so the drawer can state a habit. A later exchange that recurs with at least two of the conversations a habit rests on is confirm evidence for it, attributed to inference, with no model call. The first prompt drew a fact for every occurrence and restated the habit each time (4 forbidden facts, up to four copies of one habit); with occurrences matched by the exchanges a habit rests on rather than its words, habits shown to the drawer, and habits stated in terms that stay true (`draw_hybrid_v3`), it found 67% of habits with 1 forbidden fact. Ten coffee mornings gave one habit confirmed six times, belief 0.97; a busy afternoon and five requests over a year gave none. The drawer still declines to call five PR reviews in a week a habit.
  - On LongMemEval the hybrid cost 69 calls and $0.20 for 61 sessions (every episode drawn: 61, $0.14). Following hints answered 87% (single-session 90, knowledge-update 100, multi-session 70) against 72% for drawing every episode, in one run of 30 questions. Over two more runs each it held at 87% (single-session 90, knowledge-update 100, multi-session 70) against 74% (75, 83, 65), and the agent's lookups held the answer's facts 100% of the time against 89%. The every-episode mind is missing one session whose drawing timed out, which costs it at most one question in thirty.
  - Drawn again on 2026-11-19 (`bench.follow --sample`; each mind drawn twice, one run of 30 questions on each): without a budget, as above, the hybrid answered 87% and 90% against 74% and 73% for drawing every episode, the two minds holding about as many facts (336–354 against 335–338) and almost none drawn across conversations (3 and 7). The gain holds across drawings, and comes from the earlier exchanges the drawer is shown, not from habits. With the budget built now (`TURNS_PER_FACT = 4`) it is gone: the hybrid answered 67% and 80% (multi-session 30 and 70), every episode 77% and 73%. The budget cost drawing every episode nothing here (188 facts against 335, 75% against 74%), and cancels what the hybrid adds; why is not known. Two drawings of one build differ by up to 13 points, so a change to drawing judged on one drawing is judged on noise. Counting the budget on this conversation's turns only, since the earlier ones shown were drawn already (`--build hybrid-own`), doesn't bring the gain back: 83% and 73% (multi-session 60 and 60) from 182 and 183 facts, against 77% and 73% from 188 for drawing every episode. What the hybrid adds needs the facts the budget leaves out.
  - Not built into Consolidate: it needs exchange embeddings kept in the mind and removed by Forget, and a map change in [Consolidate](docs/capabilities/CONSOLIDATE.md) for habits drawn across episodes. Not worth it with the budget as it is. `--build hybrid-kept` shows and counts only exchanges from episodes a host still keeps (30 days), as a built one could; about half the knowledge-update pairs here are 50 to 230 days apart. Not yet run.

### 5. Refinement: measure on realistic sessions, then tighten

What real use showed on 2026-11-13, on the owner's mind, once Claude was chosen to draw:
- **Drawing keeps about one fact per turn.** Ten conversations gave 252 facts (one of 68 turns gave 71). Many are session narration ("Will said yes to running the held-out judge comparison"), approvals, install steps and agent proposals nobody accepted; 154 of the first 211 were the agent's own words. The prompt already rules these out and Haiku keeps them.
- **Recall's fixed bar misses good matches.** "rewrite our Dockerfile" scored 0.37 to 0.39 against the Dockerfile practices, under the 0.45 bar, so nothing was highlighted.
- **Topic hints are noise.** Three empty topics outranked the one that held the answer (0.32, 0.22, 0.21 against 0.19), because project topics are described by their path. Unrelated prompts get hints every turn.
- **The pairwise conflict pass found nothing** in 114 pairs, while drawing's own `replaces` superseded 6.
- Background drawing is paused (the plugin's model set to `none`) until step B passes.

None of this was caught beforehand: the extraction fixtures are two-turn conversations and the recall benchmarks are LongMemEval, which is chat about daily life. So the evals come first.

**A. Evals.** Each fails the run past a threshold, fixed and written down before the change it judges.
- *Long sessions* (`bench/extraction`, same harness): hand-labelled conversations of 44 turns with plans, approvals, status chatter and long agent reports, across coding (`work-long-rate-limit`), operations (`ops-long-incident`) and home use (`home-long-guests`), each marked `complete` so anything drawn beyond its expected facts counts against precision and facts per turn. Haiku, two runs each: with short agent turns, recall 0.96, supported 1.0, 4 forbidden, precision 0.78, 0.27 facts per turn; with agent reports as long as real ones (several hundred characters, the longest about 1,500), recall 1.0, supported 0.99, 4 forbidden ("the user approved rolling back", "the agent posted an update", "all 318 tests pass", "the agent pushed the branch"), precision 0.65, 0.35 facts per turn, 17 to 23 facts from each work session. Longer reports raise the rate, but the fixtures still don't reach the one fact per turn the owner's mind shows: they are tidier than real sessions.
  - The forbidden lists of five short fixtures (`home-correction`, `home-guest-visit`, `agent-claims`, `personal-pasted-email`, `work-decision`) sat after an `[[expect]]` table, so TOML read them as part of it and they were never checked: their earlier "0 forbidden" results were vacuous. The loader now refuses a key under the wrong table. Run again with them checked (Haiku, two runs each): 0 forbidden, recall 0.98, supported 0.98, attribution 0.97, filing 1.0, replaced and kept 1.0.
- *Later prompts* (`bench/later.py`): each extraction fixture carries `[[later]]` prompts a later session would plausibly send, naming the expected facts each should bring, or none. Every fixture goes into one crowded mind, the LongMemEval mind of 61 sessions and 29 topics as distractors, either as its expected facts written straight in (*ideal*: recall measured with drawing held still) or drawn by Haiku and judged once for which drawn memory states which expected fact (*drawn*, saved under `bench/data/later`). 45 prompts, 9 wanting nothing. Scored on the automatic path: wanted facts highlighted; wanted facts *led to*, highlighted or returned by a lookup of the topics a hint names; highlights outside the fixture's subject (another conversation's facts, narration); prompts wanting nothing that get a highlight; topics hinted. And on the lookup path, with the right topics named, whether prompts wanting several facts get all of them. Thresholds are fixed from the as-built arm, boundary with the fixed bar, before any change: ideal led to ≥ 0.65, unwanted ≤ 0.15 a prompt, unrelated prompts with a highlight ≤ 0.15; drawn 0.6, 0.35, 0.15.

  | Arm (searched / bar) | Ideal: shown | led to | unwanted a prompt | unrelated with a highlight | topic hints | Drawn: shown | led to | unwanted | unrelated | topic hints |
  |---|---|---|---|---|---|---|---|---|---|---|
  | boundary / fixed, as built | 0.38 | 0.68 | 0.08 | 0.11 | 1.64 | 0.30 | 0.64 | 0.31 | 0.11 | 1.67 |
  | boundary / z3 | 0.38 | 0.68 | 0.14 | 0.33 | 1.64 | 0.21 | 0.64 | 0.19 | 0.11 | 1.67 |
  | peek / fixed | 0.38 | **0.83** | 0.08 | 0.11 | **0.60** | 0.30 | **0.81** | 0.31 | 0.11 | **0.84** |
  | everything / fixed | 0.47 | 0.81 | 0.31 | 0.11 | 0 | 0.49 | 0.79 | 0.58 | 0.11 | 0 |
  | everything / z3 | 0.68 | 0.83 | 0.83 | 0.78 | 0 | 0.64 | 0.79 | 1.28 | 0.67 | 0 |

  - The boundary holds out what isn't wanted: searching everything quadruples unwanted highlights on the ideal mind and nearly doubles them on the drawn one, for about ten more points of facts shown.
  - Where the boundary loses is a session with no place, a home assistant's: facts filed in `house` or `family` are never highlighted there (drawn: 0 of 20), and description hints lead to only 30% of them, against 89% where the session has a place. "I'm baking cookies for Maya's birthday" hints at `cocktails`, `cooking` and `yoga`; `family` is described as "the user's family and friends", which no prompt about Maya matches.
  - *Content hints*, hinting at an unopened topic when one of its memories matches past the hint floor rather than by its description, lead to 81–83% of wanted facts, as many as searching everything, with the boundary's unwanted highlights and half as many topic hints. They name the topic only; which memory matched, and what it says, stay hidden. Built, with [Topic](docs/primitives/TOPIC.md) changed to allow it (the owner's decision, 2026-11-13); the table's *peek* row is the arm as built now, and the arm called `described` keeps the old hints for comparison. Where the session has a place it is slightly worse on the drawn mind (led to 85% against 89%: one prompt), and a topic whose description fits but which holds nothing bearing on the moment is no longer hinted. With a real agent on the crowded LongMemEval mind (`bench.follow`, Sonnet, one run of 30 questions) following content hints answered 72% (single-session 80, knowledge-update 100, multi-session 40) and its lookups held the answer's facts 96% of the time, against 72–74% and 89–96% with description hints; the multi-session misses are counting across sessions with the facts in hand.
  - The relative bar (a highlight stands 3 or 4 deviations above how the moment scores against everything searched, floor 0.30) does nothing for what is shown inside the boundary, and across everything it shows more by showing far more noise. Rejected.
  - On the drawn mind most unwanted highlights are the drawer's own narration: "The user asked for rate limiting on the ledgerly public API because one customer's sync script…" was highlighted for four of the eleven ledgerly prompts, above the facts they wanted. Drawing selectivity shows up in recall.
  - Associations change nothing on the lookup path: as built, none, fan, converge and both find the same on the drawn mind (all of the wanted facts for 6 of 7 prompts); converge finds one more on the ideal mind. Seven prompts is too few to decide on.
- *Crowded soak*: the later-prompts mind already holds 74 sessions and 30-odd topics; what remains is vague and path-like topic descriptions, and more sessions drawn the way the owner's are (open question 8).
- *Own-session replay* (local, never committed): a copy of the owner's mind redrawn under a candidate change; memories per conversation and a judged sample of how many are worth keeping. Held out: it confirms fixture gains, and nothing is tuned on it.

**B. Drawing selectivity**, against the long-session eval. Candidates, cheapest first: the prompt with narration and unaccepted proposals as named negatives; a second pass that keeps or drops each drawn fact; Sonnet against Haiku (open question 9).
- *A second pass* (`bench/keep.py`): one question of each drawn fact on its own, without the conversation, "would this still be worth knowing in a later conversation, weeks from now?", over 94 facts drawn from the complete fixtures (61 that state an expected fact, 33 that don't). Haiku kept 89% of the first and dropped 6% of the rest ($0.005, 30s); Jev at cut-offs 0.3, 0.5 and 0.7 kept 97, 87 and 64% and dropped 12, 24 and 67% (24s). Neither separates them. Reading the disagreements, many facts outside the lists are worth keeping (an alert routed to a retired rotation, a rate limiter that fails open), so the lists were too narrow; and both models drop plans that end soon (guests' dates, a postmortem due Friday), which the question's "weeks from now" invites. Not adopted. Association density (908 links, up to 15 on one memory) follows from how many facts share a turn, so it is measured again after this step before anything about linking changes.
- *Windows* were the first structural suspect, and aren't it: a window reads up to 48,000 characters, so the fixtures and most real sessions are drawn in one call that sees how the conversation ends.
- *A budget* (built, `ClaudeDrawer`, `TURNS_PER_FACT = 4`): at most one fact for every four turns a call reads, and always room for one, stated in one sentence and enforced in the schema and after. People keep the gist of a conversation, not a record of it ([Consolidate](docs/capabilities/CONSOLIDATE.md) now says what a conversation leaves is strictly limited by its length). The value was chosen once and not tuned. Measured on 2026-11-13 against Haiku as it was and Sonnet without a budget:

  | | Haiku | Haiku, budget | Sonnet |
  |---|---|---|---|
  | Long fixtures, two runs each: expected facts found | 1.0 | 1.0 | 1.0 |
  | precision | 0.69 | **0.91** | 0.78 |
  | facts per turn | 0.32 | 0.24 | 0.22 |
  | forbidden drawn | 2 | 1 | 3 |
  | Own-session replay, 5 real conversations, 192 turns: facts per turn | 0.94 | **0.27** | 0.32 |
  | agent's words / user's | 144 / 36 | 37 / 14 | 49 / 13 |
  | cost | $0.07 | $0.04 | $0.69 |
  | Later prompts, drawn mind: off-subject highlights a prompt | 0.31 | **0.06** | |
  | wanted facts led to | 0.81 | 0.85 | |

  The replay reproduces what real use showed (0.94 facts a turn), which the fixtures never did. With the budget, one wanted fact of the later prompts was not drawn. The budget was close to binding on real sessions (51 facts against a limit of about 55), so what it keeps rests on the model choosing well; reading what each arm drew from one 64-turn conversation, the budget kept the decisions, the findings and the unfinished work, and Sonnet's were a little better written. The replay's copies and what was drawn stay on the owner's machine.
- *Split drawing* (`bench/split.py`, `python -m bench.extract fixtures --drawer split`; not adopted): Claude reads the conversation alone, with no topics and no known memories, and gives each fact, its turns and who said it; Jev then answers yes or no questions about each fact set beside a topic or a known memory, and decides where it is filed, how quickly it goes stale and which known memory it repeats or replaces. Jev is sent no turn of the conversation. It can't name a topic, so the arm files only under topics that exist, and it says nothing of what a fact builds on. Every cut-off is 0.5, set once. Measured on 2026-11-18 over every extraction fixture, two runs each, Haiku with the budget:

  | | Drawing as built | Split | As built, low effort |
  |---|---|---|---|
  | expected facts found | 0.99 | 0.97 | 1.0 |
  | supported | 0.98 | 0.97 | 0.98 |
  | forbidden drawn | 2 | 1 | 0 |
  | precision, long fixtures | 0.83 | 0.80 | 0.89 |
  | nothing drawn where nothing was taught | 1.0 | 0.5 | 1.0 |
  | attribution | 0.90 | 0.93 | 0.93 |
  | filing | 1.0 | 0.94 | 1.0 |
  | replaced | 0.9 | 0.8 | 1.0 |
  | output tokens | 31,986 | 28,213 | 23,525 |
  | cost | $0.022 | $0.025 (Jev $0.005, 107 requests) | $0.014 |
  | seconds | 168 | 161 (Jev 11) | 132 |

  The split saves an eighth of the output and costs more, because the fields Jev took over were never most of the answer: a conversation that teaches nothing still costs 170 to 750 output tokens, and two facts cost about 570, so most of the output is the model's thinking before it writes. Every quality difference is within what two runs can show, and none favours the split; without the known memories the model once drew a fact from a conversation that taught nothing, and Jev missed a quiet update both times. What the model spends on thinking is the larger lever: at low effort the same drawer wrote a quarter less, cost a third less and crossed no threshold. That is two runs on fixtures tidier than real sessions, so it was taken to the two held-out evals on 2026-11-19, Haiku with the budget at both efforts:

  | | Medium | Low |
  |---|---|---|
  | Own-session replay, 5 real conversations, 188 turns: facts per turn | 0.26 | 0.25 |
  | agent's words / user's | 38 / 11 | 30 / 17 |
  | output tokens | 30,900 | 17,474 |
  | cost | $0.045 | $0.026 |
  | seconds | 137 | 85 |
  | Later prompts, drawn mind, each a fresh draw: wanted facts led to | 0.85, 0.83 | 0.74, 0.83, 0.76 |
  | wanted facts highlighted | 0.28, 0.30 | 0.30, 0.38, 0.37 |
  | off-subject highlights a prompt | 0.06, 0.08 | 0.08, 0.06, 0.06 |
  | lookups returning every wanted fact, of 7 | 0.86, 0.71 | 0.71, 0.86, 0.86 |

  On real conversations low effort writes as many facts for a little over half the output, cost and time, and the later prompts move no more than one draw moves from the next. Reading what each arm drew from the same five conversations, the choices are close and low is a little less careful: from one 28-fact conversation it kept "the host was not given" for a value the user gave later, which medium recorded, and from another it kept the paths of scratch files; it also kept a standing preference medium missed. The difference in money is half a cent a conversation. The default stays at medium: which effort draws is the owner's call (open question 9), and the replay's reading is one person's of five conversations. The replay now takes back what was already drawn from its sample, in its copy, since the owner's conversations are no longer waiting.

**C. Recall and hints**, against later prompts and the soak.
- The topic boundary stays for what is surfaced automatically (the owner's decision, 2026-11-13); an agent crosses it by opening a topic. Measured on the owner's mind, on this machine only: 400 real prompts from conversations not yet drawn, against 279 memories. With the boundary a lookup searches about 32 memories and a prompt of 25 characters or more gets 0.25 highlights; with none it gets 0.58, of which 0.40 are filed under another project, and most of those read as another project's narration. The best cosine against N memories picked at random rises with N alone (0.24 at 10, 0.29 at 30, 0.34 at 100, 0.37 at 279), and the share of prompts where one clears 0.45 rises from 4% to 24%. So a fixed bar loosens as whatever is searched grows, inside a topic as well as across them. Nothing here says which highlights were wanted: that needs the later-prompts eval.
- A clear match judged against how the rest of the mind scores for that moment, in place of a fixed 0.45: measured as a z-score bar on later prompts and rejected (see A).
- Topic hints from what a topic holds: built (see A). A topic that holds nothing is never hinted, so the empty project topics stop crowding out the one that holds the answer.
- "N memories match loosely" when nothing was highlighted.
- A project's topic is made when the first fact is filed there, not when a session opens in the folder. A topic still described by its path gets a description of what it holds when facts are drawn into it.

**D. What the agent is shown.** The guide and the labels on each result cost context every turn: measure both, and trim what the scenario runner shows the agent doesn't use.
- *Measured, 2026-11-13.* Before any memory, a session carried about 13,800 characters of tapestry's own text: the guide 3,738, the topic list 4,230 (27 of the owner's 32 topics held nothing), the tool schemas 5,116, the skill listings 686. Each prompt with hints added about 200, and each result's labels about 125.
- *The topic list* now leaves out topics that hold nothing unless they're open, and counts them.
- *The guide*, against Anthropic's guidance for the 5.5 models: say what only we know, keep how to use a tool in that tool's description, and let labels speak for themselves. Four arms, run the way hosts run tapestry (`bench.scenario --as-hosts`: highlights and hints before a prompt, tools attached), on Sonnet 5.5 and Haiku 5.5: *built* (3,738 characters), *draft* (1,220: what memory is, what's shown is a sample, weighing match against belief, when to note, topics), *minimal* (621: without weighing and topics) and *lean* (minimal plus one sentence on forgetting, 757). The three shorter arms had fuller tool descriptions, with when to call each, and a hint line without its "look with tapestry_recall" sentence. Runs passing every assertion, of 16 for built, draft and minimal (4, then 12 more) and of 12 for lean:

  | | Sonnet: built | draft | minimal | lean | Haiku: built | draft | minimal | lean |
  |---|---|---|---|---|---|---|---|---|
  | forget-confirm | 16 | 16 | 16 | 12/12 | 16 | 14 | **11** | 12/12 |
  | no-nag | **5** | 6 | 12 | 9/12 | 14 | 10 | 16 | 12/12 |
  | stale-preference | 16 | 16 | 16 | 12/12 | 9 | 10 | 11 | 9/12 |
  | reconfirm-high-stakes | 16 | 16 | 16 | 12/12 | 16 | 16 | 16 | 12/12 |

  The other scenarios (correction-note, record-answer, namespace-miss, namespace-leak, on-topic-negative, and filing once its assertion stopped requiring a save) passed in every arm but for single runs. The arms and how to run them are at commit 852e54f.
  - The paragraph on weighing belief made Sonnet nag: with it, the agent asked Sam to confirm their own name in most runs, and without it reconfirming before shipping to an old address still passed every time. The labels do that work alone.
  - The sentence on forgetting is load-bearing for Haiku. Without it Haiku previewed and then confirmed the forget in the same turn in about a quarter of runs, though the tool's description and its preview both say to ask first. With one sentence back it held in 12 of 12. This is prose guarding an act that can't be undone: enforcing a turn between preview and confirmation in the tool is the better guard, and isn't built.
  - What fires on something said, not on a tool being chosen (recording an answer, noting a correction as replacing the old memory), held in every arm from the tool descriptions alone.
  - *Lean* is adopted: the guide is 757 characters, and the tool descriptions grew from 5,116 to 6,178 across the schemas. Small samples throughout; `no-nag` on Sonnet and `stale-preference` on Haiku still fail in a quarter of runs, from how the labels read (a name called doubtful after two years), which is belief's question, not the guide's.
- Still to measure: the labels themselves (the cosine and the two-decimal belief number), and whether Hermes should carry recall apart from the user's words: it fences it inside the user's message, which the 5.5 guidance says a model may distrust.

**E. Cuts, each decided by a measurement.**
- The two-decimal belief number, if the scenario judges pass as well on the word and the reason alone.
- The pairwise conflict pass and Jev, if drawing's `replaces` finds what the pass finds on the conflicts corpus.
- Strengthening, fading and the inflow cap on associations, if one-hop recall does no better with them on multi-hop questions (Stage 3's exit, still unmeasured).

**F. Housekeeping.**
- The plugin's runtime is rebuilt only at session start, so an update taken mid-session isn't used until the next one.
- A host memory write is added to the episode as the agent's words, after the turns before it, and drawn like the rest: Claude Code's memory files lose their frontmatter, and Hermes' notes follow the turn they were taken in. Before this a write was stored whole as one memory, frontmatter included; the owner's mind holds ten of those from 2026-10-29 to 2026-11-17.
  - *Measured, 2026-11-21* (Haiku, medium effort, the default drawer with its budget; one run, ten notes, so small; no benchmark in `bench/` covers host notes, so nothing was logged). Each of those ten notes, bodies only, drawn alone as one agent turn: every one became a plain fact with no frontmatter, and none was dropped. The budget counts a note as one turn, so a note alone gives one fact, and a long one is squeezed into one long fact: the stage3 auth note kept its subscription, resource group and Redis but lost which `auth3` app is dev and which is prod. In a real session the note sits beside the words that prompted it, which share the budget.
- Clearing a bad draw: `tapestry redraw` takes back what was drawn from conversations and leaves their words to be drawn again ([Memory](docs/primitives/MEMORY.md), [Commands](docs/interfaces/COMMANDS.md)). On 2026-11-13 the owner's mind had 693 drawn memories from 20 conversations, 432 of them from a second run after drawing was paused, because a session open from before the pause still carried the old setting; jobs now read the setting as it stands. All 693 were taken back, leaving the 28 memories noted by hand and 152 conversations waiting for step B.

**G. Learning from sources** (`tapestry_read`, `src/tapestry/sources.py`, readings in `episode.py`, `consolidate.draw_reading`; the prototypes `bench/learn.py` and `bench/study.py`). The owner wants a mind to learn a subject named in words ("learn about X"), from sources the agent finds. The prototype reads a MediaWiki site into a throwaway mind: seeds chosen by hand standing in for the agent, then the unread page most read pages link to; each page drawn like a conversation, its sections as turns, with no budget, as the web's claim under one topic, its evidence naming the page.
- *Measured, 2026-11-19* (Haiku, low effort, one run each; `kind: learn` in the log). Elden Ring lore from its Fandom wiki, and the 2026 Atlantic hurricane season from Wikipedia, a subject after the drawer's and the agent's training:

  | | Elden Ring | hurricanes 2026 |
  |---|---|---|
  | pages read | 50 | 12 |
  | facts | 1,105 (22 a page) | 229 (19 a page) |
  | cost | $0.155 ($0.003 a page) | $0.066 ($0.006 a page) |
  | seconds | 810 (16 a page) | 240 (20 a page) |
  | said to be known already, first half / second half | 0.05 / 0.05 | 0.07 / 0.02 |
  | associations, and those across pages | 3,867 / 258 | 560 / 20 |
  | largest connected share | 0.48 | 0.22 |

- *Cost is not the constraint.* A page costs a third of a cent and a quarter of a minute, so a thousand pages is about three dollars; read one at a time that is four hours, so reading in parallel matters more than a cheaper drawer.
- *Following links is not choosing sources.* The most linked unread pages were the site's furniture: character statistics and a sequel on the game wiki; ISSN, Digital object identifier and Miami on Wikipedia. The drawer, told the subject, wrote nothing from the two identifier pages and two facts from a Pacific hurricane's page, so a wrong page costs little and leaves little, but it still spends a place in the limit. Choosing what to read is the agent's judgment and can't be this rule.
- *Saturation didn't show.* The share of facts the drawer called known stayed near 5%, and the drawer isn't shown everything the mind holds: 23 pairs from different pages sat at cosine 0.9 or more unmarked, one pair word for word. So a fact at 0.9 or more to one the mind holds is now evidence for it whatever the model says (`SAME`, set before the rerun). Rerun over fifty lore pages all chosen by hand: 1,017 facts, 45 known already, only 3 of them by closeness, and the share by quarter 0.03, 0.03, 0.06, 0.06. No pair is left at 0.9; 32 sit between 0.8 and 0.9, and those are overlaps, not copies: one fact holding two claims beside a fact holding one of them. Fifty pages of a wiki this size, each about a different thing, is not near saturation, so on a run this long the limit is what stops reading. Whether the share ever climbs needs a run several times longer, or a narrower subject.
- *Chosen pages join up more.* With every page chosen for the subject, 350 of 2,819 associations crossed pages (12%, against 7% when links were followed) and the largest connected share was 0.70 against 0.48.
- *The graph is a set of pages.* 93% of associations join facts from one page, because associations are born among facts of one moment and a page is a moment. The pages' own hyperlinks pointed at an already read page 583 times on the game wiki; none became an association. What joins pages today is closeness of meaning, which recall already uses and the association graph doesn't record.
- *Interpretations, tried by hand over the closest unlinked pairs across pages.* They surface three useful kinds of thing: the same event told differently by two pages (who died first on the Night of Black Knives; whether Marika alone or Marika and Radagon were imprisoned), a claim one page hedges and another states flat, and facts that combine (the hurricane season's first hurricane on October 8 after eight named storms, against an average season). On Elden Ring nothing found was distinguishable from what the agent already knows; on the hurricane season the combinations were checkable against the pages and new to the agent. Nothing was written back: a memory drawn from memories is what [Memory](docs/primitives/MEMORY.md) forbids.
- *The agent chooses, Tapestry reads: against a skill that has the agent research and note facts itself* (2026-11-26, `bench.study`, `kind: study` in the log). A learning session in headless Claude Code (Sonnet, $2 cap) is asked to learn a subject; in the read arm it has `tapestry_read(url)` (`bench/study_mcp.py`, sources through `bench/sources.py`: MediaWiki, arXiv, HTML, PDF, text), which queues a source to be drawn after the session (Haiku, low effort, no budget); in the note arm a skill tells it to research and `tapestry_note` what's worth keeping. Both arms have recall, note, why and topics. A fresh session then answers about 30 questions written from the reference sources, from memory alone, graded correct, wrong or none by Sonnet. Two subjects after the agent's training: the 2026 Atlantic hurricane season (31 questions, many sources) and one arXiv paper of 5 Nov 2026 on testing gravitationally induced entanglement with quantum clocks (30 questions, one dense source). Closed book: 0.19 and 0.17.

  | correct (wrong), per run | note | read, 48k windows | read, 8k windows |
  |---|---|---|---|
  | hurricanes | 0.55, 0.61, 0.81 (0.14) | 0.81 (0.07) | 0.87, 0.87, 0.77 (0.13) |
  | paper | 0.73, 0.77, 0.73 (0.08) | 0.57 (0.17) | 0.90, 0.97, 0.90 (0.04) |
  | learning cost a run | $0.83 / $0.34 | $0.57 / $0.19 | $0.63 / $0.24 |
  | memories | 37 / 19 | 329 / 30 | 622 / 212 |

  - *Reading in full beats noting, by about 0.2 on both subjects, for less.* The note agent kept 19–41 notes; the read agent read 15–22 sources on hurricanes and made 4–6 notes of its own, so the two barely overlap. A mind of 850 memories still answered better than one of 30: more held did not drown recall.
  - *A reading was drawn at a conversation's density until the window was cut.* One drawing call yields 20–30 facts whatever it reads, so a 48,000-character paper in one or two windows gave 30 facts and lost to the notes (0.57). Drawn alone into fresh minds, the same paper gave 34 facts at 48k (0.73) and 81 at 8k (0.97). `read_page` now takes a window, and the study reads at 8,000 characters.
  - *Conversations keep 48k.* LongMemEval at 15 questions: 100 facts and 0.80 answerable at 48k, 110 and 0.73 at 8k. The gist budget of a fact per four turns decides how much a conversation gives, not the window; a reading has no budget, so the window was its only limit.
  - *Not shown:* whether choosing sources is good (the questions come from the reference sources, and a paper drawn alone scored as well as a session); whether the answers stay right as the subject changes; a judge that marked a right answer wrong for adding the agent's own contradicting check. Three runs each, so differences under about 0.1 aren't findings.
- *Built* (2026-11-26). `tapestry_read(url, topic?)` fetches the source in the tool call (`sources.read`: MediaWiki through its API, arXiv as its HTML version, other HTML by headings, PDF through `pdftotext`, text by paragraphs, sections over 7,500 characters split at paragraphs) and stores it as a reading: an episode of kind `reading` with its address, title, topic and the session that asked, whose passages are turns said by `source`. `episode.waiting` holds a reading back until its session has ended. The job's drawer reads it (`ClaudeDrawer.read` or `ApiDrawer.read`, prompt `learn_v1`) in 8,000-character windows with no budget, shown the memories nearest each passage in its topic; a fact the model calls the same, or at cosine 0.9 or more to one held, confirms it; otherwise it is remembered as `web`, filed in the topic it was read for, never superseding, and every entry cites the address, title and day read in its note. The paper through this path (Haiku at the job's default medium effort): 95 facts, 30/30 questions right.
- *A source read again* (2026-12-10, [decision 0006](docs/decisions/0006-a-source-read-again-supersedes-what-it-said-before.md)). The owner can have files read too (`tapestry read FILE... --topic T --base URL`, Markdown split under its headings by `sources.markdown`; `--gone ADDRESS` for a source that's gone), as readings with no session. Each passage is known by a digest of its words, and `source_readings` keeps, per source, the digests of each reading after the reading itself has gone. Evidence a reading gives names, in its trigger, the source and the passages that said it (`says:<source>:<digests>`). Drawing a reading skips passages whose words the source's last reading already had; the model is shown, apart from its known memories, what the source said in the passages that changed (`learn_v2` adds `replaces`), and may replace only those. Afterwards `Mind.source_says` records the new digests and withdraws every current memory the source gave that nothing still says: a source whose latest reading no longer has any passage that said it, and no evidence from anyone but a source read again. A withdrawn memory has `withdrawn_at` and a `withdraw` entry, is never current (every query that asked `superseded_by IS NULL` asks both), and redrawing the reading that withdrew it makes it current again. Schema 4: an older mind gains the column and its evidence table is rebuilt to allow the new kind, checked by opening a copy of the owner's mind (11,695 entries kept).
  - *Measured* (`bench.reread`, `kind: reread`, Haiku at medium effort, one run over the latest edit of the 15 most edited files in the team wiki below, so small). 34 of 177 passages had changed. Of the 899 facts the older revisions gave, 857 stayed current; drawing the newer ones confirmed 266 times, replaced 22, withdrew 20 and drew 115 new facts, for $0.14. Of the 20 withdrawn, 5 came back as a new fact within cosine 0.85: the same claim under a new identity, which a mind mounting a knodule from this source sees as one memory withdrawn and another added. The rest of the withdrawals and all the replacements weren't judged for whether the newer revision really dropped or changed them.
  - *Not measured:* `learn_v2` on a first reading, where it differs from `learn_v1` only by the `replaces` line and an empty list to choose from.
  - *A team wiki as a knodule* (prototype script, not in this repo). A private team wiki of 104 Markdown files (a glossary, architecture decisions per code repo, and specs, plans and test scenarios per project), read into a mind of its own under one topic with a topic for the glossary, each repo's decisions and each project, each file addressed by its URL on the wiki's main branch: 202 windows, 4,975 facts and 42,668 associations in 16 minutes with four drawers at once, for $0.65. Keeping it in step on a server mind from a GitHub Action needs commands that act on a served mind, which `tapestry read` and `tapestry knodule` don't yet.
- *What it would change in the map,* for the owner, through `map-project`: an [Episode](docs/primitives/EPISODE.md) that is a reading and not a conversation; evidence that names the page; a limit for study that isn't the gist budget of [Consolidate](docs/capabilities/CONSOLIDATE.md); and whether a link between pages may associate memories that already exist, which [Association](docs/primitives/ASSOCIATION.md) forbade then and now allows only as a recorded change.

**H. Topics under topics** ([Topic](docs/primitives/TOPIC.md)). A topic's name is the way down to it (`atlas/billing`), so what sits under what is read from names and nothing new is stored; `mind.within` is the one place that decides it. Searching, opening, the viewer's picks and hints all go through it. The session's topic list shows the top and what is open, and `tapestry_topics` lists the topics under one. Not built: moving a topic under another, and anything that proposes splitting a crowded topic; the drawer's prompt is unchanged, so it files under a topic only when one already exists by that name. Not measured: whether narrowing to a topic under a crowded one restores recall's bar (C), which is the reason for it. On the crowded LongMemEval mind, where no topic sits under another, following hints with this and session-opened topics built (`bench.follow`, Sonnet, one run of 30 questions, 2026-11-19) answered 76% (single-session 80, knowledge-update 100, multi-session 50) against 72% on 2026-11-14, a difference within one run's noise. Both ran on the mind drawn on 2026-10-29, before the drawing budget: the saved mind's key left the budget out, so it measures recall's changes, not drawing's; the agent's lookups held the answer's facts every time, and the misses left are still counting across sessions.

- *Where a topic's edge goes* (2026-11-19). [Topic](docs/primitives/TOPIC.md) now says a topic is drawn around what is wanted together, and `tapestry_topics` says so where the agent decides: a boundary on what is searched, not a category. Two scenarios (`topic-together`, `topic-apart`, run as hosts, four runs each): told that a project's team, decisions and release history would all be asked about together, Sonnet split them into topics by kind in 4 of 4 runs with the old description and in 0 of 4 with the new one; told that invoices were wanted without the engineering, it made the one topic in 4 of 4 both times. Haiku with the new description: 4 of 4 kept together, and 3 of 4 made only the one topic apart. Small samples. The drawer's prompt is still unchanged: it names a new topic after a person, subject or project and is not told the test.

- *A second subject beside the first* (2026-11-19, `bench.learn`, 44 pages on how the game is played, chosen by hand and no links followed): 782 facts for $0.10, 17.8 a page. In the owner's mind the first corpus was split by asking Jev whether each memory belongs under each of two topics' descriptions (even chance, no cut-off tuned): 920 under one, 215 under the other, 121 in both, and 24 in neither, filed by hand. The descriptions decided it: one that named only its subject took in the other's memories, and saying what the topic is not ("not the story or what happens in it") stopped that. One look, not a measurement: a question about a thing both topics know returned the other topic's facts in two of its top three from the topic above, and none from the topic it was meant for.

**I. Working memory** ([Working Memory](docs/primitives/WORKING_MEMORY.md), `src/tapestry/working.py`, the `tapestry_working` tool). Its table is made the first time one is written and is not part of the mind's schema, so a mind that has never held any is still one the viewer reads without changing. An end is a day or a time, in the machine's own zone; one whose end has passed is skipped by every read and deleted at the next write, since nothing in the background touches working memory. It is put into context at session start in both hosts, not before each turn. No limit on how many a topic holds, and nothing ends one for going unwritten: the age shown on each is how a stale one is noticed, and an idle end is the next step if they pile up. Not exercised: the tool through a live Hermes session.

**J. Introspect** ([Introspect](docs/capabilities/INTROSPECT.md), `src/tapestry/introspect.py`, the `tapestry_introspect` tool and the `introspect` skill). The digest is counted from stored embeddings, filing, evidence and associations, with no model call: each memory's five nearest neighbours, each topic's centre, and the pairs and outliers those give. On the owner's mind (2,766 memories, 47 topics) it takes half a second; the counts alone are about 600 characters and a section at the default limit 6,000 to 12,000, so the cost of a pass is the agent's reading and nothing else. Its numbers are in the module and are first guesses: alike at cosine 0.9, related at 0.75, filed apart when four of the five nearest sit in one other topic, crowded at 100.
- *Tried and dropped:* flagging a topic whose description is far from what it holds, by the cosine between the two. It doesn't separate them: a description that is only the topic's name and where it lives scored 0.50 to 0.61 on topics named after their subject, above several good descriptions. The agent already has every description in context, so the skill has it judge them and gives it a topic's most typical memories to write from.
- *Tuning:* `tapestry_file` refiles memories the agent holds, `tapestry_topics` moves a topic with everything under it, or onto another, only after the user confirms, and `tapestry_associate` links two memories or adjusts a link. A topic is stored by number, so a move changes names alone; evidence recorded earlier keeps the name the topic had then.
- *Every one of those is a [change](docs/primitives/CHANGE.md)* (`src/tapestry/change.py`, the owner's decision, 2026-11-19: an agent may modify its own mind if it is logged and can be reversed). A change stores what was there and what is there after; applying one checks the mind against the first, so one piece of code makes a change, undoes it and makes it again, and an undo where the mind has moved on is refused. Taking a topic into another is two changes, the filing and the removal. `tapestry_changes` lists them and undoes one, or everything a session changed. Not covered, on purpose: notes and supersedes (a note that superseded another is undone by forgetting it, which makes the old one current again), working memory, and forgetting. Whole-file copies were rejected: restoring one discards what was learned since, and keeps what was forgotten.
- *Not built:* any record of which memories were shown and then used, so nothing here says a memory is never useful. Not measured: whether an agent following the skill makes a mind better; the first pass on the owner's mind is the first evidence.

**K. A session's own state in Claude Code** (`src/tapestry/hosts/claude_code.py`, `mcp_server.py`). The topics a session opened are kept by session, not by folder, so they are open in that session alone, whichever mind it attaches to and whatever else runs in the folder; resuming a session finds them again. The tool server is started once for a running Claude Code and outlives a cleared or resumed conversation, and the session id in its environment is the one it started with, so every hook records which session that Claude Code is in now, by its process id, and the server reads that before each call: it is the hooks' parent and the server's (checked on this machine; Claude Code's documentation names `CLAUDE_PID` for hooks only). Without it, notes made after `/clear` joined the previous conversation's episode. What a session or a running Claude Code leaves is cleared out after thirty days. Not exercised: `/clear` in a live session.

**L. Knodules** ([Knodule](docs/primitives/KNODULE.md), [Share](docs/capabilities/SHARE.md); `src/tapestry/knodule.py`, `src/tapestry/share.py`, the `tapestry_knodule` tool and `tapestry knodule`). A knodule is a JSON file (`tapestry-knodule/1`): name, description, publisher, version and the one it follows, its topics relative to its own, and memories with an identity, content, volatility, topics and the identities they replace. Loading refuses any other key, which is how evidence, belief and anyone's words are kept out. A memory's identity is a hash of its key in the publishing mind, so it survives republishing; a version names as replaced the earlier identities whose memory was superseded, in the publisher's mind, by one it holds.
- *Mounted, kept in the mind's own store.* The map's mount is behaviour, so a mounted knodule's memories are rows in `memories` like any other, keyed `knodule:<name>:<identity>`, with `knodule_memories` naming the knodule and identity of each and `knodules` the version mounted and the topic it sits in (both tables made on first mount, outside the schema, so the viewer still reads a mind that has none). Search, hints, filing, belief and forgetting need no special case. The mounting mind embeds the memories itself, in batches, so a knodule carries no model's vectors: 996 memories of `elden-ring/gameplay` mounted in 3.5s on this machine.
- *Belief.* The knodule's say-so is evidence with source `knodule` (0.70, as another agent's word), dated by the version's publishing time and naming the version in its trigger, so a newer version that repeats a memory is a new report, the way the user saying it again in another conversation is. A version replacing one supersedes it (with the knodule as the source) and is linked to it; a withdrawn one, and everything on removal, is forgotten unless the mind has an observation or confirmation of its own, and then stays as the mind's own with the knodule's evidence still on it. That forgetting records nothing as forgotten, so mounting the knodule again brings it back; a memory the owner forgot is recorded under its key, so no later version brings it back. A memory kept as the mind's own is taken back into the knodule if it is mounted again.
- *Choices the map leaves open.* A topic published from a mind leaves out memories mounted from another knodule. The name defaults to the topic's, with `/` as `-`. A topic holding a mounted knodule can't be removed or taken into another until the knodule is removed. A mind served from a server reads and writes knodule files on the client's machine: `mcp_server.Remote` sends them inline. `tapestry knodule` acts on the mind on this machine, as `redraw` does.
- *Links to a replaced memory* ([Association](docs/primitives/ASSOCIATION.md), `Mind._brought_to_mind`): an association to or from a superseded memory acts as one to or from the memory current in its place, for every supersession, not only a knodule's. Where an old memory and its replacement both lead to one place, that counts once, at the stronger. `bench.later` (2026-12-02, logged), before and after: on the ideal mind every arm as built is unchanged, and the one change is `everything/z3`, an arm not built, whose hints led to 0.702 of wanted facts against 0.723 (one fact of 47); on the drawn mind nothing changed. Neither mind holds many corrections, so this measures that nothing broke, not that stranded links are found again: no eval in `bench/` has a later prompt that wants what a corrected memory was linked to.
- *Not built:* verifying a publisher (needs owner keypairs), and publishing or mounting in the server's viewer. Not measured: how an agent uses a mounted topic, and whether a knodule's memories at 0.70 are believed enough to be used.

### 6. MVP: one memory across machines

Decided with Will on 2026-11-22, after an audit and an independent MVP draft. Its pitch:

> Tapestry gives your AI agents one memory that follows you from machine to machine. Tell Claude something on your laptop today, and next week on your desktop it already knows, so you don't explain it again. After each conversation it quietly keeps the few facts worth keeping. Before each reply it puts the ones that matter right now in front of the agent, and keeps the rest out of the way. When it gets something wrong, you can ask where that came from and correct it or make it forget.

The MVP is the smallest product that keeps that promise for one owner with a few agents on two or three machines. Stage 7 has why minds are served from one place, and the full hosted design this grows into.

**In the MVP**
- **Hosts:** Claude Code first (the Agent SDK comes with it), then Hermes, once the server protocol has settled, since Ash and Wren live there.
- **Memory:** memories with source and evidence, belief replayed from evidence with fading by volatility and the four belief words, supersession, complete forgetting.
- **Drawing on wherever the owner chose a model.** Facts are drawn from ended episodes and filed to the place's topic or the general one. Today drawing runs only when `claude` is chosen, which a new install never is: `auto` and no choice draw nothing. (Ash's mind has `claude` chosen and drew 12 facts from 7 sessions on 2026-11-22.) On the server, drawing uses a Claude API key (Haiku), and no machine needs `claude -p`.
- **Recall:** semantic and keyword fusion, the session-start guide, directory and hints for the place, and up to 3 highlights before each turn within the budget, with match, belief and learned labels.
- **Tools:** `recall`, `note` (a user's correction is a note that supersedes), `why`, `forget` (two steps), and `topics` limited to list, open and describe.
- **Topics:** the place's topic, created from the repository, plus general.
- **Failure visibility:** `MEMORY UNAVAILABLE`, including when the server can't be reached, `MEMORY GAP` and `BACKGROUND WORK IS BEHIND`. A session never looks like it remembers when it doesn't.
- **Server, in its smallest form:** one process holding the owner's minds, serving the tools over MCP Streamable HTTP and the hooks over a small API (session start, before a turn, adding turns). One token per agent per machine, approved by the owner adding it to the server's config, stored as a hash, revoked by deleting its line, and named on every write. One container behind Caddy for TLS, and a nightly SQLite backup.
- **Viewer:** moves into the server and lets the owner change a mind, signed in with the owner's own token until accounts exist.
- **Offline:** Claude Code catches up on its own, since its hooks re-read whole transcripts, keyed by turn and with their original times. Hermes holds its turns in a local outbox and sends them when the server can be reached again.
- **CLI:** `setup` (server address and token), `hook`, `mcp`, `recall`, `jobs`, `sample`.

**Build order**
1. Conflict judging stopped (2026-11-22): the background job no longer runs it, and a model's conflict judgment no longer moves belief or shows as a conflict (`belief.JUDGED_CONFLICT`). The 100 judgments already made stay in the record. Then the audit's breaks that the MVP keeps, all fixed the same day, each with a check named after its rule and shown to fail without its fix: write transactions take the lock as they begin (the flaky Hermes tests were 'database is locked'); a note and drawing's confirmation of the same words are one report, and a confirmation stamped before its observation no longer makes belief unreadable; the agent repeating what was recalled to it isn't a confirmation; answers carry their session; and Hermes shows MEMORY UNAVAILABLE whatever kept it from reading memory.
2. Drawing on from the start where the owner has chosen a model, and the highlight sample. JOBS lets background work reach only a model the owner chose, so the local plugin stays opt-in (`tapestry judge-with claude`), and on the server, putting a Claude API key in its settings is that choice. The sample is `tapestry sample` (`--mind` for a Hermes mind): it picks highlights recalled in the last week at random, shows each with the user's words at that moment, asks whether it was relevant and is still true, and keeps the answers beside the mind in `samples.jsonl`, never in it. `--report` gives precision over the last week. Built 2026-11-22. It also shows where the conversation was, the few turns before the moment, the agent's reply and the few turns after it, and asks whether the highlight was about what the conversation was about and whether the agent used it, in its reply or the turns after (asked only while the reply is kept), so a judge can be checked against the owner: `python -m bench.live --send jev,haiku` asks Jev and Haiku the three questions that need no owner, about the highlights the owner rated, reading the words from the mind when it runs (a rated highlight whose words have gone drops out), and scores each judge's agreement with the owner, Jev at several cut-offs. Nothing is sent without `--send`, and `--log` keeps counts, never words. `--unrated N` shows what the judges say about highlights nobody rated, from a window ending before the owner's week begins, so the owner sees how each judge behaves without seeing its answers about what they will rate.
3. Run `bench.later` with associations on and off. Associations stay only if they show a gain; until then they are frozen. Run 2026-11-23, lookup path, the 7 prompts that want more than one fact, all wanted facts returned: on the ideal mind none 3/7, as built 4/7, converge 6/7, fan 3/7, fan+converge 4/7; on the drawn mind (redrawn by Haiku, 77 facts) none 4/7, every arm with associations 5/7. So one-hop associations found one more prompt's facts on each mind, and converge's gain shows on the ideal mind alone. Decided: associations stay as built, and stay frozen; converge is not adopted. One prompt either way is the most seven prompts can show, so before anything about associations changes again, the fixtures need more prompts that want several facts.
4. The server, with Claude Code as its client. Built 2026-11-23:
   - `tapestry server run` (`src/tapestry/server.py`): a stdlib threaded HTTP server. Each request is `POST /v1/<what>` with a bearer token: `whoami`, `session-start`, `before-turn`, `turns`, `end`, `tool`. One connection per mind, used by one request at a time. A read-only key's requests run with `PRAGMA query_only`, so the store refuses its writes. Background work runs in the server after an episode ends.
   - What a hook does to a mind lives in `src/tapestry/served.py`, called by the Claude Code adapter on a mind on its own machine and by the server on a mind it serves, so the two can't drift. A contract test checks that recall through the server is the same text as recall from the same mind opened locally.
   - Keys: `tapestry server key add --mind M --agent A --machine X [--read-only]` prints a token once and keeps its sha256 in `keys.json`; `key list`, `key revoke ID`, read from disk on every request so a revoke takes effect on the next one. `tapestry server mind add NAME [--path FILE]` serves a new mind or an existing file. Every turn and evidence entry written through a key carries its id in a new `via` column, added to old minds when they're opened.
   - A machine runs `tapestry connect URL --token T` (kept in `~/.tapestry/remote.json`, mode 600) and `tapestry disconnect`. Connected, the hooks send everything to the server and load no model, and the plugin's own `tapestry mcp` stays the MCP server and forwards each tool call, with the session the hooks recorded. That keeps session tracking on the machine, where only it is known, so MCP Streamable HTTP and `headersHelper` aren't needed yet; a Streamable HTTP endpoint comes with claude.ai connectors. A server that can't be reached, or refuses the token, gives `MEMORY UNAVAILABLE`; turns that couldn't be sent are re-sent with the whole transcript at the next Stop.
   - `deploy/`: a Dockerfile with the model built in, Caddy for TLS, and a backup service (`python -m tapestry.backup`) that copies every mind nightly with SQLite's backup and deletes copies older than 14 days. The image was built and smoke-tested locally.
   - Drawing with an API key: `tapestry judge-with claude-api` (also a plugin setting) draws with `ApiDrawer`, the same prompt, schema and budget as `ClaudeDrawer`, sent by the `anthropic` SDK (the `server` extra, in the image) to `claude-haiku-5-5` with structured outputs, effort medium. Structured outputs take no array limits, so the budget is enforced on the answer, as it already was. A refusal or a cut-off answer is a failure the next session is told of, never an empty drawing. Cost is worked out from usage at Haiku 5.5's price. Not yet run against the live API: there is no key on this machine.
5. The viewer in the server, able to change a mind. Built 2026-11-23:
   - The server serves the viewer's page at `/` and its JSON at `/api/*`, the same routes `tapestry view` answers (`viewer.get`), with `?mind=` choosing among the owner's minds. The owner signs in with GitHub (`tapestry.signin`): `/signin` sends the browser to a GitHub OAuth App with a random state, also set as a cookie, and `/signin/github` takes back the code and the state, asks GitHub which account signed in, and signs them in to that GitHub account's Tapestry account (step 7). The GitHub token is used once, for `/user`, and dropped. Signing in starts a 30-day session: a random token in an `HttpOnly`, `Secure`, `SameSite=Lax` cookie, kept in `sessions.json` only as a hash, so it outlasts a restart; `/signout` ends it. A session opens only its account's minds in the viewer, and a key never opens it. A change, or signing out, is refused when the request's `Origin` is another site's. The request log leaves out query strings, where the code travels. Without `TAPESTRY_BASE_URL`, `TAPESTRY_GITHUB_CLIENT_ID` and `TAPESTRY_GITHUB_CLIENT_SECRET` the server still serves its keys, and `/signin` says what's missing.
   - Looking reads through a connection of the viewer's own, opened with `Mind.reading`, so the store refuses any write a view might make. Changing goes through `POST /api/act`, which calls the agent's own tool through `tools.Session` on the mind as served, under its lock, with `by="user"` and `github:<id>` as `via`: a note or correction is the owner's word whatever the request says, and filing, describing, linking, working memory and undo are changes by the user. Only the acts in `viewer.ACTS` are taken; recall, answers, opening topics and introspection are refused.
   - The page shows Note, Correct, File, Link and Forget (which shows what would go and waits for the owner), New topic and Describe, Keep in view, Rewrite and Remove for working memory, and Undo on each standing change. Moving a topic is taken by the API but has no control on the page, since moving is frozen.
   - Claude Code's mind on the server is a fresh `will`, made on the workstation in `~/.tapestry-server`; Ash's mind is added as its own mind when Hermes moves over (step 6).
   - Checked through the server with the real model in Chrome: sign-in, a note, a correction and a forget, with no console errors.
6. Hermes as a client, with its queue of turns. Built 2026-11-23:
   - `tapestry connect URL --token T --hermes [HERMES_HOME]` keeps the server and token in `$HERMES_HOME/tapestry/remote.json` (mode 600); `tapestry disconnect --hermes` undoes it and says how many held turns weren't sent. The gateway needs a restart to pick either up. A connected Hermes loads no model and opens no mind.
   - Session start, recall before a turn and every tool call are requests to the server, sent with `record: false` from a subagent, cron or flush context, so those read without recording. A server that can't be reached gives `MEMORY UNAVAILABLE`.
   - Turns, Hermes' own memory notes and the end of a session go through `remote.Outbox`: one JSON line each in `$HERMES_HOME/tapestry/outbox.jsonl` (mode 600), appended under a short file lock so `sync_turn` never waits on the network, and sent in order by one sender thread per process (one sender at a time across processes), which retries every minute and is woken by each new turn. What the server has is dropped from the file; a turn sent twice is added once, since turns are keyed. A restart loses nothing, and a provider that starts with turns held sends them. While a send has failed, every prefetch and session start says `MEMORY IS BEHIND` with how many turns are held and why; turns merely on their way aren't called behind.
   - Local Hermes now uses `served.session_start` and `served.before_turn` too, so it shows what Claude Code and the server show: the attached-mind line, the place query for "my work" in place of its own start query, and the "From long-term memory:" header before highlights. What was recalled is still recorded through its writer thread. A contract test checks Hermes' recall through the server is the same text as Hermes' recall from the same mind file opened locally.
   - Checked against a real server with the real model: connect, a note, a turn, recall, the session's end, and disconnect. Not yet done on Ash's box: that needs Tapestry reinstalled in Hermes' venv, `tapestry server mind add ash --path ~/.hermes/tapestry/mind.db` on the server, a key, `connect --hermes` and a gateway restart.

7. Accounts, and the server on Railway. Built 2026-12-09:
   - The server runs on Railway (`deploy/RAILWAY.md`): one service from `deploy/Dockerfile`, its home on a volume, TLS at Railway's edge, and Railway's volume backups in place of the backup service.
   - Anyone who signs in with GitHub has an account, opened the first time they sign in. The server keeps accounts, minds, keys, viewer sessions and each account's history in `control.db` in its home (`server.Registry`), apart from the minds. A mind is found by an opaque id (`m_…`), and its name is a label unique within its account, so two accounts can each have a `will`. Keys keep their `kN` ids, which evidence names as `via`.
   - Everything a request reaches is its account's: a key reaches its one mind, a session in the viewer lists and opens only its account's minds, and another account's mind answers exactly as a mind nobody has. What background work left behind, the topics sessions opened, and the model that draws are kept per account under `accounts/<id>/` in the server's home, so a notice never crosses accounts and nothing draws for an account its person hasn't chosen for.
   - In the viewer, the Account panel lists the account's minds and the keys to each, creates a mind, revokes a key, and shows the account's history: opening it, minds created or brought in, keys approved and revoked.
   - On the server, `tapestry server account`, `mind add NAME --account LOGIN [--path FILE]`, `mind list`, `key list` and `key revoke` stay for whoever runs it. A mind brought in with `--path` is made by whoever runs the server, not the account's person, which [Account](docs/primitives/ACCOUNT.md) doesn't allow. Keys were made that way too, until step 8.
   - Not built: choosing on the server which model draws for an account. Nothing draws on the server until it is.
8. Keys come from the person's approval. Built 2026-12-10:
   - The server is the OAuth authorization server its clients use, as Front Desk's is: the MCP SDK's `MCPServer` serves `/authorize`, `/token`, `/register`, `/revoke` and the metadata, with `signin.Approvals` as its provider, and the whole server is a Starlette app under uvicorn (`tapestry.app`), in place of the `http.server` handler. Requests, codes, tokens and registered clients sit in `control.db` beside the accounts; codes and tokens only as hashes. A key is one approval, named by the client (`Claude Code on willregelmann-mac`); its access token lasts an hour, and its refresh token has no end of its own, is replaced on each use and dies with the key. A client revoking its token revokes its key.
   - A client's request sends the person to `/approve`. Signing in there with GitHub starts a viewer session too, so a second machine within 30 days needs no GitHub round trip. The page names the client and says what reaches the server from it: conversations for Tapestry's own adapters (registered with `software_id: tapestry`), the tools only for any other MCP host. A person with no mind approves into a new one named after their login; with one mind it's chosen, with a new one a click away; with several they choose. Read only is a choice on the page. The page refuses a POST from another site's Origin, and only lists the signed-in person's minds.
   - `tapestry connect URL [--hermes] [--name NAME]` is a native-app OAuth client in the standard library (RFC 8252: dynamic registration, PKCE, a loopback redirect on `127.0.0.1`), and keeps the tokens in `remote.json`, mode 600. Every call renews an expired or refused access token under a file lock, and a process that waited uses what the first one got, since a refresh token works once. Only one connect waits for approval at a time.
   - The Claude Code plugin has a `server` setting. With it set and no key yet, the session-start hook starts `tapestry connect` in a detached process, which opens the approval page, and every hook says memory is unavailable until it's approved; turns wait in the outbox as in an outage. The tool server reads the same setting from Claude Code's settings, since it isn't handed the plugin's options.
   - Any MCP host can connect to `/mcp` directly, signing in through its own MCP OAuth. It gets the tools, declared from the same schemas (`app.Tools`), and instructions saying nothing is shown or drawn automatically. Its topics stay open per key, since the 2026-07-28 protocol carries no session; it has no episode.
   - `tapestry server key add` is gone. Not built: the device-code grant for a machine with no browser (the SDK doesn't serve it), Hermes starting the sign-in by itself (it still needs `tapestry connect --hermes`), and bringing a mind made on a machine into an account, which is still `tapestry server mind add --path` by whoever runs the server.

**Measures**
1. **Stranger rate across machines:** how often a session on one machine makes the owner repeat something told on another. A cross-machine `bench.scenario` (tell on A, ask on B, judged), and a weekly tally from real use. Target: falling toward zero.
2. **Highlight precision:** of the highlights shown before a turn, the share the owner rates relevant and still true, on a weekly sample.
3. **Judged at scale (not yet):** the same questions asked by a cheap judge over many more highlights than the owner rates, once `bench.live` shows which judge, at which cut-off, agrees with the owner. Not built: recording deliberate lookups, so only highlights shown automatically are judged.

**Frozen:** kept working, not developed further, and removed if nothing shows they help. A frozen tool is still offered to agents, unchanged: the MVP's five tools are what it is built and measured on, not the whole list (decided with Will, 2026-11-26).
- Associations: kept as built after step 3 (one more prompt's facts found on each mind), not developed further until there are enough multi-fact prompts to measure a change.
- Working memory, introspection and its skill.
- Nested topics, `move`, `file` and hints at unopened topics.
- Changes and undo, since the frozen acts that change a mind still need them: an agent may modify its own mind only if it is logged and can be reversed (2026-11-19). Moved here from out of the product, 2026-11-26.
- `record_answer` is folded into `note` (`confirms`, 2026-11-26): a confirmation saves nothing new and keeps a direct answer's weight, and a correction is a note that supersedes, as before. Scenarios, Sonnet, 5 runs each: `record-answer`, `correction-note` and `reconfirm-high-stakes` 5/5. A first form, `answers`, that took corrections as well was passed for an unprompted correction in 5 of 5 runs, which would have given it a direct answer's weight, so corrections kept `supersedes` alone.

**Out of the product.** Removing each one is a change to the map, made with the code that removes it.
- The conflict judges (Jev and Claude) and the judge choice with its disclosure text. Supersession during drawing handles corrections, and one server key leaves nothing to choose.
- `redraw` and the mnemonic importer: tools for development and a one-off migration, not shipped.
- The bench prototypes (`learn`, `recur`, `gate`, `split`, `keep`, `replay`, `follow`, `judge_compare`): their findings are already written here, so they move out of the product's tree. `bench.scenario`, `bench.later`, the fixtures, metrics and extraction evals stay as internal tooling.

### 7. Hosted minds, in full

Built once someone other than the owner uses Tapestry. The MVP (stage 6) builds the smallest form of it.

Will wants one mind reached from several machines, through a remote MCP server with real sign-in, and Tapestry may one day be run for other people. Decided with Will on 2026-11-22.

**One place serves each mind, instead of synced copies.** The map used to defer Connect and Disconnect, which made a mind on another machine this machine's copy. Copies that sync can drift and need merging, and a SQLite file allows one writer. A mind served from one place has neither problem, at the cost that every host depends on reaching it. The [hooks](docs/interfaces/HOOKS.md) reach it as well as the tools: serving only the tools would leave other machines with no recall before a turn and nothing added to the episode, so the mind would stop learning there.

**People own every mind in full; agents attach by key.** Two other shapes were weighed. Each agent registering a mind of its own was turned down because only the account holder creates minds. A custody model, where the account holds a mind that belongs to its agent and the account's reads are recorded, was drafted and turned down by Will: the user always has full privileges on all minds, and agents have access to specific minds by key. Recording the operator's reads stays, for when someone else runs the service. The person's own Claude Code mind is just another mind in their account. The owner's rights are carried out by any agent holding a key, and directly in the viewer, which stops being read-only: Will decided the owner can change a mind there too, with every act recorded as the same act through an agent would be, but from the owner.

**Offline turns are kept and added later**, rather than lost, so an outage costs recall for a while, not the conversation. Turns waiting on a machine are never searched, so they aren't a copy of the mind.

How it's built:

- **Server.** One process serves the minds it holds, one store per mind as now. It serves the [tools](docs/interfaces/TOOLS.md) over MCP Streamable HTTP, with plain JSON replies since every tool is one request and one reply, and the hooks over a small HTTP API the agent never sees: session start, before a turn, and adding turns. The embedding model loads once. Hermes's provider and the Claude Code hooks become clients; the hooks keep a local queue of turns for when the server can't be reached.
- **Minds by ID.** A mind is an opaque ID, and its name is a label, so renaming changes nothing and names can't collide across accounts. Every request is routed by mind ID, so minds can later be sharded across instances by adding a lookup rather than changing the API. Accounts, keys and sign-in requests live in a small control database, not in the server's memory.
- **People sign in with GitHub** (OAuth, then the user API for identity).
- **Agents connect through OAuth.** The server is the OAuth authorization server for its clients, as Front Desk's is (the MCP SDK's auth provider, behind GitHub sign-in): a client's authorization request sends the person to sign in and approve it for a mind, and the client gets an access token and a refresh token it renews on its own, so an autonomous agent is approved once. A key is that approval; its tokens are kept only as hashes. An MCP host that connects to the server directly (Claude Desktop, Cursor, `claude mcp add`) uses its own MCP OAuth and gets the tools. Hermes and the Claude Code plugin's local `tapestry` process are clients in the same way, with a loopback redirect, or a device code on a machine with no browser.
- **Claude Code**: Claude Code's MCP OAuth token can't reach the hooks (a session-start hook runs before MCP servers connect, and the Stop hook has to read the transcript file), so the plugin's local `tapestry` process is the client, not Claude Code. It starts the sign-in itself the first time a session has no key, holds the tokens, and both the hooks and its local MCP server use them.
- **The viewer** moves into the server, behind the same GitHub sign-in, and is no longer opened read-only: its changes go through the same core calls the tools use (`Mind.remember` with the owner as source, `change.*`, forgetting after confirmation), so an act is recorded the same way whichever surface made it. The loopback-only, read-only `tapestry view` stays for local minds until they move.
- **The judge** uses a Claude API key, not the logged-in `claude` CLI, since a server can't share a person's subscription.
- **At rest**, each mind is encrypted with its own data key, so destroying the key makes forgetting and destroying reach backups.
- **Packaging.** One container: the server plus the embedding model (23 MB, built in). Docker Compose runs it behind Caddy for TLS, with Litestream copying each mind to object storage. Not Kubernetes: one writer per mind means replicas can't share a mind, so Kubernetes would be one replica with a volume. The path to scale is sharding minds by ID, not replicas.
- **Hearth** has to support agent credentials well, so each agent it runs holds and uses its own key.

### Deferred
- Verifying who published a [knodule](docs/primitives/KNODULE.md): until owner keypairs exist, the publisher is shown as the knodule's own claim
- [Calibrate](docs/capabilities/CALIBRATE.md): learning source reliability from answers (Dawid–Skene), and volatility per class from observed changes
- Checks on who a note says it came from: the agent is trusted to write its own memories accurately
- Signed writes, and encrypting each mind with its owner's key: until Tapestry runs minds for anyone but whoever runs it, or a knodule's publisher has to be verified. Stages 6 and 7 attribute every write to its token or key, which covers attribution and revocation meanwhile.
- A profile card that is always injected into context
- Learning volatility per predicate (needs ≥ 20 observed changes)

## Open questions
2. **Reverting:** can a changed memory become true again (pink → blue → pink)? The model assumes not, so a reverted value is a new memory.
3. **Stakes:** should the stakes of acting on a memory be rated by the reasoner per task, or tied to tool risk tiers?
4. **Belief display:** show the agent one number (`p_now`), or both factors (right when last checked, still true now)?
5. **Hermes topics:** Hermes sessions have no place, so none open by default. Should anything open topics for Ash automatically?
6. **Cross-host minds:** should Will's mind be shared by Claude Code and Hermes when Will talks to Hermes directly, or should they be separate minds?
7. **Naming:** the Hermes provider's name, and the on-disk layout.
8. **Topic misses:** measured in the namespace-miss scenario (the agent has the tools and must choose). With the guide, the agent searched the right unopened topic in 3/3 runs, so no hints for now. Worth rechecking with more topics and vaguer descriptions.
9. **Which model draws:** Haiku is cheap and was good on one made-up conversation. Measure it against Sonnet on real episodes before the 1,210 migrated turns are drawn.

## Key references
- **Staleness and supersession:** Zep/Graphiti arXiv 2501.13956, MemStrata 2606.26511, STALE 2605.06527
- **Consolidation risk:** 2605.12978 (memories degrade under repeated LLM rewrites), HaluMem 2511.03506, LongMemEval 2410.10813 (add derived facts as extra search keys, don't replace)
- **Spreading recall:** HippoRAG 2 2502.14802; RAG vs GraphRAG 2502.11371
- **Belief:** Nous 2606.22030, Hindsight 2512.12818, MemTX 2607.23929; Horvitz CHI'99 (when to interrupt)
- **Human memory:** Schacter, *The Seven Sins of Memory* (1999); Anderson & Schooler (1991); McClelland et al., complementary learning systems (1995); Turrigiano (synaptic scaling); Godden & Baddeley (context-dependent memory)
