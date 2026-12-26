"""Three-minute reproducible demo for ContextForge (agent-search/1)."""

from __future__ import annotations

import json
import sys

import httpx

BASE_URL = "http://127.0.0.1:8787"
CONTRACT = "agent-search/1"


def main() -> int:
    with httpx.Client(base_url=BASE_URL, timeout=15.0) as client:
        print("1. Checking /health ...")
        health = client.get("/health")
        print(json.dumps(health.json(), indent=2))

        print("\n2. Calling POST /find (role=developer, freshness=365d) ...")
        find_resp = client.post(
            "/find",
            json={
                "contract": CONTRACT,
                "query": "FastAPI documentation",
                "role": "developer",
                "freshness": {"max_age_days": 365},
                "source": None,
            },
        )
        print(f"Status: {find_resp.status_code}")
        find_data = find_resp.json()
        print(json.dumps(find_data, indent=2)[:1200])

        results = find_data.get("results", [])
        if not results:
            print("No live results returned (offline or rate-limited).")
            return 0

        target_url = results[0]["url"]
        print(f"\n3. Calling POST /inspect on {target_url} ...")
        inspect_resp = client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": target_url, "query": "tutorial"},
        )
        print(f"Status: {inspect_resp.status_code}")
        inspect_data = inspect_resp.json()
        outline = inspect_data.get("outline", [])
        print(f"Outline entries: {len(outline)}, warnings: {inspect_data.get('warnings', [])}")
        if not outline:
            return 0

        slice_id = outline[0]["slice_id"]
        print(f"\n4. Calling POST /open for slice_id={slice_id} ...")
        open_resp = client.post(
            "/open",
            json={"contract": CONTRACT, "url": target_url, "slice_id": slice_id},
        )
        print(f"Status: {open_resp.status_code}")
        print(json.dumps(open_resp.json(), indent=2)[:1200])
    return 0


if __name__ == "__main__":
    sys.exit(main())
