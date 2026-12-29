from pathlib import Path
import subprocess


def active_config():
    return subprocess.check_output(["wg", "showconf", "wg-k0s"])


config = subprocess.check_output(["wg-quick", "strip", "wg-k0s"])
key = Path("/etc/wireguard/k0s.key").read_bytes().strip()
header = b"[Interface]\n"
if not key or not config.startswith(header):
    raise SystemExit("Invalid WireGuard configuration")

desired = header + b"PrivateKey = " + key + b"\n" + config.removeprefix(header)
before = active_config()
subprocess.run(["wg", "syncconf", "wg-k0s", "/dev/stdin"], input=desired, check=True)
if active_config() != before:
    print("updated")
