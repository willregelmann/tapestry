# A place carries knodules that the sessions working there mount

## Context and Problem Statement

A knodule was mounted only when the owner or the user asked, after seeing what it was. A project's knowledge, such as how its code is laid out, how its team works or what its terms mean, belongs with the project the way its docs and its agent skills do: a skill in a repository's `.claude/skills` is there for every session in that repository, with no one installing it. Asking each person, in each mind, to mount the project's knodule by hand means most minds working on the project never have it, and those that do fall behind its newer versions. Can a place carry knodules that its sessions mount on their own?

## Decision Drivers

* Every mind whose sessions work in a project has the project's knodules, at their newest version, without anyone mounting them.
* What a place carries comes to mind in that place, not everywhere the mind goes.
* Nothing crosses into a mind that no person chose to put there.
* A memory ends only when its owner asks.

## Considered Options

* Mounted by the sessions working in the place, under the place's topic, following newer versions but never removing
* Offered by the sessions working in the place: the agent tells the user and mounts only when they agree
* Mounted and removed by the place: the mind holds exactly what the place carries now

## Decision Outcome

Chosen option: "Mounted by the sessions working in the place", because the owner asked for knodules a project carries to be mounted on their own, the way skills a repository carries are loaded. Putting a knodule in a place is the person's choice, as asking for one is, so sharing stays deliberate. Mounting under the place's topic means it comes to mind where the place's topic is searched, which is where it was put.

Mounting a newer version without asking can't forget anything, so what a newer version no longer holds is withdrawn, the way a memory a source read again no longer says is withdrawn: kept in history, never current, and never deleted. This holds for a newer version mounted by hand too, so a knodule's versions behave the same whoever mounts them. Removing a knodule still forgets what only it gave, and still waits for the owner or the user.

### Consequences

* Good, because a project's knowledge reaches every mind working on it, and stays at its newest version, with nothing to install.
* Good, because a newer version mounted by hand now takes nothing away, so mounting one needs no warning about what would go.
* Bad, because whoever can change a repository can put facts into the mind of everyone who works in it. They are believed only as another agent's word, and only come to mind where that project's topic is searched.
* Bad, because a knodule the place stops carrying stays mounted until someone removes it, and switching to a branch with an older version or none leaves the newer one in place.

### Confirmation

* [Share](../capabilities/SHARE.md): sharing is deliberate, a place's knodules are mounted under its topic, and a place never removes one.
* [Memory](../primitives/MEMORY.md): a memory every knodule that gave it has stopped holding is withdrawn.
* [Hooks](../interfaces/HOOKS.md): a session's start mounts what its place carries.
* [Commands](../interfaces/COMMANDS.md): mounting a newer version no longer takes anything away.

## Pros and Cons of the Options

### Mounted by the sessions working in the place

* Good, because it is how a repository's skills work.
* Bad, because the mind holds a knodule the place no longer carries until someone removes it.

### Offered by the sessions working in the place

* Good, because the user sees every knodule before it reaches their mind.
* Bad, because each person in each mind still has to say yes, and again for each newer version, which is what the owner wanted gone.

### Mounted and removed by the place

* Good, because the mind always holds what the place carries now.
* Bad, because removing forgets, so switching branches would forget and bring back memories, losing the mind's filing and associations on them, and forgetting would no longer wait for anyone.

## More Information

Written when the map was changed, from the owner's request that knodules in a project be mounted on their own, like `.claude/skills`.
