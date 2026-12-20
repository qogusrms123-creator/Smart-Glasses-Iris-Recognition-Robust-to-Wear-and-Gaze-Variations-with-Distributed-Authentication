"""One-command TLS RAM / fragmentation experiment on the glasses board.

Run with the ESP-IDF Python from the handoff root, with the board on USB:
  P=../.b4_a_build/idf-tools/python_env/idf5.5_py3.12_env/bin/python
  $P glasses_s3/iris_security/full_lab/run_tls_lab.py /dev/cu.usbmodemXXXX

Steps:
  1. Build the TLS lab for each allocator (internal, psram, pool) unless --skip-build.
  2. Back up the full flash (board.py backup) and stop if the two reads differ.
  3. For each allocator: flash the image and the encrypted key partition, start the
     three mTLS receivers, reset the board, join the Mac's Wi-Fi to the board's lab
     access point whenever the board asks (IRIS_TLS_WAIT_PEER; again after each
     Wi-Fi drop in the error-path phase), record until IRIS_TLS_DONE.
  4. Leave the lab access point, restore the backup and verify the full-flash hash.
  5. Write logs/tls_summary_<time>.md and .json from the IRIS_TLS_PHASE lines.
With --secrets the key partition comes from another image built with the lab XTS key
(provision/lab_check.py: the product provisioning tool on lab identities).
With --faults the images are built with the error-path phase (TLS_LAB_GUIDE.md,
"오류 경로 실험") instead of seq/conc, the receivers start with their faulty
stand-ins, and the summary adds the fault table and the server-side check.
The Mac keeps its wired connection, if any, while Wi-Fi is on the lab access point.
If macOS blocks incoming connections to Python, run mtls_servers.py in Terminal and
pass --external-servers.
"""
import argparse
import datetime
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import serial

HERE = Path(__file__).resolve().parent
CODEX = HERE.parents[1]
LOGS = HERE / "logs"
ALLOCS = ("internal", "psram", "pool", "pool_psram")
DEFAULT_ALLOCS = ("internal", "psram", "pool")
WIFI_CONFIG = CODEX / "b4_a_esp32s3_firmware/firmware_live/main/wifi_config.h"
KEY_OFFSET = 0x7F0000
sys.path.insert(0, str(HERE))
import board  # noqa: E402  (same folder)


def wifi_device():
    out = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True, text=True).stdout
    match = re.search(r"Hardware Port: Wi-Fi\nDevice: (\S+)", out)
    return match.group(1) if match else "en0"


def lab_ap():
    text = WIFI_CONFIG.read_text()
    ssid = re.search(r'IRIS_WIFI_SSID "([^"]*)"', text).group(1)
    password = re.search(r'IRIS_WIFI_PASSWORD "([^"]*)"', text).group(1)
    return ssid, password


def join_ap(device, ssid, password, log):
    for attempt in range(6):
        result = subprocess.run(["networksetup", "-setairportnetwork", device, ssid, password],
                                capture_output=True, text=True)
        message = (result.stdout + result.stderr).strip()
        log(f"[mac] join {ssid} attempt {attempt + 1}: rc={result.returncode} {message}")
        if result.returncode == 0 and "Error" not in message and "Could not" not in message:
            return True
        time.sleep(5)
    return False


def leave_ap(device, ssid, log):
    subprocess.run(["networksetup", "-removepreferredwirelessnetwork", device, ssid], capture_output=True)
    subprocess.run(["networksetup", "-setairportpower", device, "off"], capture_output=True)
    time.sleep(2)
    subprocess.run(["networksetup", "-setairportpower", device, "on"], capture_output=True)
    log("[mac] left the lab access point; Wi-Fi power cycled to rejoin the usual network")


def build(alloc, runs, faults=False):
    env = dict(os.environ, TLS_RUNS=str(runs), TLS_FAULTS="ON" if faults else "OFF")
    log_path = CODEX / f".build-tls-{alloc}.log"
    with open(log_path, "w") as out:
        rc = subprocess.run(["bash", str(HERE / "build_hardened.sh"), "tls", alloc], cwd=CODEX.parent, env=env,
                            stdout=out, stderr=subprocess.STDOUT).returncode
    if rc != 0:
        sys.exit(f"build failed for {alloc}; see {log_path}")


def flash(port, alloc, secrets):
    folder = CODEX / f".build-tls-{alloc}{board.MODEL_SUFFIX}"
    board.esptool(port, "write_flash", "--flash_mode", "dio", "--flash_size", "8MB", "--flash_freq", "80m",
                  "0x0", str(folder / "bootloader/bootloader.bin"),
                  "0x8000", str(folder / "partition_table/partition-table.bin"),
                  "0x10000", str(folder / "iris_s3_b4_a_tls_lab.bin"),
                  hex(KEY_OFFSET), str(secrets))


def run_board(port, alloc, stamp, device, ssid, password, join, timeout):
    lines = []
    log_path = LOGS / f"tls_{alloc}_{stamp}.txt"
    out = open(log_path, "w", buffering=1)

    def log(text):
        out.write(text + "\n")
        print(text, flush=True)

    joining = threading.Lock()   # one join at a time; the board asks again after each Wi-Fi drop

    def join_once():
        with joining:
            join_ap(device, ssid, password, log)
    with serial.Serial(port, 115200, timeout=0.3) as link:
        link.dtr = False
        link.rts = True
        time.sleep(0.2)
        link.rts = False
        partial, end = b"", time.monotonic() + timeout
        while time.monotonic() < end:
            partial += link.read(2048)
            while b"\n" in partial:
                raw, partial = partial.split(b"\n", 1)
                text = raw.decode("utf-8", errors="replace").strip()
                if not text.startswith(("IRIS_", "E (", "W (", "Guru", "abort", "rst:")):
                    continue
                lines.append(text)
                log(text)
                if text.startswith("IRIS_TLS_WAIT_PEER") and join and not joining.locked():
                    threading.Thread(target=join_once, daemon=True).start()
                if text.startswith("IRIS_TLS_DONE"):
                    end = 0
    out.close()
    return lines, log_path


def parse_phases(lines):
    phases = []
    for line in lines:
        if line.split(" ", 1)[0] in ("IRIS_TLS_PHASE", "IRIS_TLS_SETUP", "IRIS_TLS_DONE", "IRIS_TLS_WORKERS",
                                     "IRIS_TLS_RESIDUE_PHASE", "IRIS_TLS_RESIDUE_SETUP",
                                     "IRIS_TLS_RESIDUE_WORKERS_FREED", "IRIS_TLS_RESIDUE_CONTROL",
                                     "IRIS_TLS_FAULT_CASE", "IRIS_TLS_FAULT_DONE", "IRIS_TLS_FULL", "IRIS_TLS_RUN"):
            fields = dict(item.split("=", 1) for item in line.split()[1:] if "=" in item)
            fields["kind"] = line.split()[0]
            phases.append(fields)
    return phases


def fault_rows(results):
    """Error-path table and the server-side check (complete and expired partial requests)."""
    if not any(p["kind"] == "IRIS_TLS_FAULT_CASE" for e in results.values() for p in e["phases"]):
        return []
    rows = ["", "## 오류 경로 (고장마다 요청 5번 + 복구 1번)", "",
            "| 할당 방식 | 고장 | 수신자 | TRANSPORT 실패 | 풀 확인 실패 | 비밀값 발견 요청 | 버퍼 잔여 요청 | 수명 초과 | 요청 최대 ms | 고장 연결 최대 ms | 풀 누수 최대 | 복구 | 판정 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|"]
    checks = []
    for alloc, entry in results.items():
        phases = entry["phases"]
        for p in phases:
            if p["kind"] == "IRIS_TLS_FAULT_CASE":
                pool_leak = p["pool_leak_max"] if alloc.startswith("pool") else "-"
                case = p["case"] + (f" (끊김 {p['drops']}, 복구 실패 {p['network_lost']})" if p["case"] == "wifi_drop" else "")
                rows.append(f"| {alloc} | {case} | {p.get('recipient', '1')} | {p['transport']}/{p['runs']} | {p['unclean']} | {p['secret_runs']} | "
                            f"{p['buffer_runs']} | {p['over_lifetime']} | {p['request_ms_max']} | {p['fail_ms_max']} | "
                            f"{pool_leak} | {p['recovery']} | {p['result']} |")
        for p in phases:
            if p["kind"] == "IRIS_TLS_FAULT_DONE":
                rows.append(f"- {alloc}: 오류 단계 {p['result']}, 복구 {p['recovery']}, 내부 RAM 여유 "
                            f"{p['internal_before']}→{p['internal_after']}, 최대 연속 블록 {p['largest_before']}→{p['largest_after']}")
        complete = sum(1 for p in phases if p["kind"] == "IRIS_TLS_FULL" and p["status"] == "0")
        partial = sum(1 for p in phases if p["kind"] == "IRIS_TLS_RUN" and p.get("phase", "").startswith("f_")
                      and p["rc"].split(",")[0] == "0" and p["conn_ms"].split(",")[0] != "0")
        server = entry.get("server", {})
        ok = server.get("complete") == complete and server.get("expired_partial") == partial \
            and server.get("template_mismatch") == 0
        checks.append(f"- {alloc}: 서버 complete {server.get('complete')} (장치 성공 {complete}), expired_partial "
                      f"{server.get('expired_partial')} (조각 0이 도착한 고장 요청 {partial}), template_mismatch "
                      f"{server.get('template_mismatch')} → {'PASS' if ok else 'FAIL'}")
        drips = sum(int(p["runs"]) for p in phases if p["kind"] == "IRIS_TLS_FAULT_CASE" and p["case"] == "drip")
        if drips:
            reached = sum(server.get(f"fault_drip{i}", 0) for i in range(3))
            drip_ok = reached == drips == server.get("drip_cut") and server.get("drip_finished") == 0
            checks.append(f"- {alloc}: drip 연결 {reached} (장치 요청 {drips}), 장치가 끊음 {server.get('drip_cut')}, "
                          f"응답 끝까지 받음 {server.get('drip_finished')}, 가장 오래 열린 연결 "
                          f"{server.get('drip_hold_max_s')} s → {'PASS' if drip_ok else 'FAIL'}")
    return rows + ["", "서버 쪽 확인:", *checks]


def write_summary(stamp, results):
    rows = ["| 할당 방식 | 단계 | 성공/실행 | 내부 RAM 최저 | 최대 연속 블록 최저 | 처음→마지막 연속 블록 | 연결 평균/최대 ms | 풀 최고/누수/잔여/실패 |",
            "|---|---|---:|---:|---:|---|---|---|"]
    for alloc, entry in results.items():
        for p in entry["phases"]:
            if p["kind"] != "IRIS_TLS_PHASE":
                continue
            pool = (f"{p['pool_peak_max']}/{p['pool_leak_max']}/{p['pool_residue_max']}/{p['pool_failures']}"
                    if alloc.startswith("pool") else "-")
            rows.append(f"| {alloc} | {p['phase']} | {p['ok']}/{p['runs']} | {p['internal_min']} | {p['largest_min']} | "
                        f"{p['largest_first']}→{p['largest_last']} | {p['conn_ms_avg']}/{p['conn_ms_max']} | {pool} |")
    rows += ["", "## 해제된 메모리의 잔여 (요청 뒤 남은 비밀값이 발견된 요청 수 / 실행 수)", "",
             "| 할당 방식 | 단계 | 조각 | nonce | 장치 키 | 키 PEM | 최대 개수 (조각/nonce/키/PEM) | 풀 지우기 전 (조각/nonce/키/PEM) |",
             "|---|---|---|---|---|---|---|---|"]
    for alloc, entry in results.items():
        for p in entry["phases"]:
            if p["kind"] != "IRIS_TLS_RESIDUE_PHASE":
                continue
            n = p["runs"]
            pre = (f"{p['pre_share_runs']}/{p['pre_nonce_runs']}/{p['pre_key_runs']}/{p['pre_pem_runs']}"
                   if alloc.startswith("pool") else "-")
            rows.append(f"| {alloc} | {p['phase']} | {p['share_runs']}/{n} | {p['nonce_runs']}/{n} | {p['key_runs']}/{n} | "
                        f"{p['pem_runs']}/{n} | {p['share_max']}/{p['nonce_max']}/{p['key_max']}/{p['pem_max']} | {pre} |")
    for alloc, entry in results.items():
        for p in entry["phases"]:
            if p["kind"] in ("IRIS_TLS_RESIDUE_SETUP", "IRIS_TLS_RESIDUE_WORKERS_FREED"):
                where = p.get("stage", "workers_freed")
                rows.append(f"- {alloc} {where}: 조각 {p['share']}, nonce {p['nonce']}, 키 {p['key']}, PEM {p['pem']} "
                            "(내부/PSRAM)")
    rows += ["", "## 대조 실험 (준비 단계)", "",
             "| 할당 방식 | 측정 검증: 일부러 남긴 값 발견 (내부/PSRAM) | 지우지 않은 mbedTLS 할당: 해제 후 발견 (내부/PSRAM) | 풀 지우기 전 발견 |",
             "|---|---|---|---|"]
    for alloc, entry in results.items():
        for p in entry["phases"]:
            if p["kind"] == "IRIS_TLS_RESIDUE_CONTROL":
                rows.append(f"| {alloc} | {p['plain']} | {p['library_freed']} | "
                            f"{p['library_pre_wipe'] if alloc.startswith('pool') else '-'} |")
    rows += fault_rows(results)
    servers = [f"- {alloc}: 서버 요약 {json.dumps(entry.get('server', {}), ensure_ascii=False)}" for alloc, entry in results.items()]
    text = "\n".join([f"# TLS RAM 실험 요약 ({stamp})", "", *rows, "", *servers, ""])
    (LOGS / f"tls_summary_{stamp}.md").write_text(text)
    (LOGS / f"tls_summary_{stamp}.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(text)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("port")
    parser.add_argument("--allocs", default=",".join(DEFAULT_ALLOCS), help=f"comma list of {', '.join(ALLOCS)}")
    parser.add_argument("--runs", type=int, default=50, help="transport-only requests per phase")
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--skip-backup", action="store_true", help="reuse the latest backup in glasses_s3/.board_backup")
    parser.add_argument("--no-join", action="store_true", help="join the lab access point manually")
    parser.add_argument("--external-servers", action="store_true", help="mtls_servers.py is already running")
    parser.add_argument("--timeout", type=int, help="seconds per allocator (default 1200, 3000 with --faults)")
    parser.add_argument("--faults", action="store_true", help="error-path phase against faulty receivers")
    parser.add_argument("--secrets", type=Path, default=CODEX / ".full_lab_secrets/iris_secrets.bin",
                        help="iris_secrets image to flash (provision/lab_check.py makes one with the product tool)")
    args = parser.parse_args()
    allocs = [a for a in args.allocs.split(",") if a]
    if args.timeout is None:
        args.timeout = 3000 if args.faults else 1200
    if any(a not in ALLOCS for a in allocs):
        sys.exit(f"allocators: {', '.join(ALLOCS)}")
    LOGS.mkdir(exist_ok=True)
    stamp = f"{datetime.datetime.now():%Y%m%d_%H%M%S}"
    device = wifi_device()
    ssid, password = lab_ap()

    if not (CODEX / ".full_lab_secrets/tls/ca.pem").exists():
        subprocess.run([sys.executable, str(HERE / "gen_lab_secrets.py")], check=True)
    if not args.skip_build:
        for alloc in allocs:
            print(f"[build] {alloc}", flush=True)
            build(alloc, args.runs, args.faults)
    if not args.skip_backup:
        board.main(args.port, "backup")

    results = {}
    try:
        for alloc in allocs:
            print(f"[run] {alloc}", flush=True)
            flash(args.port, alloc, args.secrets)
            server = None
            server_out = LOGS / f"tls_server_{alloc}_{stamp}"
            if not args.external_servers:
                server = subprocess.Popen([sys.executable, str(HERE / "mtls_servers.py"), "--out", str(server_out),
                                           *(["--faults"] if args.faults else [])])
                time.sleep(1.5)
            lines, log_path = run_board(args.port, alloc, stamp, device, ssid, password, not args.no_join, args.timeout)
            if server:
                server.send_signal(signal.SIGTERM)
                try:
                    server.wait(20)
                except subprocess.TimeoutExpired:   # a stuck server must not skip the summary
                    print("[server] did not stop in 20 s; killed (no server summary)", flush=True)
                    server.kill()
                    server.wait()
            summary_file = Path(f"{server_out}.json")
            results[alloc] = {"log": str(log_path.relative_to(CODEX.parent)), "phases": parse_phases(lines),
                              "server": json.loads(summary_file.read_text()) if summary_file.exists() else {}}
    finally:
        if not args.no_join:
            leave_ap(device, ssid, print)
        board.main(args.port, "restore")
        board.main(args.port, "boot")
    write_summary(stamp, results)


if __name__ == "__main__":
    main()
