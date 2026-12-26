#!/usr/bin/env python3
"""Dump all entities of an ESPHome device via its web_server SSE stream (/events).

Stdlib only. Host comes from argv or APOLLO_HOST (.env). If web_server auth is
enabled later, set APOLLO_WEB_USER / APOLLO_WEB_PASSWORD in .env (never hardcode).

    python3 apollo/tools/dump_entities.py [host] [--seconds 12] [--json out.json] [--md out.md]
"""
import argparse
import base64
import json
import os
import socket
import sys
import time
import urllib.request


def load_dotenv(path=".env"):
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main():
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("host", nargs="?", default=os.environ.get("APOLLO_HOST"))
    ap.add_argument("--seconds", type=float, default=12)
    ap.add_argument("--json")
    ap.add_argument("--md")
    a = ap.parse_args()
    if not a.host:
        ap.error("no host: pass it or set APOLLO_HOST")

    req = urllib.request.Request(f"http://{a.host}/events")
    user, pw = os.environ.get("APOLLO_WEB_USER"), os.environ.get("APOLLO_WEB_PASSWORD")
    if user and pw:
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode())

    seen, updates, deadline = {}, {}, time.time() + a.seconds
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            while time.time() < deadline:
                line = r.readline().decode(errors="replace")
                if not line.startswith("data:"):
                    continue
                try:
                    d = json.loads(line[5:])
                except ValueError:
                    continue
                if "id" in d:
                    seen.setdefault(d["id"], {}).update(d)
                    updates[d["id"]] = updates.get(d["id"], 0) + 1
    except (socket.timeout, TimeoutError):
        pass

    rows = []
    for k in sorted(seen):
        d = seen[k]
        rows.append(
            {
                "id": k,
                "name": d.get("name"),
                "state": d.get("state"),
                "uom": d.get("uom"),
                "entity_category": d.get("entity_category"),
                "updates_per_min": round((updates[k] - 1) * 60 / a.seconds, 1),
            }
        )
    if a.json:
        json.dump(rows, open(a.json, "w"), indent=1)
    out = ["| id | name | state | upd/min |", "|---|---|---|---|"]
    out += [f"| `{r['id']}` | {r['name'] or ''} | {r['state']} | {r['updates_per_min']} |" for r in rows]
    text = "\n".join(out) + "\n"
    if a.md:
        open(a.md, "w").write(
            f"# R_PRO-1 entity snapshot ({a.host}, {time.strftime('%Y-%m-%d %H:%M')})\n\n"
            f"Sampled {a.seconds:.0f}s. upd/min = state pushes seen (first one is the initial dump).\n\n" + text
        )
    else:
        sys.stdout.write(text)
    print(f"{len(rows)} entities", file=sys.stderr)


if __name__ == "__main__":
    main()
