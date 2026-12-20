"""Build and flash from source in ESP-IDF 5.5.4."""
import os
from pathlib import Path
import re
import subprocess
import sys


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python run_test.py COM7")
    if not os.environ.get("IDF_PATH"):
        sys.exit("Use the ESP-IDF 5.5.4 terminal.")
    os.chdir(Path(__file__).resolve().parent)
    port = sys.argv[1]
    probe = subprocess.run(
        [sys.executable, "-m", "esptool", "--port", port, "flash_id"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
    )
    print(probe.stdout, flush=True)
    revision = re.search(r"ESP32-P4[^\n]*?revision v(\d+)\.", probe.stdout, re.I)
    if probe.returncode or not revision:
        sys.exit("P4 revision not detected. Check the COM port and USB cable.")
    profiles = {1: "rev1_3", 3: "rev3_x"}
    profile = profiles.get(int(revision.group(1)))
    if not profile:
        sys.exit("Unsupported P4 revision. Check the Waveshare revision guide.")
    build = Path("build-" + profile)
    build.mkdir(exist_ok=True)
    idf = Path(os.environ["IDF_PATH"]) / "tools" / "idf.py"
    command = [sys.executable, str(idf), "-B", str(build), "-p", port,
               "-D", "IDF_TARGET=esp32p4",
               "-D", f"SDKCONFIG={build.resolve().as_posix()}/sdkconfig",
               "-D", f"SDKCONFIG_DEFAULTS=sdkconfig.defaults;esp32p4_{profile}.defaults"]
    subprocess.run(command + ["build", "flash", "monitor"], check=True)


if __name__ == "__main__":
    main()
