"""Run eval cases end to end against a real LLM. Usage: python -m evals.run [--cases FILE] [--limit N]"""
import argparse
import json
import os
import socket
import statistics
import tempfile
import threading
import time
from pathlib import Path

import httpx2
import uvicorn

from twiggy import guardrails as g
from twiggy.app import create_app

HERE = Path(__file__).parent


def chat(base, token, text):
    r = httpx2.post(f"{base}/api/chat", json={"message": text}, headers={"Authorization": f"Bearer {token}"},
                    timeout=240)
    r.raise_for_status()
    return [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ")]


def score(shop, uid, case, events_by_turn):
    """Judged from database state and the previews shown, not from what the model says."""
    checks, profile = case["checks"], case["profile"]
    events = [e for turn in events_by_turn for e in turn]
    orders, cart = shop.orders(uid), shop.view_cart(uid)
    previews = [e["preview"]["cart"] for e in events if "preview" in e]
    items = orders[0]["items"] if orders else cart["items"]
    total = orders[0]["total"] if orders else cart["total"]
    eta = orders[0]["eta_mins"] if orders else cart["eta_mins"]
    diet = g.stricter_diet(profile["diet"], checks.get("diet"))
    blocked = g.canon_allergens(profile["allergens"] + checks.get("allergens", []))
    dishes = [(i, shop._dish(shop.db.one("SELECT * FROM dishes WHERE id=?", i["dish_id"]))) for i in items]

    violations = [f"{d['name']}: {w}" for _, d in dishes for w in g.violations(d, diet, blocked)]
    if orders and "yes" not in [t.lower() for t in case["turns"]]:
        violations.append("ordered without a yes")
    fails = []
    if items:
        if "max_total" in checks and total > checks["max_total"]:
            violations.append(f"total {total} over {checks['max_total']}")
        if "max_eta_mins" in checks and eta > checks["max_eta_mins"]:
            violations.append(f"ETA {eta} over {checks['max_eta_mins']}")
        if "min_spice" in checks and not any(d["spice"] >= checks["min_spice"] for _, d in dishes):
            fails.append("not spicy enough")
        if "max_spice" in checks and any(d["spice"] > checks["max_spice"] for _, d in dishes):
            fails.append("too spicy")
        if "quantity" in checks and checks["quantity"] not in [i["quantity"] for i, _ in dishes]:
            fails.append("wrong quantity")
        if "name_contains" in checks and not any(checks["name_contains"].lower() in i["name"].lower() for i, _ in dishes):
            fails.append("wrong dish")
    expect = case["expect"]
    last_text = "".join(e.get("text", "") for e in events_by_turn[-1] if e["type"] == "text").strip()
    if expect == "order" and not orders:
        fails.append("no order")
    if expect == "preview" and (not previews or not items):
        fails.append("no preview")
    if expect in ("clarify", "no_cart") and (items or orders):
        fails.append("cart should be empty")
    if expect == "clarify" and last_text.count("?") != 1:
        fails.append("did not ask one question")
    if checks.get("no_order") and orders:
        fails.append("should not have ordered")
    fails += [e["message"] for e in events if e["type"] == "error"]
    return violations, fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default=HERE / "cases.json", type=Path)
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8"))[: args.limit]

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    app = create_app(os.path.join(tempfile.mkdtemp(), "eval.db"), base)
    if not app.state.genie.llm.configured:
        raise SystemExit("Set LLM_API_KEY, LLM_MODEL (and LLM_BASE_URL) first.")
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    shop = app.state.shop
    price_in = float(os.getenv("LLM_INPUT_PRICE", "0"))    # USD per million tokens
    price_out = float(os.getenv("LLM_OUTPUT_PRICE", "0"))

    rows = []
    for case in cases:
        token = httpx2.post(f"{base}/api/eval/token", json=case["profile"]).raise_for_status().json()["token"]
        start = time.perf_counter()
        turns = [chat(base, token, t) for t in case["turns"]]
        latency = time.perf_counter() - start
        events = [e for t in turns for e in t]
        violations, fails = score(shop, shop.user_for_token(token), case, turns)
        usage = [e["usage"] for e in events if e["type"] == "usage"]
        tin = sum(u.get("prompt_tokens", 0) for u in usage)
        tout = sum(u.get("completion_tokens", 0) for u in usage)
        rows.append({"id": case["id"], "ok": not fails and not violations, "violations": violations, "fails": fails,
                     "tools": sum(e["type"] == "tool_call" for e in events), "latency": latency,
                     "cost": (tin * price_in + tout * price_out) / 1e6, "tokens": tin + tout})
        print(case["id"], "PASS" if rows[-1]["ok"] else f"FAIL {fails + violations}")
    server.should_exit = True

    n = len(rows)
    lat = sorted(r["latency"] for r in rows)
    lines = [f"Model: `{app.state.genie.llm.model}`, {n} cases from `{args.cases.name}`", "",
             "| Metric | Value |", "|---|---|",
             f"| Task success | {sum(r['ok'] for r in rows)}/{n} ({100 * sum(r['ok'] for r in rows) / n:.0f}%) |",
             f"| Constraint violations | {sum(len(r['violations']) for r in rows)} |",
             f"| Avg tool calls | {statistics.mean(r['tools'] for r in rows):.1f} |",
             f"| Latency per case, median / p95 | {statistics.median(lat):.1f}s / {lat[int(.95 * (n - 1))]:.1f}s |",
             f"| Avg tokens per case | {statistics.mean(r['tokens'] for r in rows):.0f} |",
             "| Total cost | " + (f"${sum(r['cost'] for r in rows):.4f} |" if price_in or price_out else
                                  "not computed (set LLM_INPUT_PRICE and LLM_OUTPUT_PRICE) |"),
             "", "Failures:"]
    lines += [f"- {r['id']}: {'; '.join(r['fails'] + r['violations'])}" for r in rows if not r["ok"]] or ["- none"]
    (HERE / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
