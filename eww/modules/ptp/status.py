import json
import os
import re
import subprocess
import tempfile
import time


def status_from_report(report, now_ns):
    fields = dict(re.findall(r"^\s*(\w+)\s+(\S+)\s*$", report, re.MULTILINE))
    offset_us = float(fields["master_offset"]) / 1000
    unlocked_text = f"{offset_us:+.1f} ○"
    state = fields["portState"]
    if state != "SLAVE" or fields["gmPresent"] != "true":
        return {"text": unlocked_text, "tooltip": f"Port state: {state}\nNo active PTP synchronization\nReported offset: {offset_us:+.1f} µs"}

    age = (now_ns - int(fields["ingress_time"])) / 1e9
    if not -1 <= age <= 5:
        return {"text": unlocked_text, "tooltip": f"Last Sync sample is {age:.1f} seconds old\nLast offset: {offset_us:+.1f} µs"}

    delay_us = float(fields["meanPathDelay"]) / 1000
    return {
        "text": f"{offset_us:+.1f} ●",
        "tooltip": (
            f"Grandmaster: {fields['gmIdentity']}\n"
            f"Offset: {offset_us:+.1f} µs\n"
            f"Mean path delay: {delay_us:.1f} µs\n"
            f"Last Sync: {max(0, age):.1f} seconds ago\n"
            "Software timestamping · checked every 5 seconds"
        ),
    }


def measure():
    with tempfile.TemporaryDirectory(prefix="eww-ptp-") as directory:
        result = subprocess.run(
            [
                "pmc", "-u", "-i", f"{directory}/client",
                "-s", os.environ.get("PTP_SOCKET", "/run/ptp4lro-malcolm"),
                "-b", "0", "GET PORT_DATA_SET", "GET CURRENT_DATA_SET",
                "GET TIME_STATUS_NP",
            ],
            capture_output=True, text=True, timeout=2, check=True,
        )
    return status_from_report(result.stdout, time.time_ns())


if __name__ == "__main__":
    try:
        status = measure()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        status = {"text": "— ○", "tooltip": f"Cannot read PTP synchronization: {error}"}
    print(json.dumps(status))
