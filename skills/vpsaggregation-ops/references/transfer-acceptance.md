# Large-transfer acceptance

Use this workflow only for read-only readiness diagnosis or for reports that an authorized operator has already exported. Do not start, pause, resume, cancel, or retry a transfer.

## Before a run

Require distinct evidence for both endpoints:

- the Provider and Consumer each have one active Headscale identity in the same trust domain;
- current data-plane status reports the required Provider/Consumer mode from the live process generation;
- the manifest and Provider inventory refer to the exact content hash and are not expired;
- the Consumer target volume has the requested length plus a safety margin;
- a single-Provider test pool fixes the source for a fair one-thread versus multi-thread comparison.

`nodes`, `pools`, and aggregate `transfers` output cannot prove these conditions. Report missing detail as a blocker; never infer eligibility from node roles or health.

## Accepting a completed run

For both the one-thread and multi-thread reports, require:

1. `success=true`, identical `bytes_transferred`, and the same requested object/range.
2. `actual_hash == content_hash` and `full_hash_verified=true` for a full-object run.
3. Every used endpoint reports `transport_mode=tailscale_localapi`, `overlay_provider=headscale`, `path_type=overlay`, and `identity_verification=pre_and_post_dial`.
4. Expected and observed Provider peer ID, Consumer peer ID, and Overlay address match.
5. The measured throughput comparison uses the same source, destination, object, range, path class, and test window. State the one-thread and multi-thread Mbit/s and their ratio.
6. A recovery run records at least one resumed verified chunk and finishes with the same final hash.

Do not describe `single_provider_range` as a direct network path. Direct versus DERP requires separate path telemetry captured during the run. Do not claim that QoS cannot reduce speed; report the tested load, loss, RTT/path changes, and confidence instead.

## 500 GiB boundary

A sparse or deterministic logical object proves only 64-bit size, planner, Range, and capacity boundaries. It is not throughput evidence. Accept a physical 500 GiB transfer only when the Provider publishes authoritative hashes for every planned chunk, unchanged files do not get rehashed every inventory interval, checkpoint persistence remains bounded, and the Consumer capacity gate passes. Otherwise stop at logical-object and sampled-Range validation.

## Reporting

Separate facts into:

- readiness evidence;
- integrity and recovery evidence;
- transport-identity evidence;
- one-thread and multi-thread measurements;
- direct/DERP path evidence;
- missing telemetry and claims that therefore remain unproven.
