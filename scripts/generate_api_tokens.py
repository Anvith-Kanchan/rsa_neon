#!/usr/bin/env python3
"""Generate high-entropy API tokens for RSA Neon local or hosted deployments."""
from __future__ import annotations

import json
import secrets


def main() -> None:
    tokens = [
        {"token": secrets.token_urlsafe(36), "role": "admin", "subject": "rsa-admin"},
        {"token": secrets.token_urlsafe(36), "role": "dispatcher", "subject": "dispatcher-1"},
        {
            "token": secrets.token_urlsafe(36),
            "role": "customer",
            "subject": "customer-rsa-101",
            "policy_id": "RSA-101",
        },
    ]
    print("Copy this JSON into API_TOKENS_JSON in your .env file. Keep it secret:")
    print(json.dumps({"tokens": tokens}, separators=(",", ":")))


if __name__ == "__main__":
    main()
