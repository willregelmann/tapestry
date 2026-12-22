---
status: proposed
---

# One process on a machine holds a mind for the hooks that come and go

## Context and Problem Statement

A mind on this machine and a mind on a server were reached by two paths. For a local one, every Claude Code hook was a process that imported Tapestry, loaded the embedding model and opened the mind, then threw all of it away. That cost most of the time a prompt waited, and each session's tool server loaded a model of its own as well. The two paths also failed differently: turns for a server were kept until it answered, while turns a local mind couldn't take were only reported as lost. Can one path serve both, with the model loaded once?

That raises five questions: how such a process starts, stops and is replaced with nobody running it; how it is reached; what happens when it dies or can't start; how [jobs](../interfaces/JOBS.md) keep their rules; and whether Hermes uses it.

## Decision Drivers

* One path to a mind, so that a session behaves the same wherever its mind is.
* No step for the user, and nothing left running that isn't used.
* A turn is never lost silently, and an agent is never told that nothing was done when something may have been.
* Minds are private: no other person on the machine, and nothing on a network, can ask.
* The plugin installs without the web server's dependencies.

## Considered Options

* A process for each mind, started by whoever needs it, asked over a socket beside the mind
* One process for every mind on the machine
* A service the system's own manager starts, such as systemd or launchd
* Tapestry's server, run on the loopback address
* No process: only make each hook load less

## Decision Outcome

Chosen option: "A process for each mind, started by whoever needs it, asked over a socket beside the mind", because it is the server's path with a different address, and what it needs to start once, stop and recover is a file lock.

**How it starts, stops and is replaced.** A hook that finds nobody holding the mind starts a holder and waits for it. The holder is whoever has a lock beside the mind, which the system releases when its process ends for any reason, so several started at once leave one, and one that crashed leaves nothing to clear up. It stops when nothing has asked it anything for half an hour. After a plugin update it sees that the launcher names a newer runtime, finishes what it was asked and stops, and the next request starts the new one. It greets each caller before the caller says anything, so a caller that wasn't greeted knows it wasn't heard and asks again. That is what makes stopping safe at any moment.

**How it is reached.** Through a Unix socket in a folder beside the mind that only this user can enter. A caller refuses to ask when others could enter it. Nothing listens on a network. It is asked what a server is asked, in the same words, one line of JSON each way, with nothing beyond Python's standard library.

**What happens when it dies or can't start.** What happens when a server can't be reached. The session is told memory is unavailable and why. What was said waits in this machine's outbox, sessions are told the mind is behind, and it is added once the mind opens. A tool that was asked and got no answer says it isn't known whether it was done. One that hangs isn't killed: sessions are told its process id.

**How jobs keep their rules.** The holder does no background work. It starts a job as a hook did, in a process of its own, with the environment of the session it is for, so a job outlives the holder, never holds up an answer, and follows the choice of model as it stands.

**Whether Hermes uses it.** No. Hermes is itself one long-lived process with the mind open and the model loaded, which is what the holder is for hooks. Asking another would cost it a dependency on something starting and stopping beside it, and gain nothing. So `Here`, a mind held by the host's own process, stays for Hermes alone, and Claude Code no longer uses it. Commands that take a mind's file, such as `redraw`, still open it themselves: they show a plan and wait for the owner, which no request should be held open for.

### Consequences

* Good, because a prompt waits about a third as long once a holder is running, 141 ms where it was 421 on one machine, and the turns of a session whose mind won't open are kept, not only reported.
* Good, because sessions share one loaded model, where each session's tool server had its own.
* Bad, because the first hook after a pause has a process to start as well as a model to load, and is a little slower than before, by 15 to 20 ms of about 420 where it was measured.
* Bad, because there is now a process that can hang, and every session on that mind shares it. Before, a hook that hung took only itself.
* Bad, because the model stays in memory for up to half an hour after the last use.
* Bad, because a mind's folder has to be on a file system that allows sockets, which some folders shared into a container or a virtual machine aren't.

### Confirmation

* [Hooks](../interfaces/HOOKS.md): a session reaches its mind the same way wherever it is, and what is kept running answers only the person it runs as, stops once unused and gives way to a newer version.
* `tests/test_holder.py` runs each race with real processes: sessions that start at once, a request as it stops, a crash, and an update.
* `bench/hook_time.py` times the hooks from start to finish.

## Pros and Cons of the Options

### One process for every mind on the machine

* Good, because the model would be loaded once however many agents a machine has.
* Bad, because each agent installs its own copy of the plugin, which can be of different versions, and each would keep replacing the other's.
* Bad, because one agent's process would hold every agent's mind, settings and environment.

### A service the system's own manager starts

* Good, because the system would do the starting, stopping and restarting.
* Bad, because each system has a different one, some have none, such as a container, and a plugin has no moment at which to install or remove it.

### Tapestry's server, run on the loopback address

* Good, because it exists.
* Bad, because every user and web page on the machine can reach a loopback port, so it would need keys and approval to be safe, and the plugin would install the web server.

### No process: only make each hook load less

* Good, because nothing is left running and nothing can race.
* Bad, because loading the model and checking it is most of the time, and every prompt needs it.
* Bad, because the two paths stay.
