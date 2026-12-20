# A place can name a knodule in a git repository, at a ref

## Context and Problem Statement

A project carried a knodule only by holding its file. A knodule several projects share, such as how a team works, then had to be copied into each of them, and each copy fell behind on its own. The owner asked for projects to include knodules kept elsewhere, such as on GitHub, with pinned refs. How does a project say which knodule, and which revision of it, and who fetches it?

## Decision Drivers

* A project can fix exactly which revision it uses, and the same file then means the same knodule for everyone.
* Private repositories work without Tapestry holding anyone's credentials.
* A repository someone opens can't run anything on their machine by naming a knodule.
* A session starts promptly, and says so when it couldn't look something up.

## Considered Options

* One file naming each knodule's repository, ref and path, read with the person's own git
* Downloading the file over the web from GitHub
* Git submodules holding the knodules

## Decision Outcome

Chosen option: "One file naming each knodule's repository, ref and path, read with the person's own git", because a tag, a branch and a commit already mean what the owner means by a pinned ref, on any git host, and git already has the person's access. It is read on the session's side, as a file the project holds is, so a server never needs access to anyone's repositories.

Only transports that fetch over the network are allowed. Git has others that run a command, and the file naming the repository comes with whatever project was opened.

A version and a ref stay two things. The ref decides which file the project carries, and the version inside it decides what mounting does. So pinning an earlier ref doesn't take a mind back to an earlier version: two projects that pin different versions share one mounted knodule, at the newer, and the session in the other is told.

### Consequences

* Good, because one published knodule serves many projects, and updating a pin is a reviewed change to one line.
* Bad, because a tag or a branch can be moved by whoever holds the repository. Only a commit is fixed.
* Bad, because a session start waits on the network for anything but a commit read before.
* Bad, because a pin doesn't hold where another project has mounted something newer in the same mind.

### Confirmation

* [Share](../capabilities/SHARE.md): a named revision is the one carried, and one that can't be reached says so.
* [Hooks](../interfaces/HOOKS.md): where a project names its knodules, and that naming one never runs anything.

## Pros and Cons of the Options

### Downloading the file over the web from GitHub

* Good, because it needs no git.
* Bad, because it serves one host, and private repositories need a credential of Tapestry's own.

### Git submodules holding the knodules

* Good, because it needs nothing new from Tapestry.
* Bad, because it brings in a whole repository for one file, and a checkout without its submodules silently carries nothing.
