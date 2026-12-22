# Running on Railway

The owner's server runs on Railway. `compose.yaml` beside this file runs the same image anywhere
else, behind Caddy.

## What runs

One Railway project, `tapestry`, with one environment, `production`, and one service, `tapestry`:

- Built from `deploy/Dockerfile` in `willregelmann/tapestry`, with the embedding model built in.
- Its public domain is `https://tapestry-production-9877107a.up.railway.app`, routed to port 8650.
  Railway's edge gives it TLS, so Caddy isn't used here.
- The volume `tapestry-volume` is mounted at `/data`, the server's home: its minds, `control.db`
  with the accounts, keys, viewer sessions and the hashes of what each key's client holds, and each
  mind's state beside its file (`tapestry.state`). It holds each encrypted mind's data key too, wrapped by
  the master key, which is never on the volume ([Encrypted minds](#encrypted-minds)). Railway mounts a volume owned by root, so the service
  runs as root (`RAILWAY_RUN_UID=0`).
- The deploy health check is `/v1/health`, set on the service rather than in a file.
- Backups are Railway's scheduled backups of the volume, set in the volume's settings in the UI. Railway
  keeps a daily one for 6 days, a weekly one for 27 and a monthly one for 89, and one made by hand until
  it is deleted (docs.railway.com/volumes/backups, 2026-12-21). What is forgotten is in them until they go.
- Tracing is on for the service (`railway trace enable --service tapestry`), so Railway sets the
  `OTEL_*` variables on each deploy and the server sends its spans to Railway's receiver. It sends
  only traces; Railway's receiver takes no metrics or logs. Logs are one line of JSON each, which
  Railway reads for the level and for attributes to filter on, such as `@status:>=500` or
  `@duration_ms:>500`, and each names its `trace_id`.

Its variables:

| Variable | Value |
|---|---|
| `PORT` | `8650`, the port the domain routes to |
| `RAILWAY_DOCKERFILE_PATH` | `deploy/Dockerfile` |
| `RAILWAY_RUN_UID` | `0` |
| `TAPESTRY_BASE_URL` | The public domain, from which the GitHub callback `BASE_URL/signin/github` is made |
| `ANTHROPIC_API_KEY` | The Claude API key that background work draws facts with, for every mind on the server. Without it nothing is drawn. Billed to the key's owner. Entered in Railway's UI |
| `TAPESTRY_GITHUB_ALLOWED_IDS` | The ids of the GitHub accounts that may sign in, separated by commas. `https://api.github.com/users/LOGIN` shows an account's id. The server doesn't start without it. Front Desk's `GITHUB_ALLOWED_IDS` holds the same list |
| `TAPESTRY_GITHUB_CLIENT_ID`, `TAPESTRY_GITHUB_CLIENT_SECRET` | `${{shared.TAPESTRY_GITHUB_CLIENT_ID}}` and `${{shared.TAPESTRY_GITHUB_CLIENT_SECRET}}`, references to the project's shared variables |

| `TAPESTRY_MASTER_KEY` | Optional. What wraps the data key of every encrypted mind here. With it, new minds are encrypted. Entered in Railway's UI and sealed. See [Encrypted minds](#encrypted-minds) |
| `TAPESTRY_OLD_MASTER_KEY` | Only while the master key is being replaced: the one it replaces |

## The GitHub OAuth App

Signing in, to the viewer and to approve a key, goes through a GitHub **OAuth App** under willregelmann's GitHub →
Settings → Developer settings → OAuth Apps, with the Homepage URL set to `TAPESTRY_BASE_URL`, the
Authorization callback URL set to `TAPESTRY_BASE_URL/signin/github`, and device flow off. It asks for
no scopes. Its client id and secret are shared variables in the Railway project, entered in
Railway's UI so the secret never passes through a terminal.

## Moving a mind onto it

1. Register an SSH key with Railway once: `railway ssh keys add --key ~/.ssh/KEY.pub`.
   `railway ssh config --service tapestry --dry-run` prints the service's SSH user; a plain
   `ssh USER@ssh.railway.com 'COMMAND' < FILE` then runs a command in the container with a file on
   its stdin. The first connection needs `-o StrictHostKeyChecking=accept-new`.
2. Copy the mind with SQLite's backup, never the live file:
   `sqlite3 ~/.tapestry/minds/NAME.db ".backup /tmp/NAME.db"`. Send the copy to the container with
   `cat >` and compare its `sha256sum` with the local one. Without a master key it is served from where
   it is put, so send it to `/data/minds/NAME.db.partial` and only then move it to `/data/minds/NAME.db`.
   With one, send it to `/tmp/NAME.db`, which is not on the volume, so that no backup takes the plain copy.
3. The person signs in to the viewer once, which opens their account. Then, in the container:
   `tapestry server mind add NAME --account LOGIN --path FILE`. With a master key it serves an encrypted
   copy, in `/data/minds`, and says that FILE is still there: delete it.
4. On the machine, through the plugin's launcher:
   `tapestry connect https://tapestry-production-9877107a.up.railway.app` (with `--hermes` for
   Hermes), and approve it for the mind NAME on the page that opens. Hooks and the tool server read
   the connection on every call, so sessions already running move over too. The mind file left on
   the machine is a copy from the moment of the backup, and `tapestry disconnect` goes back to it.

## Encrypted minds

With a master key, each new mind's file is encrypted (SQLCipher, AES-256), with a data key of its own.
The data key is in `control.db`, wrapped by the master key. The master key is only in the service's
variables and wherever you keep your copy. Nothing changes until it is set.

### What it protects

| Who has | Can read |
|---|---|
| A mind's file, its write-ahead log, or a copy of either | Nothing it says. Its size and when it changed still show |
| The whole volume, or one of its backups | No mind that was encrypted when it was made. `control.db` itself isn't encrypted: accounts' GitHub logins, the names of minds and keys, and each account's history are there to read. So is what sits beside a mind in `<file>-state`: the names of topics sessions opened, and what failed |
| The volume or a backup, and the master key it was wrapped with | Everything |
| The running service, a shell in its container, or its variables | Everything. The server opens minds to use them, so whoever runs it can read them, and so could someone who broke into it |

A mind that isn't encrypted yet, and a file moved in by hand, are as readable as before. Facts are drawn by
sending conversations to Claude either way.

### What forgetting and destroying reach

- **One forgotten memory** goes from the live file at once. An older backup of that mind still holds it, and
  the mind's data key still opens that backup, so it is gone only when the last backup from before goes: up
  to 89 days with Railway's monthly schedule. Encryption doesn't change this.
- **A whole mind** is not beyond reach once its data key is deleted from the live `control.db`. A volume backup
  is of the whole volume, so it holds the mind's file **and** a `control.db` with the wrapped data key, and the
  master key opens both. On Railway, then, destroying a data key alone does **not** reach the volume's backups:
  they last until they go, the same as without encryption.
- **What does reach them** is replacing the master key as well, and destroying every copy of the old one. The
  wrapped keys in every older backup then open for nobody. It costs what it reaches: no backup of the volume
  from before then can be restored by itself. The other minds' files in it can still be opened with the
  data keys in the live `control.db`, or in a backup made since, because replacing the master key
  doesn't change data keys.
- `deploy/compose.yaml`'s nightly backup copies `control.db` beside the minds, since a mind's copy can't be
  opened without it, so the same holds there, for the 14 days it keeps them.

Tapestry has no command that destroys a mind yet. This is what one will and won't be able to promise.

### Turning it on

1. On your own machine, make the master key in a file, which is never printed:
   `tapestry server master-key make ~/tapestry-master-key`. It needs the `server` extra.
2. **Keep a copy where neither Railway nor its backups are**, such as a password manager. Without it no
   encrypted mind can be opened again, from the live volume or from any backup, by anyone.
3. Make a backup of the volume by hand, in its settings.
4. Set it from the file, so it is in no command line or shell history:
   `railway variable set TAPESTRY_MASTER_KEY --stdin --service tapestry < ~/tapestry-master-key`. Then seal it, in the
   variable's menu in the UI, so it can't be read back, and delete the file.
5. Deploy. The log says `New minds here are encrypted.` and how many older ones aren't. A key that can't be
   used, or that isn't the one the minds here are wrapped with, keeps the server from starting, and the log
   says which.
6. Encrypt the minds already there. Nothing may have them open, so the server can't be running: for one
   deploy, set the service's start command to
   `sh -c "tapestry server mind encrypt --all; exec tapestry server run --host 0.0.0.0 --port 8650"`.
   Each mind is copied, the copy is opened and compared with it, and only then does it take its place. Turns
   said meanwhile wait on their machines.
7. Read the log: a line for each mind says that it is now encrypted, or why it isn't, in which case it is
   served as it was. `tapestry server mind list` in the container says the same, and the approval page names any
   that aren't. Then take the start command away again. Left there, it does no harm.
8. Backups of the volume from before step 6, the one from step 3 among them, hold the minds unencrypted until
   they go. Once you've seen the minds work and have a backup from after, delete them to end that sooner. The disk
   blocks the plain files used aren't overwritten either; they are Railway's to reuse.

If it is cut off in the middle, no mind is lost. The one it was on is refused, saying so, until
`tapestry server mind encrypt --all` runs again and finishes it.

### Replacing the master key

1. Make a new one, and keep a copy, as in steps 1 and 2.
2. Set `TAPESTRY_OLD_MASTER_KEY` to the one in use and `TAPESTRY_MASTER_KEY` to the new one, and deploy. Both open minds.
   A sealed variable can't be read back, so the old one comes from your copy.
3. In the container: `tapestry server master-key rotate`. It wraps every data key again, all or none, and touches
   no mind's file. The server can be running.
4. Delete `TAPESTRY_OLD_MASTER_KEY` and deploy. A server that won't start now wasn't rotated: set it again.
5. Keep the old one for as long as you want to restore a backup of the volume made before step 3. Destroy it to put
   the data keys in those backups out of reach.

If a master key may have been seen by someone who may also have a copy of the volume, replacing it doesn't help
with that copy: the data keys in it are the ones still in use. Tapestry can't yet give a mind a new data key.

### Restoring

- **The volume, in place:** as before. Minds open with the master key that was in use when the backup was made.
- **One mind, on its own:** put its file back at the path `tapestry server mind list` names, with the server stopped and
  no `-wal` or `-shm` file left beside it. The live `control.db` still has its data key, even if the master key was
  replaced since.
- **Somewhere else:** the minds' files, the `control.db` kept with them and the master key are all needed. From
  `compose.yaml`'s backups, that is `control-DATE.db` put back as `control.db`, and each `m_…-DATE.db` at its path.
- **Without the master key** there is no way back. A backup of the volume from before the minds were encrypted is
  all that would still open.
