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
  mind's state beside its file (`tapestry.state`). Railway mounts a volume owned by root, so the service
  runs as root (`RAILWAY_RUN_UID=0`).
- The deploy health check is `/v1/health`, set on the service rather than in a file.
- Backups are Railway's scheduled backups of the volume, set in the volume's settings in the UI.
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
   `sqlite3 ~/.tapestry/minds/NAME.db ".backup /tmp/NAME.db"`. Send the copy to
   `/data/minds/NAME.db.partial` with `cat >`, compare its `sha256sum` with the local one, and only
   then move it to `/data/minds/NAME.db`.
3. The person signs in to the viewer once, which opens their account. Then, in the container:
   `tapestry server mind add NAME --account LOGIN --path /data/minds/NAME.db`.
4. On the machine, through the plugin's launcher:
   `tapestry connect https://tapestry-production-9877107a.up.railway.app` (with `--hermes` for
   Hermes), and approve it for the mind NAME on the page that opens. Hooks and the tool server read
   the connection on every call, so sessions already running move over too. The mind file left on
   the machine is a copy from the moment of the backup, and `tapestry disconnect` goes back to it.
