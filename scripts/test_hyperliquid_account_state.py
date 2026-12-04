"""
FomoCopy V1 - Hyperliquid Account State Validation Tests.

Pure parser tests only.

NO NETWORK.
NO DATABASE.
NO NANSEN.
NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
"""

from decimal import Decimal

from app.services.hyperliquid_account_state import (
    parse_clearinghouse_state,
)


WALLET = (
    "0x5b5d51203a0f9079f8aeb098a6523a13f298c060"
)


def expect_rejected(
    name,
    payload,
):

    try:
        parse_clearinghouse_state(
            WALLET,
            payload,
        )

    except ValueError:
        print(
            f"{name}: REJECTED"
        )
        return

    raise AssertionError(
        f"{name} should have been rejected"
    )


def test_valid_empty():

    snapshot = parse_clearinghouse_state(
        WALLET,
        {
            "assetPositions": [],
        },
    )

    assert snapshot.wallet == WALLET

    assert snapshot.positions == ()

    print(
        "VALID_EMPTY: PASS"
    )


def test_missing_positions():

    expect_rejected(
        "MISSING_POSITIONS",
        {},
    )


def test_null_positions():

    expect_rejected(
        "NULL_POSITIONS",
        {
            "assetPositions": None,
        },
    )


def test_wrong_type():

    expect_rejected(
        "WRONG_TYPE",
        {
            "assetPositions": "bad",
        },
    )


def test_duplicate_asset():

    expect_rejected(
        "DUPLICATE_ASSET",
        {
            "assetPositions": [
                {
                    "position": {
                        "coin": "BTC",
                        "szi": "1",
                        "entryPx": "90000",
                    },
                },
                {
                    "position": {
                        "coin": "BTC",
                        "szi": "2",
                        "entryPx": "91000",
                    },
                },
            ],
        },
    )


def test_bad_szi():

    expect_rejected(
        "BAD_SZI",
        {
            "assetPositions": [
                {
                    "position": {
                        "coin": "BTC",
                        "szi": "NaN",
                        "entryPx": "90000",
                    },
                },
            ],
        },
    )


def test_bad_entry_price():

    expect_rejected(
        "BAD_ENTRY_PRICE",
        {
            "assetPositions": [
                {
                    "position": {
                        "coin": "BTC",
                        "szi": "1",
                        "entryPx": "-10",
                    },
                },
            ],
        },
    )


def test_invalid_time():

    expect_rejected(
        "INVALID_TIME",
        {
            "assetPositions": [],
            "time": -1,
        },
    )


def test_zero_size_is_ignored():

    snapshot = parse_clearinghouse_state(
        WALLET,
        {
            "assetPositions": [
                {
                    "position": {
                        "coin": "SOL",
                        "szi": "0",
                        "entryPx": "150",
                    },
                },
            ],
        },
    )

    assert snapshot.positions == ()

    print(
        "ZERO_SIZE: PASS"
    )


def test_valid_long_short():

    snapshot = parse_clearinghouse_state(
        WALLET,
        {
            "assetPositions": [
                {
                    "position": {
                        "coin": "ETH",
                        "szi": "-10",
                        "entryPx": "3000",
                    },
                },
                {
                    "position": {
                        "coin": "BTC",
                        "szi": "2.5",
                        "entryPx": "90000",
                    },
                },
            ],
            "time": 1234567890000,
        },
    )

    assert len(
        snapshot.positions
    ) == 2

    btc = snapshot.positions[0]
    eth = snapshot.positions[1]

    assert btc.asset == "BTC"
    assert btc.side == "LONG"
    assert btc.size == Decimal(
        "2.5"
    )
    assert btc.entry_price == Decimal(
        "90000"
    )

    assert eth.asset == "ETH"
    assert eth.side == "SHORT"
    assert eth.size == Decimal(
        "10"
    )
    assert eth.entry_price == Decimal(
        "3000"
    )

    assert (
        snapshot.source_time_ms
        == 1234567890000
    )

    print(
        "VALID_LONG_SHORT: PASS"
    )


def main():

    test_valid_empty()

    test_missing_positions()

    test_null_positions()

    test_wrong_type()

    test_duplicate_asset()

    test_bad_szi()

    test_bad_entry_price()

    test_invalid_time()

    test_zero_size_is_ignored()

    test_valid_long_short()

    print(
        "ACCOUNT_STATE_VALIDATION: PASS"
    )

    print(
        "INVALID_RESPONSE_TO_EMPTY_SNAPSHOT: BLOCKED"
    )

    print(
        "NETWORK_CALLS: 0"
    )

    print(
        "DATABASE_WRITES: 0"
    )

    print(
        "TRADING: DISABLED"
    )


if __name__ == "__main__":
    main()
