"""V10 board console (rehearsal image with the test trigger): boot once, then each line sends one request.
Opening the serial port resets the board, so boot once here and send requests from this prompt.

  IRIS_MODEL=C2 IRIS_V10=1 <ESP-IDF python> glasses_s3/iris_security/full_lab/v10_console.py PORT
  (run from the handoff root)

  Enter    verify (auth) with the eye in front of the camera
  e        enroll (needs a new template version authorized on A/B/C first)
  p        ping: GET /health on every target, no camera, not an attempt
  q        quit

Logs: phase2_board.Console (full log with the MAC in glasses_s3/.efuse, filtered log in full_lab/logs)."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phase2_board as p2  # noqa: E402

NAMES = {0: "ACCEPT", 5: "board locked (wait 30 s)", 6: "no iris found (nothing sent to the servers)",
         8: "DENY", 9: "transport failure or server refusal (ABORT)"}


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    console = p2.Console(sys.argv[1], "v10_console")
    try:
        print("booting the board (about 15 s)...", flush=True)
        p2.reset(console.link)
        if "trigger_wait" not in (console.read_until(p2.READY, 90) or ""):
            sys.exit("the board did not reach trigger_wait")
        while True:
            op = input("\nEnter = verify, e = enroll, p = ping, q = quit: ").strip().lower()
            if op == "q":
                break
            if op == "p":
                console.send("ping")
                console.read_until(["IRIS_PRODUCT v10 ping"], 120)
                console.read_until(["IRIS_PRODUCT trigger_wait"], 10)
                continue
            operation = "enroll" if op == "e" else "verify"
            console.send(operation)
            line = console.read_until(["IRIS_PRODUCT request status=", "IRIS_PRODUCT refused"], 90)
            m = line and re.search(r"status=(\d+)", line)
            status = int(m.group(1)) if m else -1
            print(f"==> {operation}: {NAMES.get(status, status)}", flush=True)
            console.read_until(["IRIS_PRODUCT trigger_wait"], 15)
    finally:
        console.close()


if __name__ == "__main__":
    main()
