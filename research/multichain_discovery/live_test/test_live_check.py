"""Tests for the live-check Helius URL input handling. No network, synthetic keys only."""

import importlib.util
import json
import pathlib

import pytest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("live_check", HERE / "live_check.py")
lc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lc)

KEY = "1a2b3c4d-1111-2222-3333-444455556666"  # synthetic
URL = f"https://mainnet.helius-rpc.com/?api-key={KEY}"


def ok(raw):
    return lc.inspect_helius_url(raw)


def test_valid_url_and_summary_never_contains_key():
    info = ok(URL)
    assert info["ok"] and info["clean"] == URL and not info["trimmed"]
    pub = lc.public_summary(info)
    assert KEY not in json.dumps(pub) and pub["key_length"] == 36 and pub["key_shape"] == "uuid"
    assert ok("https://mainnet.helius-rpc.com?api-key=" + KEY)["ok"]


@pytest.mark.parametrize("raw", [
    URL + "\r", URL + "\t", "  " + URL + " \n", "\x1b[200~" + URL + "\x1b[201~",
    "\x1b[200~" + URL + "\x1b[201~\r\n",
])
def test_surrounding_whitespace_and_paste_markers_are_trimmed(raw):
    info = ok(raw)
    assert info["ok"] and info["trimmed"] and info["clean"] == URL


@pytest.mark.parametrize("raw, word", [
    (URL.replace("api-key=", "api-key=\t"), "tab"),
    (URL[:20] + "\r" + URL[20:], "carriage return"),
    (URL[:20] + " " + URL[20:], "space"),
    (URL[:20] + "\x1b" + URL[20:], "escape"),
    (URL[:20] + "\x00" + URL[20:], "U+0000"),
    (URL + "​", "non-ASCII"),
    ("​" + URL, "non-ASCII"),
])
def test_internal_whitespace_control_and_invisible_chars_are_rejected(raw, word):
    info = ok(raw)
    assert not info["ok"] and info["clean"] is None
    assert word in " ".join(info["problems"])


@pytest.mark.parametrize("raw, word", [
    (None, "empty"), ("", "empty"), ("   ", "https"),
    (URL.replace("https", "http"), "https"),
    (URL.replace("mainnet", "devnet"), "host"),
    ("https://example.com/?api-key=" + KEY, "host"),
    (URL + "&cluster=x", "unexpected query"),
    (URL + "&api-key=" + KEY, "exactly one"),
    ("https://mainnet.helius-rpc.com/?api-key=", "empty"),
    ("https://mainnet.helius-rpc.com/", "exactly one"),
    ("https://mainnet.helius-rpc.com/v0/?api-key=" + KEY, "path"),
    ("https://u:p@mainnet.helius-rpc.com/?api-key=" + KEY, "user"),
    ("https://mainnet.helius-rpc.com:8443/?api-key=" + KEY, "port"),
    (URL + "#x", "fragment"),
    ("https://mainnet.helius-rpc.com/?api-key=ab%20cd", "unexpected characters"),
])
def test_malformed_urls_are_rejected(raw, word):
    info = ok(raw)
    assert not info["ok"], raw
    assert word in " ".join(info["problems"]), info["problems"]


def test_non_uuid_key_is_allowed_but_flagged():
    info = ok("https://mainnet.helius-rpc.com/?api-key=abcDEF123")
    assert info["ok"] and info["key_shape"] == "other"


def test_valid_env_value_is_used_without_prompt(monkeypatch):
    monkeypatch.setenv("HELIUS_RPC_URL", URL + "\r")
    out = []
    got = lc.obtain_helius_url(prompt=lambda p: pytest.fail("must not prompt"), out=out.append)
    assert got == URL
    assert KEY not in "".join(out)


def test_invalid_env_value_is_ignored_and_reprompted(monkeypatch):
    monkeypatch.setenv("HELIUS_RPC_URL", URL.replace("api-key=", "api-key=\t"))
    out, answers = [], iter(["  ", URL])
    got = lc.obtain_helius_url(prompt=lambda p: next(answers), out=out.append)
    assert got == URL
    assert "HELIUS_RPC_URL" not in lc.os.environ  # bad value removed from this process
    text = "".join(out)
    assert KEY not in text and "tab" in text and "ignored" in text


def test_three_bad_inputs_give_up(monkeypatch):
    monkeypatch.delenv("HELIUS_RPC_URL", raising=False)
    calls = []
    got = lc.obtain_helius_url(prompt=lambda p: calls.append(p) or "nope", out=lambda s: None)
    assert got is None and len(calls) == 3
    assert "hidden" in calls[0]


def test_redact_hides_raw_input_with_tab_after_inspection():
    raw = "https://mainnet.helius-rpc.com/?api-key=\tSECRETKEYVALUE123"
    lc.inspect_helius_url(raw)
    assert "SECRETKEYVALUE123" not in lc.redact(f"InvalidURL: {raw!r} and {raw}")


def test_auth_hint_for_401():
    assert "unset HELIUS_RPC_URL" in lc.auth_hint("RuntimeError: RPC HTTP 401")
    assert lc.auth_hint("RPC HTTP 500") is None


def test_solana_step_stops_before_any_rpc_on_bad_url(monkeypatch, tmp_path, capsys):
    from discovery.clients import solana_rpc

    monkeypatch.setattr(lc, "WORKDIR", tmp_path)
    monkeypatch.setattr(lc, "EVIDENCE", tmp_path / "evidence.jsonl")
    monkeypatch.setattr(lc, "require_safe", lambda step: None)
    monkeypatch.setenv("HELIUS_PLAN_MONTHLY_CREDITS", "1000000")
    monkeypatch.setenv("HELIUS_RPC_URL", "https://mainnet.helius-rpc.com/?api-key=\tBADKEY12345")
    monkeypatch.setattr(lc.getpass, "getpass", lambda p: "\x1b[200~still bad\x1b[201~")
    monkeypatch.setattr(solana_rpc, "_http_transport",
                        lambda *a: pytest.fail("no RPC request may be made"))

    class Args:
        wallet = ["11111111111111111111111111111111"]
        page_limit = 1
        max_windows = 0

    with pytest.raises(SystemExit) as exc:
        lc.solana(Args())
    assert exc.value.code == 3
    out = capsys.readouterr().out + (tmp_path / "evidence.jsonl").read_text()
    assert "BADKEY12345" not in out and "no valid Helius" in out


def test_shell_script_never_echoes_or_traces_the_url():
    sh = (HERE / "run_live_check.sh").read_text()
    assert "set +x" in sh
    assert "read -rs" not in sh  # input now goes through getpass + validation in Python
    for line in sh.splitlines():
        if "HELIUS_RPC_URL" in line and not line.lstrip().startswith("#"):
            assert "echo" not in line and "printf" not in line, line
