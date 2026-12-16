"""Cached GitHub Actions summary, bounded to 12 API calls per 30-second refresh."""
import datetime
import fcntl
import json
import os
from pathlib import Path
import subprocess
import time

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "eww-ci" / "config.json"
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
    return f"{int(seconds // 60)}m"


def load_config():
    # Organization and repositories are local settings, kept out of this repository.
    config = json.loads(CONFIG.read_text())
    return config["org"], tuple(config["repos"])


def status(text, tooltip, url):
    return {"groups": [{"repo": "", "items": [
        {"name": "", "text": text, "tooltip": tooltip, "url": url}
    ]}]}


def refresh():
    try:
        org, repos = load_config()
    except (OSError, ValueError, KeyError) as error:
        return status("CI ?", f"Cannot read {CONFIG}: {error}", "https://github.com")
    home = f"https://github.com/{org}"
    CACHE.mkdir(parents=True, exist_ok=True)
    with (CACHE / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = CACHE / "status-v6.json"
        try:
            cached = json.loads(path.read_text())
        except (OSError, ValueError):
            cached = {}
        if time.time() < cached.get("next", 0):
            display = cached["display"]
            # Keep the existing poll deadline while an older cache expires.
            for group in display["groups"]:
                for item in group["items"]:
                    if "name" not in item:
                        parts = item["tooltip"].split("\n", 1)[0].split(" · ")
                        item["name"] = " · ".join(parts[1:-1]) if group["repo"] else ""
            return display
        api = API()
        next_poll = time.time() + 30
        try:
            # Fetch all repository summaries before spending calls on job details.
            summaries = [(repo, api.get(f"repos/{org}/{repo}/actions/runs?per_page=100")) for repo in repos]
            groups = []
            for repo, data in summaries:
                items = []
                runs = data["workflow_runs"]
                active = [run for run in runs if run["status"] == "in_progress"]
                selected = active
                for run in selected:
                    jobs = api.get(f"repos/{org}/{repo}/actions/runs/{run['id']}/jobs?per_page=100")
                    if jobs is None:
                        items.append({"name": "", "text": "…", "tooltip": "More job details deferred by API request budget", "url": f"{home}/{repo}/actions"})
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
                        items.append({"name": job["name"],
                                      "text": duration,
                                      "tooltip": "\n".join(details),
                                      "url": job["html_url"]})
                if items:
                    groups.append({"repo": repo, "items": items})
            display = {"groups": groups} if groups else status("CI idle", "No currently running CI jobs", home)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
            next_poll = max(time.time() + 900, api.resume)
            display = status("CI ?", str(error), home)
        path.write_text(json.dumps({"next": max(next_poll, time.time() + 30), "display": display}))
        return display


if __name__ == "__main__":
    print(json.dumps(refresh()))
