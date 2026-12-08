"""Cached GitHub Actions summary, bounded to 12 API calls per 30-second refresh."""
import datetime
import fcntl
import json
import os
from pathlib import Path
import subprocess
import time

REPOS = ("rship", "myko", "hyphae")
CACHE = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "eww-ci"
ACTIVE = {"in_progress"}
FAILED = {"failure", "timed_out", "action_required", "startup_failure"}


class API:
    def __init__(self):
        self.calls = 0
        self.resume = 0

    def get(self, endpoint):
        if self.calls >= 12:
            return None
        self.calls += 1
        response = subprocess.run(["gh", "api", "--include", endpoint],
                                  capture_output=True, text=True, timeout=10)
        headers, _, body = response.stdout.replace("\r\n", "\n").partition("\n\n")
        fields = dict(line.lower().split(": ", 1) for line in headers.splitlines() if ": " in line)
        remaining = int(fields.get("x-ratelimit-remaining", 0))
        if remaining < 500 or response.returncode:
            self.resume = max(time.time() + 900,
                              float(fields.get("x-ratelimit-reset", 0)) + 5,
                              time.time() + float(fields.get("retry-after", 0)))
            raise RuntimeError("GitHub polling paused: low quota or API error")
        return json.loads(body)


def elapsed(start):
    seconds = max(0, time.time() - datetime.datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp())
    minutes = int(seconds // 60)
    return f"{minutes // 60}h{minutes % 60:02}m" if minutes >= 60 else f"{minutes}m"


def refresh():
    CACHE.mkdir(parents=True, exist_ok=True)
    with (CACHE / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = CACHE / "status-v5.json"
        try:
            cached = json.loads(path.read_text())
        except (OSError, ValueError):
            cached = {}
        if time.time() < cached.get("next", 0):
            return cached["display"]
        api = API()
        next_poll = time.time() + 30
        try:
            # Fetch all repository summaries before spending calls on job details.
            summaries = [(repo, api.get(f"repos/ignition-is-go/{repo}/actions/runs?per_page=100")) for repo in REPOS]
            items = []
            for repo, data in summaries:
                runs = data["workflow_runs"]
                active = [run for run in runs if run["status"] == "in_progress"]
                selected = active
                for run in selected:
                    jobs = api.get(f"repos/ignition-is-go/{repo}/actions/runs/{run['id']}/jobs?per_page=100")
                    if jobs is None:
                        items.append({"text": f"{repo} …", "tooltip": "More job details deferred by API request budget", "url": f"https://github.com/ignition-is-go/{repo}/actions"})
                        break
                    for job in jobs["jobs"]:
                        if job["status"] != "in_progress":
                            continue
                        duration = elapsed(job.get("started_at") or run["created_at"])
                        prs = run.get("pull_requests", [])
                        reference = f"PR #{prs[0]['number']}" if prs else run['head_branch']
                        title = run.get("display_title", run["name"])
                        details = [f"{repo} · {job['name']} · {duration}", title,
                                   f"{reference} · {run['head_sha'][:7]}"]
                        for step in job.get("steps", []):
                            details.append(f"{step['name']}: {step.get('conclusion') or step['status']}")
                        items.append({"text": f"{repo} · {job['name']} · {duration}",
                                      "tooltip": "\n".join(details),
                                      "url": job["html_url"]})
            display = {"items": items or [{"text": "CI idle", "tooltip": "No currently running CI jobs", "url": "https://github.com/ignition-is-go"}]}
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
            next_poll = max(time.time() + 900, api.resume)
            display = {"items": [{"text": "CI ?", "tooltip": str(error), "url": "https://github.com/ignition-is-go"}]}
        path.write_text(json.dumps({"next": max(next_poll, time.time() + 30), "display": display}))
        return display


if __name__ == "__main__":
    print(json.dumps(refresh()))
