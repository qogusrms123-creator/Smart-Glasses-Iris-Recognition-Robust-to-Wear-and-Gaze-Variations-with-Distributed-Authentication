"""Replay real-board shots on the QEMU virtual board and compare the results.

Each folder in reports/shots/ (written by live_app.py from the real board) holds the exact JPEG
the board decoded (capture_sensor_original.jpg), the search area it used (result.json) and what
it returned: detection, Rubber Sheet (input_gray8.bin) and the FP32 vector (output_fp32.bin).
This script uploads the same JPEG to the virtual board (POST /virtual/frame), runs the same
/capture + /infer exchange as live_app and compares every output.

    python virtual_board/vboard_check.py                       all shots, board at 127.0.0.1:18080
    python virtual_board/vboard_check.py --host 127.0.0.1:18080 reports/shots/<folder> ...
    python virtual_board/vboard_check.py --out reports/VBOARD_CHECK.json

The summary holds match flags, differences and timings only: no image, sheet or vector.
Standard library only.
"""
import argparse
import json
import math
import struct
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHOTS = HERE.parent / "reports" / "shots"
GEOMETRY = ("cx", "cy", "pupil_radius", "rx", "ry", "angle", "confidence")


def request(base, path, data=None, headers=None, timeout=600):
    req = urllib.request.Request(base + path, data=data, headers=headers or {}, method="GET" if data is None else "POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as response:
            return response.read(), response.headers
    except urllib.error.HTTPError as error:
        body = error.read(2048)
        try:
            message = json.loads(body).get("error", body.decode(errors="replace"))
        except ValueError:
            message = body.decode(errors="replace")
        raise RuntimeError(f"{path}: HTTP {error.code} {message}") from error


def replay(base, folder):
    record = json.loads((folder / "result.json").read_text())
    jpeg = (folder / "capture_sensor_original.jpg").read_bytes()
    expected_vector = struct.unpack("<128f", (folder / "output_fp32.bin").read_bytes())
    expected_sheet = (folder / "input_gray8.bin").read_bytes()
    roi = record["search_roi"]
    request(base, "/virtual/frame", data=jpeg, headers={"Content-Type": "image/jpeg"})
    status = json.loads(request(base, "/status")[0])
    session = status["session"]
    _, headers = request(base, "/capture", data=b"", headers={"X-Session": str(session)})
    frame = headers["X-Frame"]
    start = time.perf_counter()
    body, _ = request(base, "/infer", data=b"", headers={"X-Session": str(session), "X-Frame": frame,
                                                          "X-Search-Roi": ",".join(map(str, roi))})
    wall_s = time.perf_counter() - start
    result = json.loads(body)
    row = {"shot": folder.name, "jpeg_bytes": len(jpeg), "search_roi": roi, "detected": result.get("detected"),
           "virtual_inference_us": result.get("inference_us"), "board_inference_us": record.get("inference_us"),
           "virtual_wall_s": round(wall_s, 2)}
    if not result.get("detected"):
        row.update(match=False, reason=result.get("reason"))
        return row
    import base64
    vector = [float(v) for v in result["embedding"]]
    sheet = base64.b64decode(result["sheet_gray8"])
    board_det = record.get("crop_detection") or {}
    vector_bits_equal = struct.pack("<128f", *vector) == struct.pack("<128f", *expected_vector)
    max_abs = max(abs(a - b) for a, b in zip(vector, expected_vector))
    dot = sum(a * b for a, b in zip(vector, expected_vector))
    norm = math.sqrt(sum(a * a for a in vector)) * math.sqrt(sum(b * b for b in expected_vector))
    geometry_diff = {k: abs(result["detection"][k] - board_det[k]) for k in GEOMETRY if k in board_det}
    row.update(
        vector_bit_exact=vector_bits_equal, vector_max_abs_diff=max_abs, vector_cosine=dot / norm,
        sheet_equal=sheet == expected_sheet, sheet_mismatches=sum(a != b for a, b in zip(sheet, expected_sheet)),
        geometry_max_diff=max(geometry_diff.values()) if geometry_diff else None,
        valid_pixels_equal=result.get("valid_pixels") == record.get("valid_pixels"),
        virtual_psram_free=result.get("psram_free"), board_psram_free=record.get("psram_free"),
        virtual_psram_min_free=result.get("psram_min_free"), board_psram_min_free=record.get("psram_min_free"),
    )
    row["match"] = bool(vector_bits_equal and row["sheet_equal"] and row["valid_pixels_equal"])
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("shots", nargs="*", type=Path, help="shot folders (default: every real-board shot)")
    parser.add_argument("--host", default="127.0.0.1:18080")
    parser.add_argument("--out", type=Path, help="write the summary JSON here")
    args = parser.parse_args()
    folders = args.shots or sorted(p for p in SHOTS.iterdir() if p.is_dir() and not p.name.startswith(("DEMO_", "VBOARD_")))
    base = "http://" + args.host
    status = json.loads(request(base, "/status")[0])
    print(f"virtual board model_sha256={status['model_sha256'][:16]} selftest={status['selftest']['status']}", flush=True)
    rows = []
    for folder in folders:
        record = json.loads((folder / "result.json").read_text())
        if record.get("model_sha256") != status["model_sha256"]:
            rows.append({"shot": folder.name, "skipped": "taken with another model"})
            print(f"{folder.name}: skipped (other model)", flush=True)
            continue
        try:
            row = replay(base, folder)
        except Exception as error:  # report and continue with the next shot
            row = {"shot": folder.name, "match": False, "error": str(error)}
        rows.append(row)
        if "vector_bit_exact" in row:
            print(f"{folder.name}: vector bit-exact={row['vector_bit_exact']} sheet equal={row['sheet_equal']} "
                  f"geometry diff={row['geometry_max_diff']:.2g} psram_free virtual/board={row['virtual_psram_free']}/{row['board_psram_free']} "
                  f"inference virtual/board={row['virtual_inference_us'] / 1e3:.0f}/{row['board_inference_us'] / 1e3:.0f} ms", flush=True)
        else:
            print(f"{folder.name}: {row.get('error') or 'not detected: ' + str(row.get('reason'))}", flush=True)
    compared = [r for r in rows if "skipped" not in r]
    summary = {"virtual_model_sha256": status["model_sha256"], "shots": len(rows), "compared": len(compared),
               "all_match": all(r.get("match") for r in compared) and bool(compared),
               "matched": sum(1 for r in compared if r.get("match")), "rows": rows}
    print(f"matched {summary['matched']}/{summary['compared']} (skipped {len(rows) - len(compared)})")
    if args.out:
        args.out.write_text(json.dumps(summary, indent=1) + "\n")
    return 0 if summary["all_match"] else 1


if __name__ == "__main__":
    sys.exit(main())
