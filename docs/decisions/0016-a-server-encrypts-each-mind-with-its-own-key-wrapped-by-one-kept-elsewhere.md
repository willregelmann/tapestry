---
status: proposed
---

# A server encrypts each mind with its own key, wrapped by one kept elsewhere

## Context and Problem Statement

A Tapestry server keeps minds as plain SQLite files, so whoever gets a copy of its disk, or of a backup, reads every mind on it. The plan put encryption off until Tapestry runs minds for someone other than whoever runs it, and expected it to make destroying a mind reach the backups. How should a server keep minds encrypted, where do the keys live, and what does that let us say about forgetting?

## Decision Drivers

* No cryptography of our own: an established library for the file, and another for wrapping keys.
* The word index, the write-ahead log, zeroing what is deleted, read-only opening and SQLite's own backup all keep working, on x86-64 and arm64 Linux and on Python 3.11 to 3.14, from wheels.
* A mind on its owner's own machine stays as it is, with nothing more to install.
* What can't be opened is said, and never replaced by an empty mind.
* The docs and the approval page claim no more than is true.

## Considered Options

* SQLCipher through `sqlcipher3`, each data key wrapped with Fernet
* SQLite3 Multiple Ciphers through `apsw-sqlite3mc`
* Encrypting what is said, column by column, inside a plain SQLite file
* An encrypted disk under the server

## Decision Outcome

Chosen option: "SQLCipher through `sqlcipher3`, each data key wrapped with Fernet", because it is the only one that encrypts everything in the file and changes almost nothing above it. `sqlcipher3` is the standard module's interface over another library, so the primitives' queries run unchanged.

* Each mind has a random 256-bit data key, given to SQLCipher as a raw key. It is kept in `control.db`, wrapped by the server's master key with Fernet, from `cryptography`, which was already installed with the server's OAuth support. Fernet's own `MultiFernet` replaces a master key.
* The master key comes from the environment or a file outside the server's home. A server that can't open every data key it holds doesn't start.
* An encrypted mind's file is made together with its row, so one missing later is known to be lost.
* Encrypting a mind that isn't is a command, run with the server stopped. It writes a copy with SQLCipher's own export, opens the copy afresh, compares every row, and only then puts it in the file's place in one step. The data key is kept before the file is touched and marked as unfinished until it is done.
* Backups take `control.db` too, since a mind's copy is useless without its wrapped data key.

### Consequences

* Good, because a copy of the disk or of a backup no longer gives up what encrypted minds hold.
* Good, because a master key can be replaced without rewriting a mind.
* Bad, because losing the master key loses every encrypted mind, backups included.
* Bad, because **destroying a data key does not by itself reach older backups.** A backup that can be restored has to hold the wrapped data key, and Railway's are of the whole volume, `control.db` included. It reaches them once the master key is replaced and every copy of the old one is destroyed, which also makes those backups impossible to restore whole.
* Bad, because one forgotten memory stays in a backup of its mind until that backup goes, as before.
* Bad, because the server still opens every mind it serves, so whoever runs it can still read them. This decision doesn't change that, and doesn't stand in for encrypting a mind with its owner's key, which stays deferred.
* Bad, because the names of accounts, minds and keys in `control.db`, and the topic names and failure notices beside each mind, aren't encrypted.
* Bad, because `sqlcipher3` has one maintainer and its wheels carry no published provenance. `uv.lock` pins their hashes. SQLCipher 5, in preview now, changes the format, so the connection asks for version 4's settings outright and the dependency stops below 0.8.

### Confirmation

* [Mind](../primitives/MIND.md): what opens an encrypted mind is its own and is never kept with it, and a mind that can't be opened is never replaced by an empty one.
* [Sign-in](../interfaces/SIGN_IN.md): the approval says how this server keeps minds.
* `tests/test_at_rest.py` looks for a memory's words in the raw file and its write-ahead log, opens minds with missing and wrong keys, kills the encrypting at each step, and restores from a backup.
* `bench.at_rest` measures what it costs: about 30 ms on the first recall after opening a mind of 5,000 memories, and next to nothing after.

## Pros and Cons of the Options

### SQLCipher through `sqlcipher3`

Looked at on 2026-12-21, version 0.7.0: SQLCipher 4.22.0 on SQLite 3.55.0 with its own OpenSSL, zlib licence, wheels for manylinux and musllinux on x86-64 and arm64, Python 3.9 to 3.15, seven releases since December 2025. Its two newest are a day old: they are the first with SQLCipher 4.22, which its makers strongly recommend moving to.

* Good, because it was run on Python 3.11, 3.12, 3.13 and 3.14 on x86-64, and does everything the code relies on: the word index, the write-ahead log, zeroing deletes, `mode=ro` with `query_only`, extended error codes, and the backup between two files with the same key.
* Good, because temporary files stay in memory, so nothing plain is spilled to the disk.
* Neutral, because its errors aren't the standard module's, so they are caught by the names the connection gives them.
* Neutral, because SQLite's locks don't hold between two copies of the library in one process, so a file is only ever opened by one of them.
* Bad, because backup between a plain and an encrypted file is refused, so encrypting an existing mind needs the export.
* `sqlcipher3-binary` has wheels for x86-64 only, `sqlcipher3-wheels` is a fork last released in January 2026, and `pysqlcipher3` has had no release since 2023 and no wheels.

### SQLite3 Multiple Ciphers through `apsw-sqlite3mc`

Version 3.54.1.1, of 2026-12-11, with wheels for the same platforms and Python 3.11 on. Not run.

* Good, because it is kept up to date and offers several ciphers.
* Bad, because APSW deliberately isn't the standard module's interface: transactions, errors and scripts all differ, so every primitive's store code would have to work with two.
* No build of it with the standard module's interface was found on PyPI.

### Encrypting what is said, column by column

* Good, because it needs only `cryptography`.
* Bad, because the word index holds every word and would have to stay plain or go, and which columns to encrypt and how to bind them would be a design of our own.

### An encrypted disk under the server

* Good, because it needs no code.
* Bad, because it is opened for as long as the server runs, Railway's documentation of volumes and backups names no key of ours, and one mind can't be told from another.
