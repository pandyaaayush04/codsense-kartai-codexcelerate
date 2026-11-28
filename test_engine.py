"""Self-check, no network. Run: .venv/Scripts/python test_engine.py"""
from address import check, tier
from engine import Engine, Order
from synth import calibration, check_world, simulate

fresh = Engine(seed=0)
base = Order(1000)

# Priors follow the published direction before any data
assert fresh.risk(Order(1000, tier=3))["risk"] > fresh.risk(Order(1000, tier=1))["risk"]
assert fresh.risk(Order(1000, payment="prepaid"))["risk"] < fresh.risk(base)["risk"] / 4
assert fresh.risk(Order(1000, buyer="repeat"))["risk"] < fresh.risk(base)["risk"]

# Low risk ships, high risk gets a nudge, and the explanation names the drivers
assert fresh.decide(Order(800, tier=1, buyer="repeat"))["action"] in ("ship", "prepaid_discount")
risky = fresh.decide(Order(1450, tier=3, address="incomplete"))
assert risky["action"] != "ship" and risky["ask_address"]
assert {r["factor"] for r in risky["risk"]["reasons"]} >= {"incomplete address", "tier-3 pincode"}

# Learning moves the estimate toward what was observed and narrows the range
e = Engine(seed=0)
before = e.risk(base)
for i in range(300):
    e.learn(base, "ship", returned=i % 2 == 0)  # 50% returns
after = e.risk(base)
assert after["risk"] > before["risk"] + 0.1
assert after["high"] - after["low"] < before["high"] - before["low"]

# The simulated world reproduces the published aggregates
assert all(check_world()["checks"].values()), check_world()

# Over a stream of orders CODSense beats shipping everything as COD and every fixed nudge, and gets calibrated
sim = simulate(3000, seed=1)
engine = sim.pop("engine")
engine.refit()
profits = {k: v["profit"] for k, v in sim["policies"].items()}
assert profits["codsense"] == max(profits.values()), profits
assert calibration(engine)["mean_abs_error"] < calibration(Engine(seed=0))["mean_abs_error"]

# Address rules
assert check("Flat 12, Shanti Apartments, near Hanuman Mandir, Patna 800001", "800001", {"x": 1})["status"] == "complete"
bad = check("Raxaul Bazar 845438", "845401", {"x": 1})
assert set(bad["missing"]) == {"house or flat number", "a nearby landmark"} and bad["problems"]
assert check("House 4, Gandhi Chowk ke paas, Raxaul", None)["missing"] == []
assert (tier("MUMBAI", "MAHARASHTRA"), tier("JAIPUR", "RAJASTHAN"), tier("PURBA CHAMPARAN", "BIHAR")) == (1, 2, 3)
assert tier("NEW DELHI", "DELHI") == 1

print("ok", profits)
