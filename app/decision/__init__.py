"""FomoCopy V1 - shared Decision Engine foundations (Prompt 3, batch B1).

SHADOW ONLY. NO ORDERS. NO SIGNING. NO NETWORK.

Pure, deterministic building blocks shared by every future execution
adapter (Master Section 5): versioned policies, Capital Engine, Entry
Quality, Risk Engine and Order Sizing. Nothing in this package knows which
adapter will consume its output; the only execution mode that may be
persisted is ``SHADOW`` (enforced by database CHECK constraints).
"""
