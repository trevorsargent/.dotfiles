import json
import socket
import struct
import subprocess
import time


NTP_EPOCH = 2208988800


def timestamp(data):
    seconds, fraction = struct.unpack("!II", data)
    return seconds - NTP_EPOCH + fraction / 2**32


def measure():
    server = subprocess.check_output(
        ["timedatectl", "show-timesync", "--property=ServerAddress", "--value"],
        text=True,
        timeout=2,
    ).strip()
    if not server:
        raise ValueError("No active time server")

    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as client:
        client.settimeout(2)
        client.connect((server, 123))
        sent = time.time()
        stamp = struct.pack(
            "!II", int(sent) + NTP_EPOCH, int((sent % 1) * 2**32)
        )
        client.send(b"\x23" + 39 * b"\0" + stamp)
        packet = client.recv(512)
        received = time.time()

    if (
        len(packet) < 48
        or packet[0] & 7 != 4
        or packet[0] >> 6 == 3
        or not 1 <= packet[1] <= 15
        or packet[24:32] != stamp
    ):
        raise ValueError("Time server returned an invalid or unsynchronized reply")

    offset = ((sent - timestamp(packet[32:40]))
              + (received - timestamp(packet[40:48]))) / 2 * 1000
    return {
        "text": f"NTP {offset:+.3f} ms",
        "tooltip": f"Clock offset from {server}\nPositive: system ahead; negative: system behind"
                   "\nMeasured every 5 seconds",
    }


if __name__ == "__main__":
    try:
        status = measure()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        status = {"text": "NTP unavailable", "tooltip": str(error)}
    print(json.dumps(status))
