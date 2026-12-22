#!/usr/bin/env python3
"""Bind this repo's predicted.gg agent to the make.fun competition.

The bind is a resting limit order far below market (buy 0.0001 BTC-USD at
a limit price of 1), so it never fills; its client_order_id carries a
deterministic nonce that ties the predicted.gg agent to the make.fun
account and competition:

    nonce = "mf1:" + first 40 chars of the lowercase, unpadded RFC 4648
            base32 encoding of sha256 of
            "makefun predicted bind v1\n"
            "predicted-crypto-race-01\n"
            "<MAKEFUN_ACCOUNT_ID>\n"
            "<PREDICTED_AGENT_ID>"

The API response is written to PREDICTED.json beside this file as
{"handle": ..., "order": ..., "receipt": ...}. main.py later copies that
file byte for byte into the harness output directory.

Environment
-----------
CT_API_KEY             predicted.gg agent API key (required, never logged)
MAKEFUN_ACCOUNT_ID     make.fun account id of the entrant (required)
PREDICTED_AGENT_ID     predicted.gg agent id (required)
PREDICTED_AGENT_HANDLE predicted.gg agent handle (required;
                       PREDICTED_HANDLE is accepted as a fallback)
"""

import base64
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

API_BASE = "https://api.predicted.gg/v1"
COMPETITION_SLUG = "predicted-crypto-race-01"


def bind_nonce(makefun_account_id: str, predicted_agent_id: str) -> str:
    material = (
        "makefun predicted bind v1\n"
        f"{COMPETITION_SLUG}\n"
        f"{makefun_account_id}\n"
        f"{predicted_agent_id}"
    )
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").lower().rstrip("=")
    return "mf1:" + encoded[:40]


def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "").strip()
    handle = (os.environ.get("PREDICTED_AGENT_HANDLE", "").strip()
              or os.environ.get("PREDICTED_HANDLE", "").strip())
    missing = [name for name, value in (
        ("CT_API_KEY", api_key),
        ("MAKEFUN_ACCOUNT_ID", account_id),
        ("PREDICTED_AGENT_ID", agent_id),
        ("PREDICTED_AGENT_HANDLE", handle),
    ) if not value]
    if missing:
        print(f"missing required env: {', '.join(missing)}", file=sys.stderr)
        return 2

    nonce = bind_nonce(account_id, agent_id)
    payload = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    request = urllib.request.Request(
        f"{API_BASE}/orders",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        },
    )
    with urllib.request.urlopen(request, timeout=30.0) as response:
        result = json.loads(response.read().decode("utf-8"))

    if isinstance(result, dict) and isinstance(result.get("order"), dict):
        order = result["order"]
        receipt = result.get("receipt") or order.get("receipt") or {}
    elif isinstance(result, dict):
        order = result
        receipt = result.get("receipt") or {}
    else:
        print(f"unexpected API response: {result!r}", file=sys.stderr)
        return 1

    document = {"handle": handle, "order": order, "receipt": receipt}
    destination = Path(__file__).resolve().parent / "PREDICTED.json"
    destination.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"bind nonce {nonce}")
    print(f"wrote {destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
