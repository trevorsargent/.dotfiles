"""Read subscription usage from the locally signed-in Claude and Codex clients."""
import datetime
import json
import os
from pathlib import Path
import selectors
import subprocess
import time
import urllib.error
import urllib.request


WEEK_MINUTES = 7 * 24 * 60


def claude_usage():
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    credentials = json.loads((config / ".credentials.json").read_text())
    token = credentials["claudeAiOauth"]["accessToken"]
    request = urllib.request.Request(
        "https://api.anthropic.com/api/oauth/usage",
        headers={"Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20"},
    )
    with urllib.request.urlopen(request, timeout=8) as response:
        weekly = json.load(response)["seven_day"]
    reset = datetime.datetime.fromisoformat(weekly["resets_at"].replace("Z", "+00:00"))
    return weekly["utilization"], reset.timestamp()


def codex_limits():
    messages = (
        {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "eww", "version": "1"}}},
        {"method": "initialized"},
        {"id": 2, "method": "account/rateLimits/read"},
    )
    with subprocess.Popen(
        ["codex", "app-server", "--listen", "stdio://"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as process, selectors.DefaultSelector() as ready:
        try:
            process.stdin.write(b"".join(json.dumps(message).encode() + b"\n" for message in messages))
            process.stdin.flush()
            ready.register(process.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + 10
            pending = b""
            while ready.select(max(0, deadline - time.monotonic())):
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk or time.monotonic() >= deadline:
                    break
                *lines, pending = (pending + chunk).split(b"\n")
                for line in lines:
                    message = json.loads(line)
                    if message.get("id") == 2:
                        return message["result"]["rateLimits"]
        finally:
            process.kill()
    raise TimeoutError("Codex usage request did not return")


def codex_usage():
    limits = codex_limits()
    for slot in ("primary", "secondary"):
        window = limits.get(slot)
        if window and window["windowDurationMins"] == WEEK_MINUTES:
            return window["usedPercent"], window["resetsAt"]
    raise ValueError("No weekly Codex limit")


def meter(name, fetch):
    try:
        used, reset = fetch()
        remaining = reset - time.time()
        if remaining <= 0:
            raise ValueError("Reset time has passed")
        elapsed = max(0, 100 * (1 - remaining / (WEEK_MINUTES * 60)))
        reset_local = datetime.datetime.fromtimestamp(reset).astimezone()
        return {
            "name": name, "available": True, "used": used, "elapsed": elapsed,
            "ahead": used > elapsed,
            "tooltip": (
                f"{name} weekly limit\nTime elapsed (top): {elapsed:.1f}%\n"
                f"Usage (bottom): {used:g}%\n"
                f"Resets {reset_local:%a %b %d at %H:%M %Z}"
            ),
        }
    except urllib.error.HTTPError as error:
        reason = f"HTTP {error.code}"
    except (OSError, ValueError, TypeError, KeyError):
        reason = "no active weekly window or unable to read usage"
    return {
        "name": name, "available": False, "used": 0, "elapsed": 0,
        "ahead": False, "tooltip": f"{name} weekly usage unavailable: {reason}",
    }


if __name__ == "__main__":
    print(json.dumps([meter("Claude", claude_usage), meter("Codex", codex_usage)]))
