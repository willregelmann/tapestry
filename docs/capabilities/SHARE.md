# Share

Passes what one [mind](../primitives/MIND.md) knows about a subject to other minds, as a [knodule](../primitives/KNODULE.md): one [topic](../primitives/TOPIC.md) published from a mind, and mounted read-only into any mind that wants it. A mounted knodule is a topic the mind opens like any of its own, while its [memories](../primitives/MEMORY.md) stay the knodule's. Agents attached to the same mind don't need it: they are sessions of one identity.

A project can carry knodules of its own, the way it carries its code and its docs. A session that works in that place mounts what the place carries under the place's topic, so it comes to mind wherever that project's topic is searched, and every mind whose sessions work there has it. A project can hold a knodule itself, or name one that is published elsewhere and the revision of it to use, the way it names the libraries it depends on.

A mind believes a knodule only as far as its own [evidence](../primitives/EVIDENCE.md) goes. The knodule's say-so is one piece of evidence, from its publisher, and everything the mind learns about a knodule's memory afterward is the mind's own, kept beside it.

Deciding to publish, mount, update or remove a knodule takes judgment, so the owner makes that call, or the agent when the user asks for it in conversation. Whoever puts a knodule in a place has decided that the sessions working there mount it. That the user sees what crosses, and what would go, before it happens is fixed.

## Invariants

- **Sharing is deliberate.** Nothing crosses between minds on its own, and no mind can be read from outside. A knodule reaches a mind only because a person put it there: the owner or the user asked, after seeing its name, description, publisher and size, or someone put it in a place a session works in. The agent never publishes, mounts, updates or removes one on its own.
- **A place's knodules are mounted under the place's topic, and nowhere else.** A session that works in a place mounts each knodule the place carries that the mind doesn't hold yet, and each newer version of one it holds, before its first prompt, and says what it mounted. An older version changes nothing, and the session is told that the newer one stays.
- **What a place carries is open there.** A session that works in a place starts with the topic of every knodule the place carries open, wherever in the mind it is mounted. One the session closes stays closed for that session.
- **A place that names a revision carries that revision, and follows nothing newer.** One that names no fixed revision carries the newest there is when a session starts.
- A knodule a place names that can't be reached says so. The copy last read from there is carried in its place, and it never counts as one the place no longer carries.
- A place never removes a knodule. One whose place no longer carries it stays mounted until the owner or the user removes it, and sessions in that place say it is gone from the place.
- Publishing shows the owner every memory that would go, including those also filed in other topics of their mind, before anything is published.
- **A knodule's file stays with whoever asks.** It is read and written on the side of the agent or owner who names it, or of the session whose place carries it, never on a machine that only serves the mind.
- **A knodule's say-so is evidence from its publisher, and never more.** It weighs as another agent's word, dated by the version that last stated it. The mounting mind never takes on the publisher's belief.
- A mounted knodule is a topic of the mind: searched only when opened or named, hinted like any other, and placed and moved by the mind. Its memories reach the agent with the same labels as the mind's own, and always say which knodule they came from.
- **A knodule's memory can be confirmed, superseded, refiled or forgotten in a mounting mind like one of its own.** What the mind records about it is the mind's own evidence and changes.
- Forgetting a knodule's memory hides it from that mind for good, through every later version, and takes the mind's evidence about it. The knodule is untouched.
- Mounting a newer version is evidence from that version: a memory it repeats is confirmed, one it replaces is superseded, and one it no longer holds is [withdrawn](../primitives/MEMORY.md) unless the mind has its own evidence for it. What the mind keeps about the knodule's memories, its evidence, filing, associations and its adjustments to the knodule's own associations, carries over to whatever the new version still holds.
- **Removing a knodule forgets what only it gave.** A memory nothing but the knodule supports goes, after the user sees what would go and agrees. One the mind has its own evidence for stays, as the mind's own, still saying it once came from the knodule.
- The mind's own memories filed in a mounted topic stay the mind's, and stay when the knodule is removed.
- A knodule that can't be read says so, and nothing is mounted from it. An agent is never shown nothing from a mounted topic because its knodule couldn't be read.
