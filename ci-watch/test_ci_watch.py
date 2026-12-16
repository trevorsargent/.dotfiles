"""Tests for ci-watch.

Intent, from the ask: be told about GitHub Actions failures, but "only the ones
you care about" rather than every run failure, as close to immediately as
possible, with 30 seconds acceptable. The ones cared about are failed runs on a
repository's main branch and on the branches and pull requests pushed with the
gh login; each is posted once, GitHub is only read, and reading stays inside
its rate limit.

Run objects are trimmed from real Actions API answers (testdata/runs.json), and
the repository list is a real GraphQL answer (testdata/repos.json). Repository
names, other people's logins, commit hashes and commit subjects that point at a
project are replaced with placeholders, since this repository names none.
Response headers are copied from real answers.

Run: python3 -m unittest -v test_ci_watch.py
"""

import copy
import importlib.util
import json
import os
import tempfile
import unittest
from datetime import datetime
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ci_watch", os.path.join(HERE, "ci_watch.py"))
cw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cw)
cw.log = lambda level, words: None

with open(os.path.join(HERE, "testdata", "runs.json")) as handle:
    RUNS = json.load(handle)
with open(os.path.join(HERE, "testdata", "repos.json")) as handle:
    REPOS_ANSWER = json.load(handle)

LOGIN = "example-user"
ORG = "example-org"
SETTINGS = cw.Settings({"ORG": ORG})
SERVICE_MAIN = "repo-11-49831433369"  # push to main by the release bot
SERVICE_OURS = "repo-11-49728564040"  # our pull request branch
SERVICE_RERUN = "repo-11-49652424182"  # our pull request branch, attempt 2
UI_KIT_PR = "repo-14-49854874525"  # our branch with repo-14 PR #13
THEIR_PR = "repo-12-43497068601"  # a Dependabot branch re-run by a example-teammate
FORK_PR = "repo-04-46804825598"  # a pull request from a fork
DEPENDABOT_JOB = "repo-03-41933600445"  # Dependabot's update job on master
RECEIPT = {"event": "ev-1", "recorded": True, "listening": 1}


def at(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def run(name, **changes):
    one = copy.deepcopy(RUNS[name])
    one.update(changes)
    return one


def repos():
    return cw.read_repos(Answering(), ORG, True)[1]


class Answering:
    """Stands in for GitHub: answers the repository list and each run list like
    GitHub does, 304 when the ETag sent is the list's current one, and
    records every request."""

    def __init__(self, lists=None, limits=None):
        self.lists = lists or {}
        self.requests = []
        self.limits = dict(limits or {})

    def set_list(self, repo, conclusion, runs):
        body = {"total_count": len(runs), "workflow_runs": runs}
        etag = f'W/"{len(self.requests)}-{repo}-{len(runs)}"'
        self.lists[cw.runs_path(ORG, repo, conclusion)] = (etag, body)

    def request(self, method, path, body=None, etag=None):
        self.requests.append((method, path, etag))
        if path not in self.lists:
            return 200, '"empty"', {"total_count": 0, "workflow_runs": []}
        current, answer = self.lists[path]
        if etag == current:
            return 304, current, None
        return 200, current, answer

    def graphql(self, query, variables):
        self.requests.append(("POST", "/graphql", None))
        return REPOS_ANSWER["data"]

    def close(self):
        pass


class Inbox:
    def __init__(self):
        self.posts = []
        self.closed = False

    def __call__(self, words, rid):
        self.posts.append((words, rid))
        if self.closed:
            return None, "exit 1: error: Infinitary is not open, so infinitary-axi cannot reach it"
        return dict(RECEIPT), None


def fresh_state(since):
    return {"since": since, "seen": {}, "pending": []}


def tick(now, state, poll, github, inbox, settings=SETTINGS):
    return cw.step(now, settings, state, poll, lambda: github, inbox, float("inf"))


class WhichFailuresArePosted(unittest.TestCase):
    """Only the failures the ask cares about: main, and branches pushed with the gh login."""

    def test_a_failure_on_main_is_posted_whoever_pushed(self):
        self.assertEqual(cw.reason(run(SERVICE_MAIN), "main", LOGIN), "default")

    def test_a_failure_on_a_branch_pushed_with_the_gh_login_is_posted(self):
        self.assertEqual(cw.reason(run(SERVICE_OURS), "main", LOGIN), "ours")

    def test_a_failure_on_someone_elses_branch_is_not_posted(self):
        self.assertIsNone(cw.reason(run(THEIR_PR), "main", LOGIN))

    def test_a_fork_pull_request_from_its_own_main_is_not_main(self):
        # Forks often open pull requests from their own main branch; the run's
        # head_branch then reads main though the repository's main is untouched.
        self.assertIsNone(cw.reason(run(FORK_PR, head_branch="main"), "main", LOGIN))

    def test_dependabots_update_job_on_the_default_branch_is_not_posted(self):
        self.assertIsNone(cw.reason(run(DEPENDABOT_JOB), "master", LOGIN))

    def test_the_default_branch_counts_when_it_is_not_called_main(self):
        self.assertEqual(cw.reason(run(SERVICE_MAIN, head_branch="dev"), "dev", LOGIN), "default")


class EachFailurePostsOnce(unittest.TestCase):
    def setUp(self):
        self.github = Answering()
        self.github.set_list("repo-11", "failure", [run(SERVICE_MAIN), run(SERVICE_OURS), run(THEIR_PR)])
        self.inbox = Inbox()
        self.now = at(RUNS[SERVICE_MAIN]["updated_at"]) + 20
        self.state = fresh_state(at(RUNS[SERVICE_OURS]["updated_at"]) - 60)
        self.poll = {}

    def test_a_new_failure_posts_one_note_naming_each_run(self):
        tick(self.now, self.state, self.poll, self.github, self.inbox)
        self.assertEqual(len(self.inbox.posts), 1)
        words, rid = self.inbox.posts[0]
        self.assertIn("/repo-11/actions/runs/49831433369", words)
        self.assertIn("/repo-11/actions/runs/49728564040", words)
        self.assertNotIn("43497068601", words)
        self.assertEqual(self.state["pending"], [])

    def test_the_next_runs_post_nothing_more(self):
        tick(self.now, self.state, self.poll, self.github, self.inbox)
        for later in (30, 60, 90):
            tick(self.now + later, self.state, self.poll, self.github, self.inbox)
        self.assertEqual(len(self.inbox.posts), 1)

    def test_the_posted_runs_survive_a_restart(self):
        tick(self.now, self.state, self.poll, self.github, self.inbox)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "state", "state.json")
            cw.save_json(path, self.state)
            state, fresh = cw.load_state(path, self.now + 30)
        self.assertFalse(fresh)
        # A restart also loses the in-memory ETags, so every list is read whole.
        tick(self.now + 30, state, {}, self.github, self.inbox)
        self.assertEqual(len(self.inbox.posts), 1)

    def test_a_failed_rerun_posts_again(self):
        first = run(SERVICE_RERUN, run_attempt=1, updated_at=RUNS[SERVICE_RERUN]["created_at"])
        state = fresh_state(at(first["updated_at"]) - 60)
        self.github.set_list("repo-11", "failure", [first])
        tick(at(first["updated_at"]) + 20, state, self.poll, self.github, self.inbox)
        self.github.set_list("repo-11", "failure", [run(SERVICE_RERUN)])
        tick(at(RUNS[SERVICE_RERUN]["updated_at"]) + 20, state, self.poll, self.github, self.inbox)
        self.assertEqual(len(self.inbox.posts), 2)
        self.assertIn("attempt 2", self.inbox.posts[1][0])

    def test_failures_that_ended_before_the_first_run_are_not_posted(self):
        state = fresh_state(self.now)
        tick(self.now + 30, state, self.poll, self.github, self.inbox)
        self.assertEqual(self.inbox.posts, [])

    def test_failures_older_than_the_post_window_are_not_posted(self):
        # Off for a day: the failures that ended more than 12 hours ago stay unposted.
        later = at(RUNS[SERVICE_OURS]["updated_at"]) + 12 * 3600 + 60
        tick(later, self.state, self.poll, self.github, self.inbox)
        self.assertEqual(len(self.inbox.posts), 1)
        self.assertIn("49831433369", self.inbox.posts[0][0])
        self.assertNotIn("49728564040", self.inbox.posts[0][0])

    def test_a_post_that_fails_is_tried_again_with_the_same_request_id(self):
        self.inbox.closed = True
        tick(self.now, self.state, self.poll, self.github, self.inbox)
        tick(self.now + 30, self.state, self.poll, self.github, self.inbox)
        self.inbox.closed = False
        tick(self.now + 60, self.state, self.poll, self.github, self.inbox)
        ids = [rid for _, rid in self.inbox.posts]
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(self.state["pending"], [])


class TheNoteSaysWhatFailed(unittest.TestCase):
    def test_it_names_repository_branch_pull_request_workflow_and_link(self):
        failure = {"key": "k", "reason": "ours", "run": run(UI_KIT_PR), "ended": 0}
        words = cw.compose_notes([failure], LOGIN)[0]["words"]
        self.assertEqual(
            words.splitlines()[1],
            "- example-org/repo-14 on branch feat/parity, repo-14 PR #13, commit d863902 "
            '("build(web): refresh the example lock file"), '
            'pull_request by example-user. "CI" run 151 failed: '
            "https://github.com/example-org/repo-14/actions/runs/49854874525",
        )

    def test_a_workflow_that_could_not_start_says_so(self):
        # No public repository has a startup failure to copy; this is the main
        # push above with the conclusion GitHub gives a workflow file it cannot start.
        failure = {"key": "k", "reason": "default", "run": run(SERVICE_MAIN, conclusion="startup_failure"), "ended": 0}
        words = cw.compose_notes([failure], LOGIN)[0]["words"]
        self.assertIn('"Quality gates" run 489 could not start', words)

    def test_the_same_runs_give_the_same_request_id(self):
        self.assertEqual(cw.request_id(["a#1.1", "b#2.1"]), cw.request_id(["a#1.1", "b#2.1"]))
        self.assertNotEqual(cw.request_id(["a#1.1"]), cw.request_id(["a#1.2"]))


class ReadingStaysInsideTheRateLimit(unittest.TestCase):
    def test_recently_pushed_repositories_are_read_every_run_and_the_rest_less_often(self):
        now = REPOS_ANSWER["captured_at"]
        listed = repos()
        counts = {}
        for n in range(60):
            for name, _ in cw.due_reads(listed, now + n * cw.TICK, SETTINGS):
                counts[name] = counts.get(name, 0) + 1
        # Pushed 30 minutes before the capture: every run, both conclusions.
        self.assertEqual(counts["repo-14"], 120)
        # Pushed 16 hours before: every 2 minutes, 4 runs apart.
        self.assertEqual(counts["repo-04"], 30)
        # Last pushed in November: every 30 minutes.
        self.assertEqual(counts["repo-08"], 2)

    def test_archived_and_ignored_repositories_are_not_read(self):
        listed = repos()
        listed["repo-08"]["archived"] = True
        settings = cw.Settings({"ORG": ORG, "REPOS_IGNORE": "repo-14", "COLD_MINUTES": "0.5"})
        names = {name for name, _ in cw.due_reads(listed, REPOS_ANSWER["captured_at"], settings)}
        self.assertNotIn("repo-08", names)
        self.assertNotIn("repo-14", names)
        self.assertIn("repo-11", names)

    def test_a_list_is_asked_again_with_its_etag_and_only_read(self):
        github = Answering()
        github.set_list("repo-11", "failure", [run(SERVICE_MAIN)])
        inbox = Inbox()
        state, poll = fresh_state(0), {}
        now = at(RUNS[SERVICE_MAIN]["updated_at"]) + 20
        tick(now, state, poll, github, inbox)
        sent = len(github.requests)
        tick(now + 30, state, poll, github, inbox)
        again = [r for r in github.requests[sent:] if r[1] == cw.runs_path(ORG, "repo-11", "failure")]
        self.assertEqual(again, [("GET", "/repos/example-org/repo-11/actions/runs?status=failure&per_page=10", github.lists[again[0][1]][0])])
        self.assertEqual({method for method, path, _ in github.requests if path != "/graphql"}, {"GET"})

    def test_reading_pauses_when_few_requests_are_left(self):
        reset = at("2026-12-16T18:46:59Z")
        github = Answering(limits={"core": (420, reset)})
        state, poll = fresh_state(0), {}
        now = REPOS_ANSWER["captured_at"]
        tick(now, state, poll, github, Inbox())
        self.assertEqual(poll["pauses"], {"core": reset})
        sent = len(github.requests)
        tick(now + 30, state, poll, github, Inbox())
        self.assertEqual(len(github.requests), sent)
        tick(reset + 1, state, poll, Answering(), Inbox())
        self.assertEqual(poll["pauses"], {})


class Connection:
    """Stands in for one HTTPS connection, answering with recorded GitHub headers."""

    def __init__(self, status, headers):
        self.status, self.headers, self.sent = status, headers, []

    def request(self, method, path, body=None, headers=None):
        self.sent.append((method, path, headers))

    def getresponse(self):
        outer = self

        class Response:
            status = outer.status

            def read(self):
                return b"" if outer.status == 304 else b'{"total_count": 0, "workflow_runs": []}'

            def getheader(self, name, default=None):
                return outer.headers.get(name, default)

        return Response()

    def close(self):
        pass


class TheGitHubConnection(unittest.TestCase):
    PATH = "/repos/example-org/repo-11/actions/runs?status=failure&per_page=10"
    ETAG = 'W/"831e09893152b5321ba52febed3aa4061c8dc2d241d21beeeb7eb6a298ad7c9a"'

    def test_it_sends_the_etag_and_reads_a_304_as_nothing_new(self):
        # Headers of a real 304 answer to this request.
        conn = Connection(
            304,
            {
                "ETag": '"831e09893152b5321ba52febed3aa4061c8dc2d241d21beeeb7eb6a298ad7c9a"',
                "X-RateLimit-Remaining": "4899",
                "X-RateLimit-Reset": "1797446819",
                "X-RateLimit-Resource": "core",
            },
        )
        github = cw.GitHub("token", connect=lambda: conn)
        status, etag, body = github.request("GET", self.PATH, etag=self.ETAG)
        self.assertEqual((status, body), (304, None))
        self.assertEqual(conn.sent[0][2]["If-None-Match"], self.ETAG)
        self.assertEqual(github.limits["core"], (4899, 1797446819.0))

    RESET = 1797446819.0

    def paused_at(self, now):
        """The pause a rate-limited answer gives when this computer's clock reads now.

        The reset GitHub sends is a wall-clock time, so the clock is pinned: read
        unpinned, the reset case starts failing once the real clock passes it."""
        conn = Connection(
            403,
            {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1797446819", "X-RateLimit-Resource": "core"},
        )
        github = cw.GitHub("token", connect=lambda: conn)
        with mock.patch.object(cw.time, "time", return_value=now), self.assertRaises(cw.Paused) as caught:
            github.request("GET", self.PATH)
        return caught.exception

    def test_a_rate_limit_answer_pauses_until_the_reset(self):
        pause = self.paused_at(self.RESET - 600)
        self.assertEqual((pause.resource, pause.until), ("core", self.RESET))

    def test_a_reset_already_passed_still_pauses_a_minute(self):
        # This computer's clock running ahead of GitHub's must not turn a
        # rate-limited answer into an immediate re-read.
        pause = self.paused_at(self.RESET + 300)
        self.assertEqual((pause.resource, pause.until), ("core", self.RESET + 360))

    def test_a_refused_login_is_trouble(self):
        github = cw.GitHub("token", connect=lambda: Connection(401, {}))
        with self.assertRaises(cw.Trouble):
            github.request("GET", self.PATH)


class TroubleReadingGitHub(unittest.TestCase):
    def test_it_is_posted_once_when_it_lasts_past_blind_minutes(self):
        def no_login():
            raise cw.Trouble("gh has no usable login: not logged in to any hosts")

        state, poll, inbox = fresh_state(0), {}, Inbox()
        start = REPOS_ANSWER["captured_at"]
        for n in range(0, 121):  # an hour of runs
            cw.step(start + n * cw.TICK, SETTINGS, state, poll, no_login, inbox, float("inf"))
        self.assertEqual(len(inbox.posts), 1)
        self.assertIn("for 30 minutes: gh has no usable login", inbox.posts[0][0])
        cw.step(start + 121 * cw.TICK, SETTINGS, state, poll, lambda: Answering(), inbox, float("inf"))
        self.assertNotIn("trouble", poll)


class TheOrganizationComesFromTheLocalConfig(unittest.TestCase):
    """The organization is set only in the installed copy, which is not committed."""

    def test_the_organization_is_read_from_the_local_config(self):
        with tempfile.TemporaryDirectory() as folder:
            conf = os.path.join(folder, "ci-watch.conf")
            with open(conf, "w") as handle:
                handle.write(f"ORG={ORG}\n")
            self.assertEqual(cw.read_settings(conf).org, ORG)

    def test_a_config_without_an_organization_is_refused_by_name(self):
        with tempfile.TemporaryDirectory() as folder:
            conf = os.path.join(folder, "ci-watch.conf")
            with open(conf, "w") as handle:
                handle.write("HOT_HOURS=6\n")
            with self.assertRaises(cw.Trouble) as caught:
                cw.read_settings(conf)
            self.assertIn(conf, str(caught.exception))

    def test_the_committed_template_alone_cannot_run(self):
        with self.assertRaises(cw.Trouble):
            cw.read_settings(os.path.join(HERE, "ci-watch.conf"))


class CommandLine(unittest.TestCase):
    def test_an_unknown_argument_is_refused(self):
        self.assertEqual(cw.main(["ci-watch", "--now"]), 2)


if __name__ == "__main__":
    unittest.main()
