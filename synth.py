"""Synthetic orders and a hidden "true world" built from published ranges.

Courier outcome data is not public, so every outcome here is simulated. It shows the mechanism
(learning, decisions, profit), not real-world accuracy.
"""
import math
import random
from dataclasses import replace

from engine import ACTIONS, ADVANCES, NUDGE_MODE, Costs, Engine, Order

TRUTH = {  # hidden from the engine and deliberately different from its priors, so learning is visible
    "mode": {"cod": 0.27, "cod_confirmed": 0.16, "partial": 0.10, "prepaid": 0.045},
    "tier": {1: 0.7, 2: 1.0, 3: 1.3},
    "buyer": {"new": 1.3, "repeat": 0.45},
    "address": {"complete": 0.8, "incomplete": 2.0},
    "value_band": {"low": 0.85, "mid": 1.0, "high": 1.3},
    "accept": {  # chance the buyer says yes, by tier 1, 2, 3
        "confirm": (0.85, 0.8, 0.75),
        "prepaid_discount": (0.3, 0.2, 0.1),
        "partial_cod@49": (0.72, 0.65, 0.6),
        "partial_cod@99": (0.6, 0.5, 0.4),
        "partial_cod@149": (0.5, 0.38, 0.25),
        "address_fix": (0.6, 0.55, 0.5),
    },
}


def true_risk(order, mode):
    p = TRUTH["mode"][mode]
    for field in ("tier", "buyer", "address", "value_band"):
        p *= TRUTH[field][getattr(order, field)]
    return min(0.9, p)


def make_orders(n, seed=0):
    rng = random.Random(seed)
    for _ in range(n):
        yield Order(
            value=max(99, round(math.exp(rng.gauss(math.log(900), 0.6)), -1)),
            tier=rng.choices((1, 2, 3), (0.35, 0.35, 0.30))[0],
            buyer="new" if rng.random() < 0.6 else "repeat",
            address="incomplete" if rng.random() < 0.25 else "complete",
            payment="cod" if rng.random() < 0.65 else "prepaid",
        )


def outcome(order, action, ask_address, u, costs, advance=99):
    """What the buyer and courier do with one order. u = three uniform draws, shared across policies
    so every policy faces the same buyers (common random numbers)."""
    u_fix, u_accept, u_return = u
    t = order.tier - 1
    cost, fixed, accepted, mode = 0.0, None, None, order.payment
    if ask_address and order.address == "incomplete":
        cost += costs.message_cost
        fixed = u_fix < TRUTH["accept"]["address_fix"][t]
    shipped = replace(order, address="complete") if fixed else order
    if action != "ship":
        cost += costs.confirm_cost if action == "confirm" else costs.message_cost
        key = f"partial_cod@{advance}" if action == "partial_cod" else action
        accepted = u_accept < TRUTH["accept"][key][t]
        if accepted:
            mode = NUDGE_MODE[action]
        elif action != "prepaid_discount":  # no confirmation or no advance: seller cancels
            return {"profit": -cost, "accepted": False, "returned": None, "address_fixed": fixed}
    returned = u_return < true_risk(shipped, mode)
    discount = costs.discount(order.value) if action == "prepaid_discount" and accepted else 0
    adv = min(advance, order.value) if mode == "partial" else 0
    profit = -costs.loss(order.value, mode, adv) if returned else costs.gain(order.value, mode, discount, adv)
    return {"profit": profit - cost, "accepted": accepted, "returned": returned, "address_fixed": fixed}


def check_world(n=20000, seed=0):
    """The simulated world must reproduce the published aggregates before it is used for anything."""
    orders = list(make_orders(n, seed))
    mean = lambda xs: sum(xs) / len(xs)
    cod = mean([true_risk(o, "cod") for o in orders if o.payment == "cod"])
    prepaid = mean([true_risk(o, "prepaid") for o in orders if o.payment == "prepaid"])
    by_tier = {t: mean([true_risk(o, o.payment) for o in orders if o.tier == t]) for t in (1, 3)}
    ratio = by_tier[3] / by_tier[1]
    return {
        "cod_rto": round(cod, 3), "prepaid_rto": round(prepaid, 3), "tier3_vs_metro": round(ratio, 2),
        "checks": {
            "COD RTO within 23-37.5% (Meesho, ClickPost)": 0.23 <= cod <= 0.375,
            "Prepaid RTO within 3-8% (ClickPost 5.28%)": 0.03 <= prepaid <= 0.08,
            "Tier-3 vs metro RTO within 1.5-2.2x (ClickPost 1.82x)": 1.5 <= ratio <= 2.2,
        },
    }


def calibration(engine, n=5000, seed=99):
    """Engine's predicted COD risk against the hidden true risk, on orders it has never seen."""
    orders = [o for o in make_orders(n, seed) if o.payment == "cod"]
    rows = sorted(((engine.risk(o, "cod"), true_risk(o, "cod")) for o in orders), key=lambda r: r[0]["risk"])
    mae = sum(abs(e["risk"] - t) for e, t in rows) / len(rows)
    covered = sum(e["low"] <= t <= e["high"] for e, t in rows) / len(rows)
    size = len(rows) // 10
    bins = [{"predicted": round(sum(e["risk"] for e, _ in chunk) / len(chunk), 3),
             "true": round(sum(t for _, t in chunk) / len(chunk), 3)}
            for chunk in (rows[i * size:(i + 1) * size] for i in range(10))]
    return {"mean_abs_error": round(mae, 4), "interval_coverage": round(covered, 3), "deciles": bins}


def simulate(n=3000, seed=1, costs=None, engine=None):
    """Stream orders through CODSense (learning as it goes) and through fixed policies on the same buyers."""
    costs = costs or Costs()
    engine = engine or Engine(costs, seed=seed)
    rng = random.Random(seed + 1000)
    names = ["ship", "confirm", "prepaid_discount", "partial_cod", "codsense"]
    blank = lambda: {"orders": 0, "profit": 0.0, "returned": 0, "shipped": 0, "cancelled": 0}
    stats = {p: blank() for p in names}
    tiers = {p: {t: blank() | {"actions": dict.fromkeys(ACTIONS, 0), "advances": dict.fromkeys(ADVANCES, 0)}
                 for t in (1, 2, 3)} for p in ("ship", "codsense")}
    curve, cod_orders = [], 0

    def add(policy, r, order, action=None):
        rows = [stats[policy]] + ([tiers[policy][order.tier]] if policy in tiers and order.payment == "cod" else [])
        for s in rows:
            s["orders"] += 1
            s["profit"] += r["profit"]
            if r["returned"] is None:
                s["cancelled"] += 1
            else:
                s["shipped"] += 1
                s["returned"] += r["returned"]
        if action and len(rows) > 1:
            rows[1]["actions"][action] += 1

    for i, order in enumerate(make_orders(n, seed)):
        u = (rng.random(), rng.random(), rng.random())
        if order.payment != "cod":  # prepaid ships the same under every policy, and still teaches the engine
            r = outcome(order, "ship", False, u, costs)
            for p in names:
                add(p, r, order)
            engine.learn(order, "ship", returned=r["returned"])
        else:
            cod_orders += 1
            for p in names[:-1]:
                add(p, outcome(order, p, False, u, costs), order, p)
            d = engine.decide(order, sample=True)
            r = outcome(order, d["action"], d["ask_address"], u, costs, d["advance"])
            engine.learn(order, d["action"], r["accepted"], r["returned"], r["address_fixed"], d["advance"])
            add("codsense", r, order, d["action"])
            if d["action"] == "partial_cod":
                tiers["codsense"][order.tier]["advances"][d["advance"]] += 1
        if (i + 1) % max(1, n // 60) == 0 or i + 1 == n:
            curve.append({"orders": i + 1} | {p: round(stats[p]["profit"]) for p in names})

    for s in [*stats.values(), *(t for p in tiers.values() for t in p.values())]:
        s["profit"] = round(s["profit"])
        s["rto_rate"] = round(s["returned"] / max(1, s["shipped"]), 3)
        s["cancel_rate"] = round(s["cancelled"] / max(1, s["orders"]), 3)
    return {"orders": n, "cod_orders": cod_orders, "policies": stats, "by_tier": tiers,
            "codsense_actions": {a: sum(t["actions"][a] for t in tiers["codsense"].values()) for a in ACTIONS},
            "curve": curve, "engine": engine}


if __name__ == "__main__":
    import json

    print(json.dumps(check_world(), indent=2))
    fresh = Engine(seed=0)
    print("calibration before learning:", {k: v for k, v in calibration(fresh).items() if k != "deciles"})
    sim = simulate()
    engine = sim.pop("engine")
    print(json.dumps({k: v for k, v in sim.items() if k != "curve"}, indent=2))
    print("calibration after learning:", json.dumps(calibration(engine), indent=2))
