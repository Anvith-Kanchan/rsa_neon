#!/usr/bin/env python3
"""Generate short-lived API tokens and a SHA-256-only production registry."""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone


def main() -> None:
    now = datetime.now(timezone.utc)
    roles = [
        ("admin", "rsa-admin", None),
        ("dispatcher", "dispatcher-1", None),
        ("customer", "customer-rsa-101", "RSA-101"),
    ]
    registry = []
    one_time_secrets = []
    for role, subject, policy_id in roles:
        token = secrets.token_urlsafe(48)
        token_id = secrets.token_hex(8)
        item = {
            "token_id": token_id,
            "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "role": role,
            "subject": subject,
            "expires_at": (now + timedelta(days=90)).isoformat().replace("+00:00", "Z"),
        }
        if policy_id:
            item["policy_id"] = policy_id
        registry.append(item)
        one_time_secrets.append({"token_id": token_id, "role": role, "bearer_token": token})

    print("Production API_TOKENS_JSON (hashes only; store in your secret manager):")
    print(json.dumps({"tokens": registry}, separators=(",", ":")))
    print("\nONE-TIME BEARER TOKENS — copy to the intended clients now; they cannot be recovered from the registry:")
    for item in one_time_secrets:
        print(f'{item["role"]} ({item["token_id"]}): {item["bearer_token"]}')


if __name__ == "__main__":
    main()
