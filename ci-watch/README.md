# ci-watch

A user-level systemd timer that reads the failed GitHub Actions runs in one
organization's repositories every 30 seconds and posts the new ones to the
Infinitary Inbox. A run where nothing new failed posts nothing and logs
nothing.

It is not a stow package: it runs only on the Linux computer where Infinitary
runs, and `./install.sh` copies it into place there.

## Which failures it posts

- **Main:** a failed run on a repository's default branch, whoever started
  it. Dependabot's own update jobs, which also run there, are left out.
- **Ours:** a failed run that the gh account started or re-ran, on any branch
  or pull request. Work pushed with that login lands here.

Runs that other people started on their own branches are left out. Each failed
run is posted once; a re-run that fails again is a new failure and is posted
again. The failures one run finds share one note, a line per commit, naming the
repository, branch, pull request, commit, who started it, the workflow and a
link to the run.

Runs that ended before ci-watch first ran are not posted. Neither are runs that
ended more than 12 hours ago, so a computer that was off overnight posts what
it missed, not last week's history.

## Staying inside GitHub's rate limit

It reads through the gh CLI's login (`gh auth token`) and only reads: run lists
over REST and the repository list over GraphQL.

- Each run list is asked again with the ETag of its last answer. GitHub
  answers 304 Not Modified while nothing new failed, and a 304 does not count
  against the rate limit.
- Repositories are read by how recently anyone pushed to them: every run when
  pushed within 6 hours, every 2 minutes within 14 days, every 30 minutes
  otherwise. Archived repositories are skipped.
- The repository list costs one GraphQL point a run.
- When fewer than 500 requests are left in the hour, it stops reading until
  the limit resets, so other tools on the same login keep some.

A run takes about 4 to 6 seconds, nearly all of it waiting on GitHub, and
about 0.2 seconds of processor time.

## Files

| Installed at | From | What |
| --- | --- | --- |
| `~/.local/bin/ci-watch` | `ci_watch.py` | the watcher |
| `~/.config/systemd/user/ci-watch.timer` | `ci-watch.timer` | runs it every 30 seconds |
| `~/.config/systemd/user/ci-watch.service` | `ci-watch.service` | one run, at idle priority |
| `~/.config/ci-watch/ci-watch.conf` | `ci-watch.conf` | the settings |
| `~/.local/state/ci-watch/state.json` | | the runs posted, and notes not yet posted |
| `$XDG_RUNTIME_DIR/ci-watch/poll.json` | | the repository list and ETags, kept in memory |

Install or update with `./install.sh`.

## Settings

Edit `~/.config/ci-watch/ci-watch.conf`. It is read on every run, so a change
applies within 30 seconds with no reload. Set `ORG` there to the GitHub
organization to read: the committed copy leaves it blank, and ci-watch logs
an error and posts nothing until it is set. `ci-watch --check` prints the
settings it reads, which repositories it reads how often, the failures it
would post and the rate limit left, without posting or saving anything.

## How it posts

It runs `infinitary-axi note --source ci-watch --request-id <id> "<words>"`,
the Infinitary Inbox's command for programs on this computer. The request id
comes from the runs in the note, so a post retried after an uncertain answer is
recorded once. If Infinitary is closed or the command is off, the note waits
and is tried again every run.

If GitHub cannot be read for 30 minutes in a row, for example because gh is
logged out, it posts that once, so a silent watcher does not pass for a quiet
one.

## Seeing what it did

    systemctl --user list-timers ci-watch.timer
    journalctl --user -u ci-watch.service

The unit logs only notices and warnings (posts, trouble reading GitHub, failed
posts), not a line per run.

## Stopping it

    systemctl --user disable --now ci-watch.timer

## Tests

    python3 -m unittest -v test_ci_watch.py

The run objects in `testdata/` are trimmed from real Actions API answers.
Repository names, other people's logins, commit hashes and commit subjects
that point at a project are replaced with placeholders, so no repository is
named here; real names belong only in the installed, uncommitted
`ci-watch.conf`.
