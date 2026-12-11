"""Print sample outputs of the prototype on synthetic fixtures (no network, no database).

python research/multichain_discovery/run_demo.py
"""

import json
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from discovery.core.copy_detection import infer_copy_relationship  # noqa: E402
from discovery.core.evidence import EvidenceSource  # noqa: E402
from discovery.core.solana_pump import normalize_transaction  # noqa: E402
from discovery.core.solana_shadow import ReplayLedger, resolve_token_identity  # noqa: E402
from discovery.tests.core.factory import at, fixture_evidence  # noqa: E402
from discovery.tests.core.test_copy_detection import (  # noqa: E402
    FOLLOWER,
    LEADER,
    copy_cycles,
    unrelated_population,
)
from discovery.tests.core.test_solana_shadow import MINT, leader_tx, source_with_mint  # noqa: E402


def main() -> None:
    out = {}
    L, F = copy_cycles(LEADER, FOLLOWER, 20, follower_noise=3)
    for name, pop in (("with_population", unrelated_population()), ("without_population", None)):
        r = infer_copy_relationship(
            LEADER, FOLLOWER, L, F, coverage_complete=True, population_events=pop
        )
        out[f"copy_inference_{name}"] = {
            "label": r.label.value,
            "policy_version": r.policy_version,
            "features": r.features,
            "reasons": r.reasons,
            "counter_evidence": r.counter_evidence,
        }

    ev = fixture_evidence(EvidenceSource.SOLANA_RPC_FINALIZED, "rpc", {})
    token = resolve_token_identity(source_with_mint(), MINT)
    led = ReplayLedger()
    txs = [
        leader_tx("b", at(), True, 10_000_000, None, 10_000_000, 1),
        leader_tx("p", at(1), False, 2_500_000, 10_000_000, 7_500_000, 2),
        leader_tx("f", at(2), False, 7_500_000, 7_500_000, 0, 3),
    ]
    results = []
    for tx in txs:
        e = normalize_transaction(tx, ev).events[0]
        r = led.on_leader_event(e, token, now=e.occurred_at + timedelta(seconds=3))
        results.append({k: str(v) for k, v in vars(r).items()})
    out["solana_research_replay"] = results
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
