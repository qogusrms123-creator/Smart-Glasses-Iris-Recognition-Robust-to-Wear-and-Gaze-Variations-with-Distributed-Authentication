Team 14 | V10 MPC source | December 20 integration
This package is for source review. It does not include deployment credentials,
enrollment records, camera models, or a running MP-SPDZ cluster.

Programs/Source/iris_final.mpc is the exact circuit in the final client bundle.
The circuit and both Python reference comparisons use 719557 (Q10 dot product).
The cutoff was selected using FP32 C2 validation scores. Its operating point
on the integrated INT8 camera pipeline remains to be measured.

party_node.py was reconstructed from the original V10 server using the team's
patch_party.py, patch_lockout.py and patch_share_sweep.py, in that order.
SHA-256 prefixes: 9867ae08 -> 26707bc4 -> a48d5f15 -> 605849c4.
The final archive did not include a standalone copy of the deployed server.
coordinator.py and glass_client.py are the original V10 reference programs.
iris_common.py contains shared routines and the updated plaintext reference.
Deployment addresses have been replaced with documentation examples.

v10_device/ contains the team's ESP-IDF client component, including the C
protocol client and its dependencies. The component is part of the integrated
firmware. See third_party/monocypher-4.0.2/LICENCE.md for licensing.
