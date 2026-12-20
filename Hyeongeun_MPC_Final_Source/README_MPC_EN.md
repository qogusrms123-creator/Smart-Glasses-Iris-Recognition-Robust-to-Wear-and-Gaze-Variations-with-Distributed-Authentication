# Team 14 · Three-party iris verification

**MPC module · Hyeon Geun Bae (배현근) · V10**

This guide covers `Hyeongeun_MPC_Final_Source.zip`. The glasses ask whether a new iris sample matches **one specified enrollment**. Three servers compute the answer together. Each holds only part of the protected template.

## Follow one request

1. **Prepare the sample.** The V10CAM firmware runs S1, S2 Lite and C2 on the ESP32-S3. Enrollment requires three usable frames out of three. Verification needs at least one. The device averages the usable embeddings and normalizes the result to a 128-dimensional unit vector.
2. **Encode the vector.** The device applies the keyed HD3 transform, multiplies each coordinate by 1,024 and rounds to the nearest integer. INT8 describes model inference. Q10 describes the numbers used for matching.
3. **Distribute shares.** For each integer x, the client chooses independent random 64-bit values a and b and computes `c = (x − a − b) mod 2⁶⁴`. A (GCP) gets (a, b), B (AWS) gets (b, c), and C (Azure) gets (c, a). Each party retains its enrollment shares and receives fresh probe shares for verification.
4. **Start the comparison.** The client obtains a session ticket and server nonces, signs the request, then prepares and reserves all three parties. Once all are ready, the parties run the MP-SPDZ circuit using `sy-rep-ring` over a 64-bit ring.
5. **Verify the result.** The client checks the server signatures, session and circuit hash. Approval requires three matching signed `COMPLETE` results with `ACCEPT`. A missing or conflicting reply prevents approval.

## How the circuit decides

The circuit checks that the overlapping share copies and session tags agree. In the default configuration, each vector must have 128 coordinates in [−1,024, 1,024] and a squared length within about 1% of 1,048,576.

| Code | Meaning | Condition |
|---|---|---|
| 1 | ACCEPT | Checks pass and the integer dot product is at least 719,557 |
| 0 | DENY | Checks pass but the dot product falls below 719,557 |
| −1 | ABORT | A consistency or input check fails |

Both vectors use Q10, so the dot product is scaled by 1,024². The cutoff corresponds to approximately 0.6862 for unit vectors. The cutoff alone does not establish a false acceptance rate for the final camera.

## Source map

Paths are relative to the extracted ZIP.

| File | What to inspect |
|---|---|
| `Programs/Source/iris_final.mpc` | Input checks, secret dot product, threshold and status output |
| `iris_common.py` | Share generation, serialization and the local reference calculation |
| `coordinator.py` | Session tickets |
| `party_node.py` | Enrollment storage, request handling, MPC invocation and signed results |
| `glass_client.py` | Python reference client and `judge_3of3` |
| `v10_device/src/iris_v10_proto.c` | Embedded request sequence and receipt checks |
| `v10_device/src/iris_v10_hd3.c` | Device-side template transform and Q10 encoding |

## Check the threshold locally

Extract the ZIP and run the following in Python 3 from the folder containing `iris_common.py`. The first synthetic probe equals the reference. The second is perpendicular to it. This checks the cutoff and integer arithmetic only. It uses no biometric data and does not run the servers.

```python
from pathlib import Path
import re

source = Path("Programs/Source/iris_final.mpc").read_text(encoding="utf-8")
cutoff = int(re.search(r"(?m)^THRESHOLD\s*=\s*(\d+)", source)[1])
assert cutoff == 719557
reference = [1024] + [0] * 127
for probe in ([1024] + [0] * 127, [0, 1024] + [0] * 126):
    score = sum(x * y for x, y in zip(reference, probe))
    print(score, "ACCEPT" if score >= cutoff else "DENY")
```

```text
1048576 ACCEPT
0 DENY
```

## What the measurements show

The team compared five probes with four enrollments from `v6_vectors.csv`. Q10 rounding preserved all 20 threshold decisions in that local replay. The replay omitted the keyed transform and server communication. The CSV lacks identity labels, so the result measures numerical agreement only. Live verification selects one enrollment per request.

## Deployment and privacy

- **Source review package.** The ZIP includes a reference client and an ESP-IDF component. Running the full system requires a configured MP-SPDZ cluster, device credentials, trusted public keys, the camera firmware and an enrolled template. The package uses example addresses.
- **Two circuit copies.** The submitted circuit (SHA-256 prefix `c1492947b46b`) outputs a status. The separate server snapshot under `MP-SPDZ/Programs/Source` (prefix `af72f49ea798`) also prints an operator score. The signed device response carries the decision without that score. These are source snapshots. Binary equivalence was not tested.
- **Trust boundary.** Two parties together can recover the protected vector. Keep them independently administered. The optional demonstration PC also receives the complete transformed vector when vector logging is enabled. Keep that mode isolated and exclude keys, raw vectors and logs from public releases.
