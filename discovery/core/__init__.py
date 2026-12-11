"""Multi-chain wallet discovery and copy-relationship intelligence: RESEARCH PROTOTYPE.

Safety boundary (enforced by tests in ../tests/test_safety_boundaries.py):

* Standalone. Nothing here imports ``app.*`` and nothing in ``app/`` imports this package.
* Fixtures only. No network client, no RPC URL, no API key, no database connection to any
  FomoCopy database. Durable checkpoints use a local SQLite file chosen by the caller.
* Read-only by construction. There is no keypair type, no signing function and no transaction
  submission method. Solana tokens can never leave ``SHADOW_ONLY`` here.
* Not a production design commitment. Thresholds are PROPOSED values, not approved policy.
"""

PROTOTYPE_VERSION = "mcd-proto-0.1.0"
