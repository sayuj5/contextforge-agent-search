"""Three-minute reproducible demo for ContextForge (agent-search/1).

Exits nonzero if results, outlines, slice IDs, or evidence content are incomplete.
"""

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
        if health.status_code != 200:
            print(f"ERROR: /health returned {health.status_code}", file=sys.stderr)
            return 1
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
        if find_resp.status_code != 200:
            print(f"ERROR: /find returned {find_resp.status_code}: {find_resp.text}", file=sys.stderr)
            return 1
        find_data = find_resp.json()
        results = find_data.get("results", [])
        if not results:
            print("ERROR: /find returned no results.", file=sys.stderr)
            return 1
        print(json.dumps(find_data, indent=2)[:1200])

        target_url = results[0]["url"]
        print(f"\n3. Calling POST /inspect on {target_url} ...")
        inspect_resp = client.post(
            "/inspect",
            json={"contract": CONTRACT, "url": target_url, "query": "tutorial"},
        )
        if inspect_resp.status_code != 200:
            print(f"ERROR: /inspect returned {inspect_resp.status_code}: {inspect_resp.text}", file=sys.stderr)
            return 1
        inspect_data = inspect_resp.json()
        outline = inspect_data.get("outline", [])
        if not outline:
            print("ERROR: /inspect returned an empty outline.", file=sys.stderr)
            return 1
        print(f"Outline entries: {len(outline)}, warnings: {inspect_data.get('warnings', [])}")

        slice_id = outline[0].get("slice_id")
        if not slice_id:
            print("ERROR: First outline entry is missing slice_id.", file=sys.stderr)
            return 1

        print(f"\n4. Calling POST /open for slice_id={slice_id} ...")
        open_resp = client.post(
            "/open",
            json={"contract": CONTRACT, "url": target_url, "slice_id": slice_id},
        )
        if open_resp.status_code != 200:
            print(f"ERROR: /open returned {open_resp.status_code}: {open_resp.text}", file=sys.stderr)
            return 1
        open_data = open_resp.json()
        if not open_data.get("content"):
            print("ERROR: /open returned empty content.", file=sys.stderr)
            return 1
        print(json.dumps(open_data, indent=2)[:1200])
    return 0


if __name__ == "__main__":
    sys.exit(main())
