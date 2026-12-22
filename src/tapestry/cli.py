"""The tapestry command.

    tapestry setup                     download and verify the embedding model
    tapestry hook                      handle one Claude Code hook (JSON on stdin)
    tapestry mcp                       run the MCP server on stdio
    tapestry ingest TRANSCRIPT         add a Claude Code transcript to its session's episode
    tapestry send                      send what this machine holds for its memory server
    tapestry recall QUERY [--cwd DIR]  recall from the command line
    tapestry view [--mind DB] [--detach]  look at your mind in the browser, on its server when it is on one,
                                       or at a mind on this machine, without changing it
    tapestry import-mnemonic SRC DST   one-way import from mnemonic's store
    tapestry jobs [--mind DB]          run the background jobs once
                  [--when-quiet]       or each time a conversation in progress goes quiet, until none is
    tapestry draw-with claude|claude-api|none  choose the model that draws facts
    tapestry connect URL [--name NAME]  reach a mind on a Tapestry server, once you approve this machine
    tapestry disconnect                give up this machine's key, and use the mind on this machine again
    tapestry server run [--port N]     serve minds, sign-in and the viewer (server account | mind | key ...)
    tapestry server mind encrypt --all  encrypt minds a server holds that aren't yet (server master-key make | rotate)
    tapestry sample [--mind DB] [-n N] [--report]  rate recent highlights: relevant, in context, used, still true?
    tapestry read FILE... --topic T [--base URL] [--mind DB] | --gone ADDRESS...
                                       have Markdown files read into a topic, or say a source is gone
    tapestry redraw (CONVERSATION... | --all) [--mind DB] [--yes]
                                       take back what was drawn from conversations, to draw them again
    tapestry knodule list | publish TOPIC FILE --publisher NAME [--follows FILE] | mount FILE [--topic T]
                     | remove NAME   [--mind DB] [--yes]   share a topic as a knodule, or mount one
    tapestry knodule build NAME SOURCE... --out FILE --publisher NAME [--description TEXT] [--base URL] [--quiz]
                                       build a knodule from Markdown files, in a mind kept for it
    tapestry knodule quiz FILE --sources SOURCE... [--base URL] [--questions N]
                                       quiz a knodule on its sources, beside the same agent with no memory
"""

from __future__ import annotations

import argparse
import glob
import os
import sys

from tapestry import draw
from tapestry.claude import ClaudeApi


def _hold_runtime() -> None:
    """Hold a shared lock on the launcher's runtime this process runs from, named by
    TAPESTRY_RUNTIME_LOCK, for as long as the process lives. The launcher deletes an old runtime only
    once it can lock it alone, and the variable passes to every process this one starts."""
    if path := os.environ.get("TAPESTRY_RUNTIME_LOCK"):
        import fcntl
        fcntl.flock(os.open(path, os.O_RDONLY | os.O_CREAT, 0o644), fcntl.LOCK_SH)


def main(argv: list[str] | None = None) -> int:
    _hold_runtime()
    ap = argparse.ArgumentParser(prog="tapestry", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup")
    sub.add_parser("hook")
    sub.add_parser("mcp")
    jb = sub.add_parser("jobs")
    jb.add_argument("--mind", default="", help="a mind other than this Claude Code's, e.g. Hermes'")
    jb.add_argument("--when-quiet", action="store_true",
                    help="wait for the conversations in progress to go quiet, and run then")
    jw = sub.add_parser("draw-with")
    jw.add_argument("which", choices=draw.CHOICES)
    ing = sub.add_parser("ingest")
    ing.add_argument("transcript")
    ing.add_argument("--cwd", default="")
    ing.add_argument("--session", default="")
    ing.add_argument("--end", action="store_true", help="end the session's episode once it is recorded")
    sub.add_parser("send", help="send what this machine holds for its memory server")
    rec = sub.add_parser("recall")
    rec.add_argument("query")
    rec.add_argument("--cwd", default=".")
    rec.add_argument("-k", type=int, default=5)
    vw = sub.add_parser("view")
    vw.add_argument("--mind", default="", help="a mind other than this Claude Code's, e.g. Hermes'")
    vw.add_argument("--port", type=int, default=0)
    vw.add_argument("--no-browser", action="store_true", help="print the address without opening it")
    vw.add_argument("--detach", action="store_true",
                    help="serve in the background, stopping once unused for --idle seconds")
    vw.add_argument("--idle", type=float, default=0, help=argparse.SUPPRESS)
    rf = sub.add_parser("read", help="have Markdown files read into a topic, or say a source is gone")
    rf.add_argument("what", nargs="+", help="the files to read, or with --gone the addresses of sources that are gone")
    rf.add_argument("--topic", default="", help="the topic they are read for, which must exist")
    rf.add_argument("--base", default="", help="where the files are found: each one's address is BASE/its path"
                                               " as given, rather than where it is on this machine")
    rf.add_argument("--gone", action="store_true", help="these sources are gone: what only they said is withdrawn")
    rf.add_argument("--mind", default="", help="a mind other than this Claude Code's, e.g. Hermes'")
    rd = sub.add_parser("redraw")
    rd.add_argument("conversations", nargs="*", help="the session ids of the conversations")
    rd.add_argument("--all", action="store_true", help="every kept conversation anything was drawn from")
    rd.add_argument("--mind", default="", help="a mind other than this Claude Code's, e.g. Hermes'")
    rd.add_argument("--yes", action="store_true", help="don't ask before taking anything back")
    cn = sub.add_parser("connect", help="reach this machine's mind on a Tapestry server")
    cn.add_argument("url")
    cn.add_argument("--name", default="", help="what the key is called, e.g. 'Ash (Hermes) on the pi';"
                                               " default: the agent, by the directory it runs with, and this machine's name")
    cn.add_argument("--no-browser", action="store_true", help="print the approval page's address, to open on"
                    " any machine, and read back the address that browser ends at")
    cn.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    cn.add_argument("--hermes", nargs="?", const="", default=None, metavar="HERMES_HOME",
                    help="connect Hermes' Tapestry instead of Claude Code's (default $HERMES_HOME or ~/.hermes)")
    dc = sub.add_parser("disconnect", help="give up this machine's key, and use the mind on this machine again")
    dc.add_argument("--hermes", nargs="?", const="", default=None, metavar="HERMES_HOME")
    sv = sub.add_parser("server", help="serve minds to other machines")
    sv.add_argument("--home", default="", help="where the server keeps its minds and keys")
    svs = sv.add_subparsers(dest="action", required=True)
    run = svs.add_parser("run")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8650)
    svs.add_parser("account", help="the accounts here: one for each GitHub account that signed in")
    ma = svs.add_parser("mind")
    ma.add_argument("verb", choices=["add", "list", "encrypt"])
    ma.add_argument("name", nargs="?")
    ma.add_argument("--account", default="", help="the GitHub login of the account it belongs to")
    ma.add_argument("--path", default="", help="an existing mind file to bring in, instead of a new one")
    ma.add_argument("--all", action="store_true", help="encrypt every mind here that isn't yet")
    mk = svs.add_parser("master-key", help="what wraps the encryption key of every mind here")
    mk.add_argument("verb", choices=["make", "rotate"])
    mk.add_argument("file", nargs="?", help="where a new master key goes, outside the server's home")
    ka = svs.add_parser("key", help="list or revoke keys; a key is made only by its person approving it")
    ka.add_argument("verb", choices=["list", "revoke"])
    ka.add_argument("id", nargs="?", help="the key to revoke")
    sm = sub.add_parser("sample", help="rate a few recent highlights: relevant, in context, used, and still true?")
    sm.add_argument("--mind", default="", help="a mind other than this Claude Code's, e.g. Hermes'")
    sm.add_argument("-n", type=int, default=10, help="how many highlights to rate")
    sm.add_argument("--days", type=float, default=7.0, help="how far back to look, and to report")
    sm.add_argument("--report", action="store_true", help="only report precision so far")
    kn = sub.add_parser("knodule", help="build or publish a knodule, quiz one, or mount, update or remove one")
    kn.add_argument("verb", choices=["list", "publish", "mount", "remove", "build", "quiz"])
    kn.add_argument("what", nargs="*", help="publish: TOPIC FILE; mount: FILE; remove: NAME; "
                                            "build: NAME SOURCE...; quiz: FILE")
    kn.add_argument("--out", default="", help="build: where to write the knodule; the version there is the one it follows")
    kn.add_argument("--description", default=None, help="build: what the knodule holds, which says what is "
                                                         "worth keeping from its sources; needed the first time")
    kn.add_argument("--base", default="", help="build and quiz: each source's address is BASE/its path as given")
    kn.add_argument("--sources", nargs="*", default=[], help="quiz: the Markdown files the knodule was built from")
    kn.add_argument("--quiz", action="store_true", help="build: quiz the knodule once it is published")
    kn.add_argument("--questions", type=int, default=30, help="quiz: about how many questions to ask, and at least one per source")
    kn.add_argument("--no-closed-book", action="store_true", help="quiz: don't ask the agent without memory too")
    kn.add_argument("--answerer", default="sonnet", help="quiz: the model that answers")
    kn.add_argument("--judge", default="sonnet", help="quiz: the model that writes the questions and grades")
    kn.add_argument("--workers", type=int, default=4, help="build and quiz: how many at once")
    kn.add_argument("--publisher", default="", help="publish: who it says published it")
    kn.add_argument("--name", default="", help="publish: its name, if not the topic's")
    kn.add_argument("--follows", default="", help="publish: the file of the version this one follows")
    kn.add_argument("--topic", default="", help="mount: the topic to mount it in, if not its own name")
    kn.add_argument("--mind", default="", help="a mind other than this Claude Code's, e.g. Hermes'")
    kn.add_argument("--yes", action="store_true", help="don't ask first")
    imp = sub.add_parser("import-mnemonic")
    imp.add_argument("args", nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)

    if args.cmd == "setup":
        from tapestry import embed
        print(f"model ready in {embed.fetch_model()}")
        from tapestry.hosts import claude_code as cc
        cc.open_mind().close()
        print(f"mind ready at {cc.mind_path()}")
        how = ("/plugin configure tapestry@tapestry, then choose" if os.environ.get("CLAUDE_PLUGIN_DATA")
               else "tapestry draw-with")
        print("\nTapestry draws lasting facts from your conversations in the background, with a model you "
              "choose. Until you choose, nothing is sent anywhere.\n"
              + "\n".join(f"  {how} {c}: {draw.DISCLOSURE[c]}" for c in draw.CHOICES))
        return 0
    if args.cmd == "hook":
        from tapestry.hosts import claude_code as cc
        out = cc.run_hook(sys.stdin.read())
        if out:
            print(out)
        return 0
    if args.cmd == "mcp":
        from tapestry.mcp_server import serve
        serve()
        return 0
    if args.cmd == "draw-with":
        from tapestry.hosts import claude_code as cc
        if srv := cc.server():
            print(f"tapestry draw-with: this machine's mind is on {srv['url']}, where background work runs with the "
                  "model whoever runs that server chose. Nothing was changed.", file=sys.stderr)
            return 1
        if why := draw.unavailable(args.which):
            print(f"tapestry draw-with: {args.which} can't run here: {why}. Nothing was changed.", file=sys.stderr)
            return 1
        print(draw.choose(cc.home(), args.which))
        if setting := cc.chosen_in_settings():
            print(f"Note: the plugin's own setting ({setting}) takes precedence "
                  "where it is set. Change it with /plugin configure tapestry@tapestry.")
        return 0
    if args.cmd == "jobs":
        import datetime as dt
        from pathlib import Path
        from tapestry import jobs
        from tapestry.hosts import claude_code as cc
        if args.mind:
            from tapestry import embed
            from tapestry.mind import Mind
            from tapestry.state import State
            state = State(args.mind)
            open_mind = lambda: Mind(args.mind, encode=embed.Encoder(), model_tag=embed.MODEL_TAG)
        else:
            state, open_mind = cc.state(), cc.open_mind
        say = lambda out: print(f"{dt.datetime.now().isoformat(timespec='seconds')} {out}", flush=True)
        if args.when_quiet:
            jobs.when_quiet(Path(args.mind or cc.mind_path()), open_mind, _draws_for(args.mind), say=say)
        else:
            say(jobs.run(state, open_mind, _draws_for(args.mind)))
        return 0
    if args.cmd == "ingest":
        import datetime as dt
        from tapestry.hosts import claude_code as cc
        try:
            new = cc.ingest(args.transcript, args.cwd or None, args.session or None, end=args.end)
        except Exception as e:
            cc.ledger().add(f"recording {args.transcript} failed ({type(e).__name__}: {e})")
            raise
        print(f"{dt.datetime.now().isoformat(timespec='seconds')} {args.transcript}: {new} new turns")
        return 0
    if args.cmd == "recall":
        import json
        from contextlib import closing
        from tapestry.hosts import claude_code as cc
        with closing(cc.reached()) as mind:
            out = json.loads(mind.tool(cc.where(args.cwd, None), "tapestry_recall",
                                       {"query": args.query, "limit": args.k}))
        if "error" in out:
            print(f"tapestry recall: {out['error']}", file=sys.stderr)
            return 1
        print(out["memories"] or "(nothing related found)")
        return 0
    if args.cmd == "send":
        from tapestry.hosts import claude_code as cc
        cc.reached(in_background=True).send()
        return 0
    if args.cmd == "redraw":
        return _redraw(args)
    if args.cmd == "read":
        return _read(args)
    if args.cmd == "view" and not args.mind:
        from tapestry.hosts import claude_code as cc
        if srv := cc.server():
            return _view_on_server(srv, browse=not args.no_browser)
    if args.cmd == "view" and args.detach:
        return _detach(args)
    if args.cmd == "view":
        import webbrowser
        from pathlib import Path
        from tapestry import embed, viewer
        from tapestry.hosts import claude_code as cc
        from tapestry.mind import Mind, Unreadable
        from tapestry.state import State
        path = Path(args.mind) if args.mind else cc.mind_path()
        try:
            mind = Mind.reading(path, encode=viewer.LazyEncoder(embed.Encoder), model_tag=embed.MODEL_TAG)
        except Unreadable as e:
            print(f"tapestry view: {e}", file=sys.stderr)
            return 1
        notices = viewer.notices(State(path), _draws_for(args.mind))
        server = viewer.serve(viewer.Viewer(mind, notices=notices, name=path.stem), port=args.port)
        print(f"Viewing {path} (read-only) at\n  {server.url}", flush=True)
        if args.idle:
            # Started by --detach, which has what it needs: nothing more is said, to anyone.
            sys.stdout = sys.stderr = open(os.devnull, "w")
            viewer.stop_when_unused(server, args.idle)
        else:
            print("Ctrl-C to stop.", flush=True)
        if not args.no_browser:
            webbrowser.open(server.url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            mind.close()
        return 0
    if args.cmd in ("connect", "disconnect"):
        from tapestry import remote
        from pathlib import Path
        from tapestry.hosts import claude_code as cc
        if args.hermes is None:
            host, runs_with, home = "Claude Code", cc.config_dir(), cc.home()
        else:
            runs_with = Path(args.hermes or os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser().absolute()
            host, home = "Hermes", runs_with / "tapestry"
        shown = f"~/{runs_with.relative_to(Path.home())}" if runs_with.is_relative_to(Path.home()) else runs_with
        agent = f"{host} ({shown})"
        if args.cmd == "disconnect":
            if (srv := remote.configured(home)) is None:
                print("Not connected to a server; nothing changed.")
                return 0
            stands = None
            try:
                remote.disconnect(home)
            except remote.Unreachable as e:
                stands = e
            print(f"Disconnected: {agent} will use the mind kept on this machine.")
            if held := remote.Outbox(home / "outbox.jsonl").waiting():
                print(f"{held} turns held for the server weren't sent. Connect to the same mind again to send them.")
            if stands:
                print(f"This machine's key still stands on {srv['url']}, unless you have already revoked it: {stands}."
                      f" To revoke it, sign in at {srv['url']} and revoke it there.", file=sys.stderr)
                return 1
            return 0
        import socket
        import webbrowser
        name = args.name or f"{agent} on {socket.gethostname().split('.')[0]}"
        quiet = (lambda text: None) if args.quiet else print
        try:
            who = remote.connect(home, args.url, name, said=quiet, pasted=sys.stdin if args.no_browser else None,
                                 browse=(lambda url: None) if args.no_browser else webbrowser.open)
        except remote.Unreachable as e:
            print(f"Not connected: {e}", file=sys.stderr)
            return 1
        quiet(f"Connected: {agent} will reach the mind {who['mind']!r} on {args.url}, "
              f"as {who['name']} (key {who['id']}, {'reads and writes' if who['access'] == 'write' else 'reads only'}).")
        if args.hermes is not None:
            print("Restart the Hermes gateway for it to take effect.")
        return 0
    if args.cmd == "server":
        return _server(args)
    if args.cmd == "sample":
        from pathlib import Path
        from tapestry import sample
        from tapestry.hosts import claude_code as cc
        from tapestry.mind import Mind
        from tapestry.state import State
        path = Path(args.mind) if args.mind else cc.mind_path()
        log = State(path).samples
        if not args.report:
            mind = Mind.reading(path, encode=lambda texts: None, model_tag="unused")
            try:
                items = sample.pick(mind, args.n, days=args.days)
            finally:
                mind.close()
            if not items:
                print(f"No highlights were recalled in the last {args.days:g} days.")
            else:
                sample.rate(items, input, log)
        print(sample.report(log, days=args.days))
        return 0
    if args.cmd == "knodule":
        return {"build": _knodule_build, "quiz": _knodule_quiz}.get(args.verb, _knodule)(args)
    if args.cmd == "import-mnemonic":
        from tapestry.importers import mnemonic
        return mnemonic.main(args.args)
    return 2


DETACHED_IDLE = 30 * 60


def _server(args) -> int:
    from pathlib import Path
    from tapestry import server
    home = Path(args.home or os.environ.get("TAPESTRY_SERVER_HOME") or Path.home() / ".tapestry-server")
    if args.action == "master-key" and args.verb == "make":
        return _make_master_key(args.file, home)
    try:
        master = server.master_key(home)
    except RuntimeError as e:
        print(f"{e}.", file=sys.stderr)
        return 1
    reg = server.Registry(home, master)
    if args.action == "master-key":
        return _rotate(reg)
    if args.action == "mind" and args.verb == "encrypt":
        return _encrypt(reg, args)
    if args.action == "account":
        for a in reg.accounts():
            print(f"{a['login']}\tgithub {a['github_id']}\t{len(reg.minds(a['id']))} minds")
        return 0
    if args.action == "mind" and args.verb == "list":
        logins = {a["id"]: a["login"] for a in reg.accounts()}
        for m in reg.minds():
            print(f"{logins[m['account_id']]}/{m['name']}\t{m['id']}\t{m['path']}"
                  f"\t{'encrypted' if m['encrypted'] else 'not encrypted'}")
        return 0
    if args.action == "key" and args.verb == "list":
        logins = {a["id"]: a["login"] for a in reg.accounts()}
        for k in reg.keys():
            print(f"{k['id']}\t{logins[k['account_id']]}/{k['mind']}\t{k['name']}\t{k['access']}"
                  f"\t{'revoked' if k['revoked_at'] else 'live'}")
        return 0
    if args.action == "key" and args.verb == "revoke":
        k = reg.revoke(args.id or "")
        print(f"Revoked {k['id']} ({k['name']}). What it wrote stays in {k['mind']!r}.")
        return 0
    if args.action == "mind":
        if not args.account:
            print("Name the account, by the GitHub login it signed in with: --account LOGIN", file=sys.stderr)
            return 2
        try:
            account = reg.account_called(args.account)
        except LookupError as e:
            print(f"{e.args[0]}.", file=sys.stderr)
            return 1
        if not args.name:
            print("Name the mind: tapestry server mind add NAME --account LOGIN [--path FILE]", file=sys.stderr)
            return 2
        try:
            m = reg.add_mind(account["id"], args.name, args.path or None)
        except (ValueError, RuntimeError, OSError) as e:
            print(f"{e}.", file=sys.stderr)
            return 1
        print(f"Serving {account['login']}'s mind {m['name']!r} ({m['id']}) from {m['path']}"
              f", {'encrypted' if m['encrypted'] else 'not encrypted'}")
        if args.path and m["encrypted"]:
            print(f"The file it came from is still at {args.path}, not encrypted. Delete it once you've seen the mind here.")
        return 0
    import asyncio
    import logging
    from tapestry import app, signin
    lines = logging.StreamHandler(sys.stdout)
    lines.setFormatter(app.JsonLines())
    logging.basicConfig(level=logging.INFO, handlers=[lines])
    env = {k: os.environ.get(f"TAPESTRY_{k}", "") for k in (
        "BASE_URL", "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET", "GITHUB_ALLOWED_IDS")}
    if not all(env.values()):
        print("Nobody could sign in or approve a key: set " + ", ".join(f"TAPESTRY_{k}" for k, v in env.items() if not v),
              file=sys.stderr)
        return 1
    try:
        allowed = {int(id) for id in env["GITHUB_ALLOWED_IDS"].split(",")}
    except ValueError:
        print("TAPESTRY_GITHUB_ALLOWED_IDS is the numeric ids of the GitHub accounts that may sign in, separated by "
              "commas. https://api.github.com/users/LOGIN shows an account's id.", file=sys.stderr)
        return 1
    why = draw.unavailable("claude-api")
    try:
        served = server.Server(home, drawer=None if why else draw.Drawer(ClaudeApi()), master=master)
    except RuntimeError as e:
        print(f"Not serving: {e}.", file=sys.stderr)
        return 1
    plain = sum(not m["encrypted"] for m in reg.minds())
    print("Minds here aren't encrypted: no master key is set." if master is None else
          "New minds here are encrypted." + (f" {plain} older ones aren't yet: stop this server and run "
                                             "`tapestry server mind encrypt --all`." if plain else ""), flush=True)
    print("Drawing facts for every mind here with Claude, through the Claude API." if not why else
          f"Drawing no facts: {why}.", flush=True)
    traced = app.export_traces()
    print(f"Sending traces to {traced}." if traced else "Sending no traces: OTEL_EXPORTER_OTLP_ENDPOINT is unset.",
          flush=True)
    web = app.create_app(served, env["BASE_URL"], signin.GitHubApp(env["GITHUB_CLIENT_ID"], env["GITHUB_CLIENT_SECRET"]),
                         allowed)
    print(f"Serving {len(reg.minds())} minds for {len(reg.accounts())} accounts from {home}"
          f" on http://{args.host}:{args.port}, as {env['BASE_URL']}", flush=True)
    try:
        asyncio.run(app.listen(web, args.host, args.port).serve())
    except KeyboardInterrupt:
        pass
    finally:
        served.close()
    return 0


def _make_master_key(file: str | None, home) -> int:
    from pathlib import Path
    from tapestry import at_rest
    if not file:
        print("Name a new file for it: tapestry server master-key make FILE", file=sys.stderr)
        return 2
    try:
        at_rest.make_master_key(Path(file).expanduser(), home)
    except (RuntimeError, OSError) as e:
        print(f"No master key was made: {e}.", file=sys.stderr)
        return 1
    print(f"A new master key is in {file}, and nowhere else. Keep a copy apart from the server and its backups:\n"
          "without it, no mind encrypted under it can ever be opened again.")
    return 0


def _rotate(reg) -> int:
    if reg.master is None or not reg.master.replacing:
        print("Set the new master key as TAPESTRY_MASTER_KEY and the one it replaces as TAPESTRY_OLD_MASTER_KEY "
              "(or the files that hold them, with _FILE). Nothing was changed.", file=sys.stderr)
        return 2
    try:
        n = reg.rewrap()
    except RuntimeError as e:
        print(f"Nothing was changed: {e}.", file=sys.stderr)
        return 1
    print(f"The keys of {n} minds are wrapped by the new master key alone. Unset TAPESTRY_OLD_MASTER_KEY.\n"
          "Backups of control.db made before now still need the old one.")
    return 0


def _encrypt(reg, args) -> int:
    """Encrypt the files of minds that aren't, one at a time, and say what became of each."""
    from pathlib import Path
    if not (args.all or args.name and args.account):
        print("Name a mind, or all of them: tapestry server mind encrypt NAME --account LOGIN | --all", file=sys.stderr)
        return 2
    try:
        minds = reg.minds() if args.all else [reg.mind(reg.account_called(args.account)["id"], args.name)]
    except LookupError as e:
        print(f"{e.args[0]}.", file=sys.stderr)
        return 1
    failed = 0
    for m in minds:
        try:
            done = reg.encrypt(m["id"])
        except Exception as e:
            failed += 1
            print(f"{m['id']} {m['name']!r} was not encrypted: {e}.", file=sys.stderr)
            continue
        print(f"{m['id']} {m['name']!r} {'is now encrypted, and its unencrypted file is gone' if done else 'was already encrypted'}")
        for old in sorted(Path(m["path"]).parent.glob(f"{glob.escape(Path(m['path']).name)}.v*.bak")):
            print(f"  An older copy of it is still beside it, and may not be encrypted: {old}")
    return 1 if failed else 0


def _view_on_server(srv: dict, *, browse: bool) -> int:
    """Open the viewer of the server this machine's mind is on, at that mind. A mind left on this
    machine is never shown in its place (docs/interfaces/VIEWER.md)."""
    import webbrowser
    from urllib.parse import urlencode
    if "why" in srv:
        print(f"Your mind is on {srv['url']}, but {srv['why']}.")
        return 1
    mind = srv.get("mind")
    url = f"{srv['url']}/{'?' + urlencode({'mind': mind}) if mind else ''}"
    print(f"Your mind{f' {mind!r}' if mind else ''} is on a Tapestry server. View it at\n  {url}\n"
          "It asks you to sign in with the GitHub account that owns the mind.")
    if browse:
        webbrowser.open(url)
    return 0


def _detach(args) -> int:
    """Start the viewer in its own process and say where it is, or why it couldn't start."""
    import subprocess
    import webbrowser
    cmd = [sys.executable, "-m", "tapestry.cli", "view", "--no-browser", "--idle", str(args.idle or DETACHED_IDLE),
           "--port", str(args.port), *(["--mind", args.mind] if args.mind else [])]
    child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=True)
    said = []
    for line in child.stdout:
        said.append(line.rstrip())
        if line.strip().startswith("http://"):
            break
    url = next((x.strip() for x in said if x.strip().startswith("http://")), None)
    if url is None:
        child.wait()
        print((child.stderr.read().strip() or "\n".join(said) or "the viewer stopped without saying why")
              .removeprefix("tapestry view: "))
        return 1
    child.stdout.close()
    child.stderr.close()
    print(f"{said[0]}\n  {url}\nIt stops by itself after {int((args.idle or DETACHED_IDLE) // 60)} minutes unused.")
    if not args.no_browser:
        webbrowser.open(url)
    return 0


def _knodule(args) -> int:
    """Publish, mount or remove a knodule (docs/interfaces/COMMANDS.md, docs/capabilities/SHARE.md).
    Each says what it would do and asks before doing it."""
    from tapestry import share
    from tapestry.knodule import Invalid, Knodule
    need = {"list": 0, "publish": 2, "mount": 1, "remove": 1}[args.verb]
    if len(args.what) != need:
        print(f"tapestry knodule {args.verb}: expected {need} argument(s)", file=sys.stderr)
        return 2
    ask = lambda q: args.yes or input(f"{q} [y/N] ").strip().lower() in ("y", "yes")
    mind = _mind_at(args)[1]()
    try:
        if args.verb == "list":
            for k in share.mounted(mind) or []:
                print(f"{k['name']} v{k['version']} in {k['topic']}: {k['memories']} memories, published by "
                      f"{k['publisher']} (as it says). {k['description']}")
            if not share.mounted(mind):
                print("No knodules are mounted.")
            return 0
        if args.verb == "publish":
            topic, out = args.what
            k, left_out = share.publishing(mind, topic, publisher=args.publisher, name=args.name or None,
                                           follows=Knodule.load(args.follows) if args.follows else None)
            print(f"{k.name} v{k.version}, published by {k.publisher}: {k.description}")
            print(f"Every memory that would go ({len(k.memories)}), including any also filed in other topics:")
            for m in k.memories:
                print(f"  - {m['content']}")
            if left_out:
                print(f"{left_out} memories mounted from other knodules are left out.")
            if not ask(f"Publish these to {out}?"):
                print("Nothing was published.")
                return 0
            k.dump(out)
            print(f"Published to {out}.")
            return 0
        if args.verb == "mount":
            k = Knodule.load(args.what[0])
            plan = share.mounting(mind, k, topic=args.topic or None)
            if plan.nothing:
                print(f"{k.name} v{k.version} is mounted already; nothing changed.")
                return 0
            print(f"{k.name} v{k.version} in {plan.topic}, published by {k.publisher} (as it says; not verified):"
                  f" {k.description}")
            print(f"{len(plan.new)} memories would be added, "
                  f"{len(plan.repeated) + len(plan.adopted) + len(plan.said_again)} confirmed and "
                  f"{len(plan.replaced)} replaced" + (f"; {plan.skipped} you forgot stay forgotten" if plan.skipped else "")
                  + (f"; {len(plan.kept)} it no longer holds stay as your own" if plan.kept else "") + ".")
            if plan.withdrawn:
                print("It no longer holds these, which nothing else supports, so they would be withdrawn:")
                for m in plan.withdrawn:
                    print(f"  - {mind.content(m)}")
            if not ask("Mount it?"):
                print("Nothing was mounted.")
                return 0
            share.mount(mind, k, plan, by="owner")
            print(f"Mounted {k.name} v{k.version} in {plan.topic}.")
            return 0
        plan = share.removing(mind, args.what[0])
        print(f"Removing {plan.name} from {plan.topic} would forget {len(plan.forgotten)} memories nothing else"
              f" supports, and keep {len(plan.kept)} you have your own evidence for. Forgetting can't be undone.")
        for m in plan.forgotten:
            print(f"  - {mind.content(m)}")
        if not ask("Remove it?"):
            print("Nothing was removed.")
            return 0
        share.remove(mind, plan)
        print(f"Removed {plan.name}.")
        return 0
    except (Invalid, KeyError, ValueError) as e:
        print(f"tapestry knodule {args.verb}: {e.args[0] if e.args else e}; nothing was changed", file=sys.stderr)
        return 1
    finally:
        mind.close()


def _sources(files: list[str], base: str) -> list:
    """These Markdown files as sources, each known by BASE/its path, or where it is on this machine.
    Raises SystemExit, having said why, when one can't be read."""
    from pathlib import Path
    from tapestry import sources
    from tapestry.build import Source
    found = []
    for f in files:
        address = f"{base.rstrip('/')}/{Path(f).as_posix().removeprefix('./')}" if base else Path(f).resolve().as_uri()
        try:
            found.append(Source.markdown(Path(f), address))
        except (OSError, UnicodeDecodeError, sources.Unreadable) as e:
            print(f"tapestry knodule: {f} can't be read ({e}); nothing was changed", file=sys.stderr)
            raise SystemExit(1)
    return found


def _build_home():
    from tapestry.hosts import claude_code as cc
    return cc.home() / "build"


def _knodule_build(args) -> int:
    """Build a knodule from sources in a mind kept for it alone (docs/interfaces/COMMANDS.md), and
    quiz it after, when asked."""
    from pathlib import Path
    from tapestry import build, embed
    from tapestry.mind import Mind
    if len(args.what) < 2 or not args.out or not args.publisher:
        print("tapestry knodule build: give NAME SOURCE..., --out and --publisher", file=sys.stderr)
        return 2
    name, files = args.what[0], args.what[1:]
    found = _sources(files, args.base)
    path = Path(args.mind) if args.mind else _build_home() / f"{name}.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    open_mind = lambda: Mind(path, encode=embed.Encoder(), model_tag=embed.MODEL_TAG)
    try:
        from tapestry.hosts import claude_code as cc
        drawer = cc.drawer()
    except draw.Unavailable as e:
        print(f"tapestry knodule build: {e}; nothing was read", file=sys.stderr)
        return 1
    if drawer is None:
        print("tapestry knodule build: no model is chosen to draw with; choose one with `tapestry draw-with claude`."
              " Nothing was read.", file=sys.stderr)
        return 1
    mind = open_mind()
    try:
        done = build.read(mind, name, found, args.description)
    except ValueError as e:
        print(f"tapestry knodule build: {e}; nothing was read", file=sys.stderr)
        return 1
    finally:
        mind.close()
    print(f"{len(done.read)} sources to draw, {done.unchanged} unchanged"
          + "".join(f"; {a} is gone, so {n} memories only it said are withdrawn" for a, n in done.gone.items()) + ".")
    try:
        totals = build.draw(open_mind, drawer, workers=args.workers, said=print)
    except RuntimeError as e:
        print(f"tapestry knodule build: {e}. Nothing was published.", file=sys.stderr)
        return 1
    if totals.get("sources"):
        print("Drawn: " + ", ".join(f"{k} {round(v, 4)}" for k, v in totals.items()))
    out = Path(args.out)
    mind = open_mind()
    try:
        k, _ = build.publishing(mind, name, publisher=args.publisher, out=out)
    finally:
        mind.close()
    print(f"{k.name} v{k.version}, published by {k.publisher}: {k.description}")
    print(f"Every memory that would go ({len(k.memories)}):")
    for m in k.memories:
        print(f"  - {m['content']}")
    if not (args.yes or input(f"Publish these to {out}? [y/N] ").strip().lower() in ("y", "yes")):
        print("Nothing was published.")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    k.dump(out)
    print(f"Published {k.name} v{k.version} to {out}.")
    return _quiz(k, found, args) if args.quiz else 0


def _knodule_quiz(args) -> int:
    """Quiz a knodule on the sources it was built from (docs/capabilities/QUIZ.md)."""
    from tapestry.knodule import Invalid, Knodule
    if len(args.what) != 1 or not args.sources:
        print("tapestry knodule quiz: give FILE and --sources", file=sys.stderr)
        return 2
    try:
        k = Knodule.load(args.what[0])
    except Invalid as e:
        print(f"tapestry knodule quiz: {e}", file=sys.stderr)
        return 1
    return _quiz(k, _sources(args.sources, args.base), args)


def _quiz(k, found, args) -> int:
    import json
    import time
    from tapestry import quiz
    from tapestry.claude import ClaudeCode
    judge = ClaudeCode(args.judge, effort="medium")
    qs = quiz.questions(found, k.description, args.questions, judge, _build_home() / f"{k.name}.questions.json")
    closed = not args.no_closed_book
    print(f"Quizzing {k.name} v{k.version} on {len(qs)} questions from {len(found)} sources"
          + (", and closed-book" if closed else "") + ".")
    result = quiz.run(k, qs, answerer=args.answerer, judge=judge, closed=closed, workers=args.workers, said=print)
    c = result.count("knodule")
    print(f"\nWith the knodule: {c['correct']} correct, {c['wrong']} wrong, {c['none']} no answer"
          + (f", {c['errors']} errors" if c["errors"] else "") + f", of {len(qs)}.")
    if closed:
        b = result.count("closed")
        print(f"Closed-book: {b['correct']} correct, {b['wrong']} wrong, {b['none']} no answer"
              + (f", {b['errors']} errors" if b["errors"] else "") + f". The knodule added {result.added()}.")
    misses = [r for r in result.rows if r["knodule"] != "correct"]
    for r in misses:
        why = ("an error" if r["knodule"].startswith("error") else
               "not in the knodule" if r.get("held") is False else
               "in the knodule, not recalled" if r.get("held") is True else f"not known whether held ({r.get('held')})")
        print(f"\n[{r['knodule'].split(':')[0]}, {why}] {r['question']}\n  expected: {r['answer']}\n  from: {r['source']}"
              + (f"\n  replied: {r['reply'][:300]}" if r.get("reply") else "")
              + (f"\n  {r['knodule']}" if r["knodule"].startswith("error") else ""))
    log = _build_home() / f"{k.name}.quizzes.jsonl"
    with open(log, "a") as fh:
        fh.write(json.dumps({"at": time.time(), "knodule": k.name, "version": k.version, "answerer": args.answerer,
                             "judge": args.judge, "rows": result.rows}, ensure_ascii=False) + "\n")
    print(f"\nA sample of {len(qs)} questions, not proof. Every reply is in {log}.")
    return 0


def _read(args) -> int:
    """Have sources the owner chose read into a topic, or say that sources are gone
    (docs/interfaces/COMMANDS.md). Every file is read before anything is recorded, so one that
    can't be read leaves the mind as it was. What they say is drawn by the background job."""
    from pathlib import Path
    from tapestry import episode, sources
    if args.gone == bool(args.topic):
        print("tapestry read: give --topic for files to read, or --gone for sources that are gone", file=sys.stderr)
        return 2
    pages = []
    if not args.gone:
        for f in args.what:
            try:
                text = Path(f).read_text(encoding="utf-8")
                page = sources.markdown(text, Path(f).name)
            except (OSError, UnicodeDecodeError, sources.Unreadable) as e:
                print(f"tapestry read: {f} can't be read ({e}); nothing was read", file=sys.stderr)
                return 1
            address = (f"{args.base.rstrip('/')}/{Path(f).as_posix().removeprefix('./')}" if args.base
                       else Path(f).resolve().as_uri())
            pages.append((address, page))
    state, open_mind = _mind_at(args)
    with state.alone():
        mind = open_mind()
        try:
            if args.gone:
                for address in args.what:
                    gone = mind.source_says(address, [])
                    print(f"{address} is gone: {len(gone)} memories only it said are no longer current.")
                return 0
            if args.topic not in {t["name"] for t in mind.topics()}:
                print(f"tapestry read: no topic {args.topic!r}; nothing was read", file=sys.stderr)
                return 1
            for address, page in pages:
                episode.Episode.read(mind, None, address=address, title=page["title"], topic=args.topic,
                                     passages=page["sections"])
                print(f"{address}: {page['title']}, {len(page['sections'])} passages, waiting to be drawn.")
        finally:
            mind.close()
    return 0


def _draws_for(mind: str):
    """What gives the model that draws for the mind in this file, or this Claude Code's when none
    is named: for that one the plugin's settings count, for any other only the choice made on this
    machine."""
    from pathlib import Path
    from tapestry.hosts import claude_code as cc
    if Path(mind or cc.mind_path()).resolve() == cc.mind_path().resolve():
        return cc.drawer
    return lambda: draw.drawer(draw.choice(cc.home()))


def _mind_at(args):
    """What is kept beside an owner command's mind, and how to open it: --mind, or the Claude Code
    user's. These commands act on a mind file, so when the user's mind is on a server they refuse
    rather than change the copy left on this machine."""
    from tapestry import embed
    from tapestry.hosts import claude_code as cc
    from tapestry.mind import Mind
    from tapestry.state import State
    if args.mind:
        state = State(args.mind)
        open_mind = lambda: Mind(args.mind, encode=embed.Encoder(), model_tag=embed.MODEL_TAG)
    elif srv := cc.server():
        print(f"tapestry {args.cmd}: this machine's mind is on {srv['url']}, and this command only acts on a mind"
              " file, so nothing was changed. Run it with --mind where the mind's file is.", file=sys.stderr)
        raise SystemExit(1)
    else:
        state, open_mind = cc.state(), cc.open_mind
    return state, open_mind


def _redraw(args) -> int:
    """Take back what was drawn from conversations so the background draws them again
    (docs/interfaces/COMMANDS.md). Waits for any background run to finish, so it never takes
    back a conversation halfway through being drawn, and asks before taking anything."""
    if bool(args.conversations) == args.all:
        print("tapestry redraw: name the conversations, or say --all", file=sys.stderr)
        return 2
    state, open_mind = _mind_at(args)
    with state.alone():
        mind = open_mind()
        try:
            chosen = mind.drawn_conversations() if args.all else args.conversations
            if not chosen:
                print("Nothing has been drawn from any conversation that is still kept.")
                return 0
            try:
                plan = mind.redrawing(chosen)
            except (KeyError, ValueError) as e:
                print(f"tapestry redraw: {e.args[0]}; nothing was taken back", file=sys.stderr)
                return 1
            print(f"{len(plan.episodes)} conversation(s) would wait to be drawn again. "
                  f"{len(plan.taken)} memories drawn from them would go"
                  + (f", {len(plan.restored)} they had replaced would be current again" if plan.restored else "")
                  + (f", and {plan.confirmations} confirmations they gave other memories would go"
                     if plan.confirmations else "")
                  + ". Their words stay, and nothing you or the agent noted is touched.")
            if not args.yes and input("Take these back? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Nothing was taken back.")
                return 0
            mind.redraw(plan.episodes)
            print("Taken back. They will be drawn again by the background work, with the model chosen for drawing.")
            return 0
        finally:
            mind.close()


if __name__ == "__main__":
    sys.exit(main())
