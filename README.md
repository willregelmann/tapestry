<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/svg/tapestry-horizontal-color-on-dark.svg">
    <img src="brand/svg/tapestry-horizontal-color.svg" alt="Tapestry" width="320">
  </picture>
</h1>

Long-term memory for AI agents: facts that come to mind when they matter, and stay out of sight when they don't.

Whenever an agent is about to act, Tapestry answers one question: **what should I have in mind right now?** Read [`docs/INTENT.md`](docs/INTENT.md) for why, [`docs/`](docs/) for what must always hold, and [`PLAN.md`](PLAN.md) for how it's being built.

**Status:** Conversations are kept as episodes and the facts they taught are drawn from them in the background; facts are linked as they're written, and recall follows those links. Recall with separate match and belief labels, topics, supersession, forgetting and recording the user's answers work in Claude Code, the Claude Agent SDK and Hermes Agent. Verification and calibration aren't built yet; see [`PLAN.md`](PLAN.md).

## Claude Code

```
/plugin marketplace add willregelmann/tapestry
/plugin install tapestry@tapestry
```

There is nothing else to run. The first session after installing builds the runtime in the background, in the plugin's own data directory (`~/.claude/plugins/data/tapestry-tapestry/`), and downloads a small embedding model into `~/.tapestry/model`, checking its hash. It does the same after a plugin update that changes the code, and keeps serving from the old runtime until the new one is ready. Until the first build finishes, every prompt says memory is setting up and where its progress is logged, rather than failing silently; start a new session or run `/reload-plugins` once it's done. Your minds stay in `~/.tapestry/minds`, so removing the plugin never removes your memories.

Each session starts with the topics the agent can search, its working memory, and hints at where memory holds something about its project. Before every prompt the agent is shown only the few memories that clearly bear on it, from the general topic, which holds what matters everywhere, and the current project's topic, named after the repository's root folder. Hints say where more may be: further matches, and other topics whose descriptions suggest they bear on the prompt. The agent follows them with a search when it decides to, so context isn't spent on everything that might be relevant. Other topics, such as a person or a subject, stay out of sight until the agent searches or opens them; it can always see their names and descriptions.

The conversation itself is kept as the session's episode, word for word, and is never recalled. Once the conversation goes quiet or its session ends, a model draws the lasting facts it taught, files each in the topic where it matters, links it to the memories it builds on, and lets the words go after a while. The agent can also note a fact at once. Five tools let it search, explain, note (including the user's answer that something is still true), forget and manage topics: `tapestry_recall`, `tapestry_why`, `tapestry_note`, `tapestry_forget` and `tapestry_topics`. Your memory lives in `~/.tapestry/minds/<you>.db`.

While you work, one small background process keeps your mind open and the embedding model loaded, so prompts don't wait for either. Hooks start it, only you can reach it, it listens on no network port, and it stops half an hour after it was last used. What it did is logged beside the mind, in `<you>.db-state/holder.log`.

A project can carry knodules, topics published for other minds to use. Every session working in the project mounts them and starts with them open. Put a knodule's file in `.tapestry/knodules/`, or name one in another git repository in `.tapestry/knodules.toml`:

```toml
[style]                        # the knodule's name
github = "atlas-team/handbook" # or git = "git@example.com:team/handbook.git"
ref = "v3"                     # a tag, a branch or a whole commit hash; the default branch when left out
path = "knodules/style.json"   # .tapestry/knodules/<name>.json when left out
```

A commit hash always gives the same knodule. A tag or a branch is looked up each time a session starts. Private repositories work with whatever access your own `git` has.

To give an agent a mind of its own, start its Claude Code with `CLAUDE_CONFIG_DIR` set to a directory of its own. Its mind, its sign-in to a Tapestry server and its choice of model are then in `.tapestry` inside that directory. Run `tapestry` commands for it with the same `CLAUDE_CONFIG_DIR`. Set `TAPESTRY_HOME` to keep them anywhere else, such as `~/.tapestry` for an agent that should share your mind. Set it as well when you set `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`: Claude Code then hides `CLAUDE_CONFIG_DIR` from its hooks, and without `TAPESTRY_HOME` the agent would use the mind in `~/.tapestry`.

### Choosing the model

Drawing facts from conversations happens in the background, with a model you choose. Until you choose, nothing leaves your machine, conversations wait unread, and each session says how many are waiting.

In the plugin, installing or `/plugin configure tapestry@tapestry` asks which model (`claude`, `claude-api` or `none`); each choice says what is sent where. Outside the plugin:

```
tapestry draw-with claude       # Sonnet, through your Claude Code login
tapestry draw-with claude-api   # Sonnet, through the Claude API with ANTHROPIC_API_KEY, billed to that key
tapestry draw-with none         # nothing is sent; only what the agent notes is remembered
```

Each command prints exactly what is sent where, and refuses a model that can't run on this machine. If the model you chose stops being able to run, the next session is told that background work is behind.

A mind on a Tapestry server is drawn on the server, with Sonnet through the Claude API whenever the server has `ANTHROPIC_API_KEY` set, for every mind on it. The page that approves a machine says whether it does.

### Learning a subject

In Claude Code, run `/tapestry:learn <subject>`, or ask the agent to learn about something. The agent searches the web and chooses the sources worth learning from, and Tapestry reads each one in full in the background, keeping what it says in the subject's topic with each fact citing its source. Sources are read by the model you chose, like conversations, and wait until you choose one.

### Looking at your memory

In Claude Code, run `/tapestry:view`, or ask the agent to show you your memory. Outside it:

```
tapestry view                 # opens your mind in the browser, on its server when it's on one
tapestry view --mind PATH     # another mind, such as a Hermes profile's
```

The viewer shows your topics, the memories filed in each and the associations between them, how much each memory is believed and why, what it superseded, and the words it was drawn from while its conversation is still kept. Try recall shows what the agent would be given before a turn, word for word. For a mind on a Tapestry server, it is the server's own page, where you sign in and can also change what is remembered. For a mind on this machine, the viewer only looks: nothing in it changes what is remembered, and to correct or forget something you ask the agent. That one serves on `127.0.0.1` only, at an address that carries a one-time key, and the page loads nothing from elsewhere. Started from Claude Code, it runs in the background and stops by itself once it has gone unused for half an hour. A mind written by an older version is refused until a session has brought it up to date.

A mind written by an earlier version, which kept every turn as a memory, is brought forward the first time it's opened: its turns move into episodes, to be drawn from like any other, and a copy of the old file is kept beside it.

## Claude Agent SDK

Load the same plugin:

```python
ClaudeAgentOptions(plugins=[{"type": "local", "path": "/path/to/tapestry"}])
```

## Hermes Agent

Install into Hermes' environment and select the provider:

```
~/.hermes/hermes-agent/venv/bin/pip install /path/to/tapestry
# config.yaml
memory:
  provider: tapestry
```

Each Hermes profile gets its own mind in `$HERMES_HOME/tapestry/mind.db`. A Hermes session has no place, so its hints at start are about the mind as a whole, and the same background jobs draw from it, with the model chosen in `~/.tapestry`. To bring over an existing mnemonic store: `tapestry import-mnemonic ~/.hermes/memory_store.db ~/.hermes/tapestry/mind.db`.

## Development

```
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest                    # unit tests
.venv/bin/python -m bench.run                 # retrieval benchmarks
.venv/bin/python -m bench.scenario run        # agent behaviour, judged
```

Set `TAPESTRY_PYTHON=$PWD/.venv/bin/python` to run the plugin from a checkout.
