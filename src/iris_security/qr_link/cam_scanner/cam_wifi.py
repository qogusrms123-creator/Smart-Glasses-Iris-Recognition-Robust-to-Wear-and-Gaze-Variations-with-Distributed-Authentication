"""Put the ESP32-CAM on the phone hotspot so the Mac can see its camera without USB.

  python cam_wifi.py PORT            ask for the hotspot name and password, store them on the CAM
  python cam_wifi.py PORT --clear    remove them (the CAM goes back to ESP-NOW only)

Run it with the ESP-IDF Python (pyserial), with the pay-demo bridge stopped (it holds the port).
The password is typed here (no echo) and sent to the CAM over USB only; it is never printed or
saved on the Mac. The CAM answers with its 16-byte view key, made on the board; this script saves
it to ~/IrisMPCLab/cam_view.json (mode 600) for bridge.py --cam-view-key. The CAM then restarts,
joins the hotspot and this script prints the address it got.
Note: the CAM has no flash encryption, so anyone holding the board can read the hotspot password
from its flash. Use a hotspot password you can change.
"""
import argparse
import getpass
import json
import os
import re
import sys
import time
from pathlib import Path

import serial

KEY_FILE = Path.home() / "IrisMPCLab" / "cam_view.json"


def open_port(port):
    s = serial.Serial()
    s.port, s.baudrate, s.timeout = port, 921600, 0.2
    s.dtr = False
    s.rts = False
    s.open()
    return s


def wait_for(s, pattern, seconds):
    buf, end = b"", time.time() + seconds
    rx = re.compile(pattern)
    while time.time() < end:
        buf += s.read(4096)
        for line in buf.split(b"\n"):
            text = line.decode("utf-8", "replace")
            i = text.find("IQS {")
            if i >= 0:
                try:
                    obj = json.loads(text[i + 4:])
                except ValueError:
                    continue
                if rx.search(text[i:]):
                    return obj
        buf = buf[-4096:]
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--clear", action="store_true")
    a = ap.parse_args()
    s = open_port(a.port)
    time.sleep(3.5)                 # opening the port resets the CAM: let it finish booting
    s.reset_input_buffer()
    if a.clear:
        s.write(b"wifi_clear\n")
        ok = wait_for(s, r'"cleared":1', 5)
        print("cleared" if ok else "no answer from the CAM")
        return 0 if ok else 1
    ssid = input("Hotspot name (SSID): ").strip()
    pw = getpass.getpass("Hotspot password (not shown): ")
    if getpass.getpass("Again: ") != pw:
        print("The two passwords differ.")
        return 1
    if not (1 <= len(ssid.encode()) <= 32 and 8 <= len(pw) <= 63) or "\t" in ssid or "\n" in ssid + pw:
        print("SSID must be 1-32 bytes, password 8-63 characters, no tab or newline.")
        return 1
    s.reset_input_buffer()
    s.write(f"wifi_set {ssid}\t{pw}\n".encode())
    pw = None
    ans = wait_for(s, r'"t":"wifi","set"', 6)
    if not ans or not ans.get("set") or not re.fullmatch(r"[0-9a-f]{32}", ans.get("vkey", "")):
        print("The CAM did not store it:", (ans or {}).get("why") or "no answer (is the bridge still running? try once more)")
        return 1
    KEY_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"vkey": ans["vkey"], "ssid": ssid, "saved": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
    print(f"Stored on the CAM. View key saved to {KEY_FILE}")
    print("The CAM restarts and joins the hotspot (up to 30 s)...")
    time.sleep(2.5)
    s.baudrate = 921600
    up = wait_for(s, r'"t":"wifi","up":1', 30)
    if up:
        print(f"On the hotspot: address {up.get('ip')}, channel {up.get('ch')}")
    else:
        print("Not on the hotspot yet. Check that it is on and 2.4 GHz is allowed; the CAM retries every 10 s.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
