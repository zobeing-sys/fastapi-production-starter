# Offline Discovery pipeline harness (Observation -> Promotion -> Verification -> Inference)

Research only. No network (all sockets blocked during the run), no blockchain collection, no
production database, no Follow/monitoring/Shadow/trading, nothing user-facing. Discovery code
is used unchanged (commit ac82ca8).

```bash
# ground-truth scenario (synthetic wallets, known answers)
python research/multichain_discovery/pipeline_test/offline_pipeline.py synthetic

# replay the collected evidence: works on a read-only COPY, source hash checked before/after
python research/multichain_discovery/pipeline_test/offline_pipeline.py replay \
    --source /tmp/discovery-live/research.sqlite
```

Reports go to `/tmp/discovery-pipeline/{synthetic,replay}-report.json`. Exit code 0 = PASS.

Stages: (1) observations from stored events only: same instrument and direction, strictly
after the nearest leader open/add, within 300 s (HL) / 120 s (Solana), same second never
counts; (2) promotion after 3 distinct leader trades; (3) offline verification: VERIFIED only
when the candidate's events are already stored, otherwise "pending collection"; coverage from
stored checkpoints; (4) inference with policy copy-inference-0.1.0-provisional.

Tests: `python -m pytest research/multichain_discovery/pipeline_test`.
