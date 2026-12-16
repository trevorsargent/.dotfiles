#!/usr/bin/python3 -IS
"""ci-watch: post failed GitHub Actions runs to the Infinitary Inbox.

ci-watch.timer runs it every 30 seconds. Each run reads the failed workflow
runs in one GitHub organization's repositories, through the gh CLI's login,
and posts the new ones worth hearing about, each once:

  - a run on a repository's default branch, whoever started it;
  - a run the gh account itself started or re-ran, on any branch, which covers
    every branch and pull request pushed with that login.

Runs other people started on their own branches are left out. A run where
nothing new failed prints nothing and posts nothing.

It only reads from GitHub. To stay well inside the API's rate limit it repeats
each question with the ETag of its last answer, which GitHub answers with 304
Not Modified and does not count, and it asks less often about repositories
nobody has pushed to lately:

  pushed within HOT_HOURS     every run
  pushed within WARM_DAYS     every WARM_MINUTES
  older                       every COLD_MINUTES

Settings live in $XDG_CONFIG_HOME/ci-watch/ci-watch.conf and are read on every
run. `ci-watch --check` prints what it reads now without posting or saving
anything.
"""

import concurrent.futures
import fcntl
import hashlib
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
import time
import zlib
from datetime import datetime

SOURCE = "ci-watch"
TICK = 30
API_HOST = "api.github.com"
# The two run conclusions it asks for. A job that hits its timeout fails its
# run with conclusion "failure"; "startup_failure" is a workflow file GitHub
# could not start, which a "failure" query never returns.
FAILED = ("failure", "startup_failure")
# Answers are newest-created first; ten is room for every failure created after
# a long run that is still going, between two reads of a busy repository.
PER_PAGE = 10
# One read of the repository list asks for this many, most recently pushed
# first: every repository read every run is among them.
RECENT_REPOS = 50
WORKERS = 8
REQUEST_TIMEOUT = 10
# The unit gives a run 25 seconds; reads not started by then wait for the next run.
READ_BUDGET = 15
SEEN_DAYS = 3
LINES_PER_NOTE = 10

DEFAULTS = {
    "ORG": "",
    "HOT_HOURS": "6",
    "WARM_DAYS": "14",
    "WARM_MINUTES": "2",
    "COLD_MINUTES": "30",
    "POST_WINDOW_HOURS": "12",
    "MIN_REMAINING": "500",
    "BLIND_MINUTES": "30",
    "REPOS_IGNORE": "",
}


class Settings:
    def __init__(self, values):
        merged = dict(DEFAULTS)
        merged.update(values)
        self.org = merged["ORG"]
        self.hot = float(merged["HOT_HOURS"]) * 3600
        self.warm = float(merged["WARM_DAYS"]) * 86400
        self.warm_every = float(merged["WARM_MINUTES"]) * 60
        self.cold_every = float(merged["COLD_MINUTES"]) * 60
        self.post_window = float(merged["POST_WINDOW_HOURS"]) * 3600
        self.min_remaining = int(merged["MIN_REMAINING"])
        self.blind_after = float(merged["BLIND_MINUTES"]) * 60
        self.repos_ignore = set(merged["REPOS_IGNORE"].split())


def parse_conf(text):
    values = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key in DEFAULTS:
            values[key] = value.strip().strip('"').strip("'")
    return values


def epoch(stamp):
    if not stamp:
        return 0.0
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


# --- which repositories to read, and how often


def period(pushed, now, settings):
    """How many runs apart a repository pushed at `pushed` is read."""
    age = now - pushed
    if age <= settings.hot:
        return 1
    every = settings.warm_every if age <= settings.warm else settings.cold_every
    return max(1, round(every / TICK))


def due_reads(repos, now, settings):
    """The (repository, conclusion) lists to read on the run at `now`.

    A repository read every n runs is read on the run whose number leaves the
    remainder its name hashes to, so slow repositories spread over the runs
    instead of all landing on one.
    """
    tick = int(now // TICK)
    reads = []
    for name in sorted(repos):
        repo = repos[name]
        if repo.get("archived") or name in settings.repos_ignore:
            continue
        every = period(repo.get("pushed", 0), now, settings)
        for conclusion in FAILED:
            if tick % every == zlib.crc32(f"{name} {conclusion}".encode()) % every:
                reads.append((name, conclusion))
    return reads


def runs_path(org, name, conclusion):
    return f"/repos/{org}/{name}/actions/runs?status={conclusion}&per_page={PER_PAGE}"


# --- which failed runs to post


def reason(run, default_branch, login):
    """Why a failed run is worth posting: "default", "ours" or None."""
    if run.get("conclusion") not in FAILED:
        return None
    # A pull request from a fork can come from a branch that is also called
    # main; only the repository's own default branch counts.
    own = (run.get("head_repository") or {}).get("full_name") == (run.get("repository") or {}).get(
        "full_name"
    )
    # Dependabot's own update jobs run on the default branch as event
    # "dynamic"; they are not the branch's CI.
    on_default = own and default_branch and run.get("head_branch") == default_branch
    if on_default and run.get("event") != "dynamic":
        return "default"
    starters = {(run.get("actor") or {}).get("login"), (run.get("triggering_actor") or {}).get("login")}
    if login and login in starters:
        return "ours"
    return None


def run_key(run):
    # A re-run keeps its run id and counts up run_attempt; a failed re-run is
    # a new failure.
    return f"{run['repository']['full_name']}#{run['id']}.{run.get('run_attempt') or 1}"


def new_failures(answers, repos, login, since, now, seen, settings):
    """The failed runs in `answers` not posted before, oldest first.

    answers is a list of (repository name, runs). A run counts once it ended
    after `since` (the first time ci-watch ran) and inside the post window.
    Each one found is added to `seen`, the posted runs, with `now`.
    """
    found = {}
    for name, runs in answers:
        branch = (repos.get(name) or {}).get("branch")
        for run in runs:
            why = reason(run, branch, login)
            if why is None:
                continue
            ended = epoch(run.get("updated_at"))
            if ended < since or now - ended > settings.post_window:
                continue
            key = run_key(run)
            if key in seen or key in found:
                continue
            found[key] = {"key": key, "reason": why, "run": run, "ended": ended}
    for key in found:
        seen[key] = now
    return sorted(found.values(), key=lambda f: (f["ended"], f["key"]))


def subject(run):
    message = ((run.get("head_commit") or {}).get("message") or "").strip()
    first = message.splitlines()[0] if message else ""
    return first if len(first) <= 80 else first[:77] + "..."


def failure_line(failures):
    """One line for the failed runs of one commit in one repository."""
    run = failures[0]["run"]
    repo = run["repository"]
    branch = run.get("head_branch") or "no branch"
    where = f"on {branch}" if failures[0]["reason"] == "default" else f"on branch {branch}"
    prs = sorted({p["number"] for f in failures for p in (f["run"].get("pull_requests") or [])})
    if prs:
        where += ", " + ", ".join(f"{repo['name']} PR #{n}" for n in prs)
    starter = (run.get("triggering_actor") or run.get("actor") or {}).get("login") or "someone"
    said = subject(run)
    head = f"{repo['full_name']} {where}, commit {run['head_sha'][:7]}"
    head += f' ("{said}")' if said else ""
    event = run.get("event") or "run"
    head += ", scheduled run" if event == "schedule" else f", {event} by {starter}"
    runs = []
    for f in failures:
        one = f["run"]
        attempt = one.get("run_attempt") or 1
        what = f"\"{one.get('name') or 'workflow'}\" run {one.get('run_number')}"
        if attempt > 1:
            what += f", attempt {attempt},"
        verb = "could not start" if one.get("conclusion") == "startup_failure" else "failed"
        runs.append(f"{what} {verb}: {one.get('html_url')}")
    return f"- {head}. " + "; ".join(runs)


def compose_notes(failures, login):
    """Inbox notes for new failures: one line per commit, LINES_PER_NOTE lines a note."""
    groups = {}
    for f in failures:
        run = f["run"]
        groups.setdefault((run["repository"]["full_name"], run["head_sha"]), []).append(f)
    lines = [(failure_line(group), [f["key"] for f in group]) for group in groups.values()]
    notes = []
    for start in range(0, len(lines), LINES_PER_NOTE):
        chunk = lines[start : start + LINES_PER_NOTE]
        keys = sorted(k for _, ks in chunk for k in ks)
        count = len(keys)
        head = "New failed GitHub Actions run:" if count == 1 else f"New failed GitHub Actions runs ({count}):"
        tail = (
            "ci-watch posts each failed run once: runs on a repository's default branch, "
            f"and runs started by {login}, the gh account it reads with."
        )
        words = "\n".join([head] + [line for line, _ in chunk] + [tail])
        notes.append({"id": request_id(keys), "words": words, "keys": keys})
    return notes


def request_id(keys):
    # The same runs give the same id, so a retry after an uncertain post
    # records the event once (the inbox keeps request ids).
    digest = hashlib.sha256("\n".join(keys).encode()).hexdigest()
    return f"{SOURCE}:{digest[:24]}"


# --- reading GitHub


class Trouble(Exception):
    """GitHub could not be read this run; the words say why."""


class Paused(Exception):
    """GitHub's rate limit for `resource` (core or graphql) asks to wait until `until`."""

    def __init__(self, resource, until, words):
        super().__init__(words)
        self.resource = resource
        self.until = until


class GitHub:
    """Read-only GitHub REST and GraphQL over kept-alive connections, one per thread."""

    def __init__(self, token, connect=None):
        self.token = token
        self.connect = connect or (
            lambda: http.client.HTTPSConnection(
                API_HOST, timeout=REQUEST_TIMEOUT, context=ssl.create_default_context()
            )
        )
        self.local = threading.local()
        self.connections = []
        self.lock = threading.Lock()
        self.limits = {}

    def close(self):
        for conn in self.connections:
            conn.close()

    def _connection(self, fresh=False):
        conn = getattr(self.local, "conn", None)
        if conn is None or fresh:
            if conn is not None:
                conn.close()
            conn = self.connect()
            self.local.conn = conn
            with self.lock:
                self.connections.append(conn)
        return conn

    def request(self, method, path, body=None, etag=None):
        """Answers (status, etag, parsed body or None)."""
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": SOURCE,
        }
        if etag:
            headers["If-None-Match"] = etag
        if body is not None:
            headers["Content-Type"] = "application/json"
        for attempt in (1, 2):
            conn = self._connection(fresh=attempt == 2)
            try:
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                break
            except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError) as error:
                # A kept-alive connection the server has closed fails on its
                # next use; one fresh connection tells that from an outage.
                if attempt == 2:
                    self.local.conn = None
                    raise Trouble(f"cannot reach {API_HOST}: {error}") from error
            except (http.client.HTTPException, OSError) as error:
                self.local.conn = None
                raise Trouble(f"cannot reach {API_HOST}: {error}") from error
        resource = resp.getheader("X-RateLimit-Resource") or ("graphql" if path == "/graphql" else "core")
        remaining = resp.getheader("X-RateLimit-Remaining")
        if remaining is not None:
            with self.lock:
                self.limits[resource] = (int(remaining), float(resp.getheader("X-RateLimit-Reset") or 0))
        status = resp.status
        if status in (403, 429) and (remaining == "0" or resp.getheader("Retry-After")):
            wait = float(resp.getheader("Retry-After") or 0)
            reset = float(resp.getheader("X-RateLimit-Reset") or 0)
            until = max(time.time() + max(wait, 60), reset)
            raise Paused(resource, until, f"GitHub's rate limit answered {status} for {path}")
        if status == 401:
            raise Trouble("GitHub refused the gh login (401); `gh auth status` says more")
        if status >= 500 or status in (403, 429):
            raise Trouble(f"GitHub answered {status} for {path}")
        if status in (304, 404, 410):
            return status, resp.getheader("ETag") or etag, None
        if status != 200:
            raise Trouble(f"GitHub answered {status} for {path}")
        try:
            parsed = json.loads(data)
        except ValueError as error:
            raise Trouble(f"unreadable answer for {path}") from error
        return status, resp.getheader("ETag"), parsed

    def graphql(self, query, variables):
        _, _, answer = self.request("POST", "/graphql", body=json.dumps({"query": query, "variables": variables}))
        if not answer or answer.get("errors") or not answer.get("data"):
            first = ((answer or {}).get("errors") or [{}])[0].get("message", "no data")
            raise Trouble(f"GitHub GraphQL answered: {first}")
        return answer["data"]


REPOS_QUERY = """
query($org: String!, $first: Int!, $after: String) {
  viewer { login }
  organization(login: $org) {
    repositories(first: $first, after: $after, orderBy: {field: PUSHED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes { name pushedAt isArchived isDisabled defaultBranchRef { name } }
    }
  }
}
"""


def read_repos(github, org, everything):
    """(login, {name: repo}) for the most recently pushed repositories, or all of them."""
    repos, after, login = {}, None, None
    while True:
        data = github.graphql(
            REPOS_QUERY, {"org": org, "first": 100 if everything else RECENT_REPOS, "after": after}
        )
        login = data["viewer"]["login"]
        if not data.get("organization"):
            raise Trouble(f"GitHub has no organization {org} for {login}")
        listing = data["organization"]["repositories"]
        for node in listing["nodes"]:
            repos[node["name"]] = {
                "pushed": epoch(node.get("pushedAt")),
                "branch": (node.get("defaultBranchRef") or {}).get("name"),
                "archived": bool(node.get("isArchived") or node.get("isDisabled")),
            }
        if not everything or not listing["pageInfo"]["hasNextPage"]:
            return login, repos
        after = listing["pageInfo"]["endCursor"]


def read_runs(github, org, reads, etags, deadline):
    """Read each due list, repeating the last ETag. Answers (answers, troubles, pause)."""
    answers, troubles, pause = [], [], None

    def one(read):
        if time.monotonic() > deadline:
            return read, "late", None
        path = runs_path(org, *read)
        try:
            status, etag, body = github.request("GET", path, etag=etags.get(path))
        except (Trouble, Paused) as error:
            return read, "error", error
        if etag:
            etags[path] = etag
        return read, status, body

    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        for (name, _), status, body in pool.map(one, reads):
            if status == "error":
                if isinstance(body, Paused):
                    pause = body
                else:
                    troubles.append(str(body))
            elif status == 200:
                answers.append((name, body.get("workflow_runs") or []))
    return answers, troubles, pause


def gh_token(run=subprocess.run):
    gh = shutil.which("gh") or "/usr/bin/gh"
    try:
        done = run([gh, "auth", "token", "--hostname", "github.com"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Trouble(f"cannot run gh: {error}") from error
    token = done.stdout.strip()
    if done.returncode != 0 or not token:
        first = (done.stderr or "").strip().splitlines()
        raise Trouble(f"gh has no usable login: {first[0] if first else f'exit {done.returncode}'}")
    return token


# --- one run


def step(now, settings, state, poll, open_github, post, deadline):
    """One timer run after the files are read.

    state is kept on disk (since, seen, pending); poll is kept in memory
    (repositories, ETags, rate-limit pauses, trouble). Both are changed in
    place. open_github answers a GitHub or raises Trouble. Answers whether
    state changed.
    """
    changed = False
    pauses = poll.setdefault("pauses", {})
    for resource in [r for r, until in pauses.items() if until <= now]:
        del pauses[resource]
    # While the core limit is paused nothing is read, so nothing is known
    # about trouble either: the posts still go out.
    if "core" not in pauses:
        troubles = []
        try:
            github = open_github()
        except Trouble as error:
            github = None
            troubles.append(str(error))
        if github is not None:
            try:
                changed |= read_github(now, settings, state, poll, github, deadline, troubles)
            finally:
                github.close()
        changed |= note_trouble(now, settings, state, poll, troubles)
    changed |= send_pending(state, poll, post)
    for key in [k for k, at in state["seen"].items() if now - at > SEEN_DAYS * 86400]:
        del state["seen"][key]
        changed = True
    return changed


def read_github(now, settings, state, poll, github, deadline, troubles):
    """Refresh the repository list, read the due run lists and queue notes for new failures."""
    pauses = poll["pauses"]
    if "graphql" not in pauses:
        everything = now - poll.get("full_at", 0) >= settings.cold_every or not poll.get("repos")
        try:
            login, repos = read_repos(github, settings.org, everything)
            poll["login"] = login
            if everything:
                poll["repos"], poll["full_at"] = repos, now
            else:
                poll.setdefault("repos", {}).update(repos)
        except Paused as pause:
            pause_for(poll, pause)
        except Trouble as error:
            troubles.append(str(error))
    changed = False
    if poll.get("repos"):
        reads = due_reads(poll["repos"], now, settings)
        etags = poll.setdefault("etags", {})
        answers, read_troubles, pause = read_runs(github, settings.org, reads, etags, deadline)
        troubles += read_troubles
        if pause is not None:
            pause_for(poll, pause)
        found = new_failures(
            answers, poll["repos"], poll.get("login"), state["since"], now, state["seen"], settings
        )
        if found:
            state["pending"] += [dict(note, at=now) for note in compose_notes(found, poll.get("login"))]
            changed = True
    for resource, (left, reset) in github.limits.items():
        if left < settings.min_remaining and resource not in pauses:
            words = f"{left} GitHub {resource} requests left this hour, under MIN_REMAINING"
            pause_for(poll, Paused(resource, reset, words))
    return changed


def pause_for(poll, pause):
    poll["pauses"][pause.resource] = pause.until
    log(
        WARNING,
        f"ci-watch: {pause}; reading GitHub {pause.resource} again at "
        f"{time.strftime('%H:%M:%S', time.localtime(pause.until))}",
    )


def note_trouble(now, settings, state, poll, troubles):
    """Log trouble when it starts or changes, and post once when it lasts past BLIND_MINUTES."""
    current = poll.get("trouble")
    if not troubles:
        if current:
            log(NOTICE, "ci-watch: reading GitHub works again")
            del poll["trouble"]
        return False
    words = troubles[0] + (f" (and {len(troubles) - 1} more)" if len(troubles) > 1 else "")
    if not current:
        current = poll["trouble"] = {"since": now, "words": None, "posted": False}
    if current["words"] != words:
        log(WARNING, f"ci-watch: {words}")
        current["words"] = words
    if current["posted"] or now - current["since"] < settings.blind_after:
        return False
    current["posted"] = True
    minutes = round((now - current["since"]) / 60)
    state["pending"].append(
        {
            "id": f"{SOURCE}:blind:{int(current['since'])}",
            "words": (
                f"ci-watch has not been able to read GitHub Actions runs in {settings.org} "
                f"for {minutes} minutes: {words}. Failed runs are not reported until it can; "
                "`ci-watch --check` and `journalctl --user -u ci-watch.service` say more."
            ),
            "keys": [],
            "at": now,
        }
    )
    return True


def send_pending(state, poll, post):
    changed = False
    while state["pending"]:
        note = state["pending"][0]
        receipt, error = post(note["words"], note["id"])
        if receipt is None:
            words = f"could not post to the Infinitary Inbox, trying again next run: {error}"
            if poll.get("post_trouble") != words:
                log(WARNING, f"ci-watch: {words}")
                poll["post_trouble"] = words
            return changed
        poll.pop("post_trouble", None)
        state["pending"].pop(0)
        changed = True
        log(NOTICE, f"ci-watch: posted event {receipt.get('event')}: {note['words']}")
        if receipt.get("listening") == 0:
            log(
                WARNING,
                "ci-watch: the inbox recorded it, but no turned-on Automation rule listens, "
                "so it woke nobody",
            )
    return changed


def post_note(command, words, rid, run=subprocess.run):
    """Post through `infinitary-axi note`; answers (receipt, None) or (None, error words)."""
    try:
        done = run(
            [command, "note", "--json", "--source", SOURCE, "--request-id", rid, words],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, str(error)
    if done.returncode != 0:
        first = (done.stdout or done.stderr or "").strip().splitlines()
        return None, f"exit {done.returncode}: {first[0] if first else 'no output'}"
    try:
        return json.loads(done.stdout), None
    except ValueError:
        return None, f"unreadable answer: {done.stdout.strip()[:200]}"


def log(level, words):
    # Under systemd a <N> prefix sets the journal priority; LogLevelMax=notice
    # in the unit drops anything below notice.
    prefix = f"<{level}>" if os.environ.get("JOURNAL_STREAM") else ""
    print(f"{prefix}{words}", file=sys.stderr, flush=True)


NOTICE, WARNING, ERROR = 5, 4, 3


def load_json(path, fallback):
    try:
        with open(path) as handle:
            return json.load(handle)
    except FileNotFoundError:
        return fallback
    except (OSError, ValueError) as error:
        log(WARNING, f"ci-watch: starting {path} afresh: {error}")
        return fallback


def save_json(path, value):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    temp = f"{path}.{os.getpid()}.tmp"
    with open(temp, "w") as handle:
        json.dump(value, handle)
    os.replace(temp, path)


def paths():
    home = os.path.expanduser("~")
    config = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    state = os.environ.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    state_dir = os.path.join(state, "ci-watch")
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    # ETags and the repository list change every run, so they live in the
    # runtime folder (memory, no disk write); the posted runs change rarely
    # and must survive a restart, or a restart would post them again.
    runtime_dir = os.path.join(runtime, "ci-watch") if runtime else state_dir
    return {
        "conf": os.environ.get("CI_WATCH_CONFIG") or os.path.join(config, "ci-watch", "ci-watch.conf"),
        "state": os.path.join(state_dir, "state.json"),
        "poll": os.path.join(runtime_dir, "poll.json"),
        "lock": os.path.join(runtime_dir, "lock"),
    }


def read_settings(conf_path):
    try:
        with open(conf_path) as handle:
            settings = Settings(parse_conf(handle.read()))
    except FileNotFoundError:
        settings = Settings({})
    if not settings.org:
        raise Trouble(f"ORG is not set in {conf_path}; set it to the GitHub organization to read")
    return settings


def load_state(path, now):
    state = load_json(path, None)
    if not isinstance(state, dict) or "since" not in state:
        # The first run: runs that ended before it are history, not news.
        return {"since": now, "seen": {}, "pending": []}, True
    state.setdefault("seen", {})
    state.setdefault("pending", [])
    return state, False


def axi_command():
    return shutil.which("infinitary-axi") or "/usr/bin/infinitary-axi"


def check(where):
    """Print what a run would read and post now; posts and saves nothing."""
    settings = read_settings(where["conf"])
    now = time.time()
    state, _ = load_state(where["state"], now)
    print(f"settings: {where['conf']}")
    print(
        f"  org {settings.org}; every run: repositories pushed within {settings.hot / 3600:g} h; "
        f"every {settings.warm_every / 60:g} min: within {settings.warm / 86400:g} days; "
        f"every {settings.cold_every / 60:g} min: the rest"
    )
    github = GitHub(gh_token())
    try:
        login, repos = read_repos(github, settings.org, True)
        live = {n: r for n, r in repos.items() if not r["archived"] and n not in settings.repos_ignore}
        hot = sorted(n for n, r in live.items() if period(r["pushed"], now, settings) == 1)
        warm = [n for n, r in live.items() if now - r["pushed"] <= settings.warm and n not in hot]
        per_hour = sum(len(FAILED) * 3600 / (period(r["pushed"], now, settings) * TICK) for r in live.values())
        print(f"reading as {login}: {len(repos)} repositories, {len(live)} watched")
        print(f"  every run ({len(hot)}): {' '.join(hot) or 'none'}")
        print(f"  every {settings.warm_every / 60:g} min: {len(warm)}; every {settings.cold_every / 60:g} min: {len(live) - len(hot) - len(warm)}")
        print(f"  about {per_hour:.0f} reads an hour; a 304 answer does not count against the rate limit")
        answers, troubles, _ = read_runs(
            github, settings.org, [(n, c) for n in hot for c in FAILED], {}, time.monotonic() + 60
        )
        for words in troubles:
            print(f"  trouble: {words}")
        print(f"failed runs in the last {settings.post_window / 3600:g} h on watched-every-run repositories:")
        shown = 0
        for name, runs in answers:
            for run in runs:
                why = reason(run, repos[name]["branch"], login)
                ended = epoch(run.get("updated_at"))
                if why is None or now - ended > settings.post_window:
                    continue
                key = run_key(run)
                if key in state["seen"]:
                    mark = "posted"
                elif ended < state["since"]:
                    mark = "ended before ci-watch first ran"
                else:
                    mark = "new: the next run posts it"
                print(f"  {failure_line([{'run': run, 'reason': why}])[2:]} [{mark}]")
                shown += 1
        print("  none" if not shown else f"  {shown} shown")
        for resource in ("core", "graphql"):
            left, reset = github.limits.get(resource, (None, 0))
            if left is not None:
                print(f"rate limit {resource}: {left} left until {time.strftime('%H:%M', time.localtime(reset))}")
        print(f"waiting to post: {len(state['pending'])}")
    finally:
        github.close()
    return 0


def main(argv):
    where = paths()
    if argv[1:] == ["--check"]:
        try:
            return check(where)
        except (Trouble, Paused) as error:
            print(f"ci-watch: {error}", file=sys.stderr)
            return 1
    if argv[1:]:
        print("usage: ci-watch [--check]", file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(where["lock"]), mode=0o700, exist_ok=True)
    with open(where["lock"], "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # another run is still going and does this run's work
        now = time.time()
        deadline = time.monotonic() + READ_BUDGET
        try:
            settings = read_settings(where["conf"])
        except Trouble as error:
            log(ERROR, f"ci-watch: {error}")
            return 1
        state, fresh = load_state(where["state"], now)
        poll = load_json(where["poll"], {})
        if not isinstance(poll, dict):
            poll = {}
        command = axi_command()
        changed = step(
            now,
            settings,
            state,
            poll,
            lambda: GitHub(gh_token()),
            lambda words, rid: post_note(command, words, rid),
            deadline,
        )
        # The posted runs go to disk before the ETags that hide them: a run
        # killed between the two reads the same answers again next time and
        # finds them posted, rather than never reading them.
        if changed or fresh:
            save_json(where["state"], state)
        save_json(where["poll"], poll)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
