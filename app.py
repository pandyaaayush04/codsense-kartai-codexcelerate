"""CODSense API. Run: .venv/Scripts/uvicorn app:app --reload   then open http://127.0.0.1:8000/docs"""
import csv
import io
import itertools
import os
import random
from dataclasses import replace
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

import address
import synth
from engine import Costs, Engine, Order

env = Path(__file__).with_name(".env")  # GEMINI_API_KEY, GEMINI_MODEL, DATA_GOV_IN_KEY
if env.exists():
    for line in env.read_text(encoding="utf-8").splitlines():
        k, sep, v = line.partition("=")
        if sep and not k.strip().startswith("#"):
            os.environ.setdefault(k.strip(), v.strip().strip('"'))

app = FastAPI(title="CODSense", description="Recommends what to do with each COD order and shows the money behind it.")
state = {"engine": Engine(seed=7)}
decisions = {}  # order_id -> (order, decision, context); ponytail: in memory, lost on restart
ids = itertools.count(1)


class OrderIn(BaseModel):
    value: float = Field(gt=0, le=500_000, description="Order value in rupees", examples=[1450])
    payment: Literal["cod", "prepaid"] = "cod"
    buyer: Literal["new", "repeat"] = "new"
    pincode: str | None = Field(None, pattern=r"^[1-9]\d{5}$", examples=["845401"])
    tier: Literal[1, 2, 3] | None = Field(None, description="Used when no pincode is given")
    address: str | None = Field(None, max_length=500, examples=["Ward 4, Raxaul Bazar, Purvi Champaran"])
    lang: Literal["en", "hi"] = "en"


class OutcomeIn(BaseModel):
    order_id: int
    accepted: bool | None = Field(None, description="Did the buyer accept the nudge? Ignored for 'ship'")
    returned: bool | None = Field(None, description="true = came back (RTO), false = delivered, null = cancelled")
    address_fixed: bool | None = Field(None, description="Did the buyer send the missing address details?")


def evaluate(o: OrderIn):
    """Pincode lookup, address rules and the decision for one order. Shared by /decide and /batch."""
    place, tier, pin_error = None, o.tier or 2, None
    if o.pincode:
        try:
            place = address.lookup(o.pincode)
        except OSError as e:  # directory down: decide anyway, say the pincode was not checked
            pin_error = f"{e}; pincode not checked, tier {tier} assumed"
        if place:
            tier = place["tier"]
    checked_pin = o.pincode if o.pincode and not pin_error else None
    addr = address.check(o.address, checked_pin, place) if o.address is not None else None
    order = Order(value=o.value, tier=tier, buyer=o.buyer, payment=o.payment,
                  address=addr["status"] if addr else "complete")
    return order, place, pin_error, checked_pin, addr, state["engine"].decide(order)


@app.post("/decide")
def decide(o: OrderIn):
    order, place, pin_error, checked_pin, addr, decision = evaluate(o)
    if addr and decision["ask_address"]:
        addr["message"], addr["message_source"] = address.buyer_message(o.address, addr["missing"] + addr["problems"], o.lang)
    order_id = next(ids)
    decisions[order_id] = (order, decision, {"address": o.address, "pincode": checked_pin, "place": place,
                                             "pin_error": pin_error, "lang": o.lang})
    return payload(order_id, order, place, pin_error, addr, decision)


def next_step(order, decision):
    """What the buyer has to do next, in words, for the store's reply."""
    a, eng = decision["action"], state["engine"]
    if a == "partial_cod":
        return f"Please pay a ₹{decision['advance']} advance online; the rest is cash on delivery."
    if a == "prepaid_discount":
        return f"Pay online now and get ₹{eng.costs.discount(order.value)} off."
    if a == "confirm":
        return "Please reply YES to confirm your order so we can send it."
    return "We will pack and send your order now."


def payload(order_id, order, place, pin_error, addr, decision):
    return {"order_id": order_id, "order": order.__dict__ | {"value_band": order.value_band}, "pincode": place,
            "pincode_error": pin_error, "address_check": addr, "live_outcomes": len(state["engine"].history), **decision}


class ReplyIn(BaseModel):
    order_id: int
    text: str = Field(min_length=1, max_length=500, description="The buyer's WhatsApp reply, any language")


@app.post("/reply")
def reply(r: ReplyIn):
    """Read the buyer's reply with the LLM, re-check the address with the rules, and decide again."""
    if r.order_id not in decisions:
        raise HTTPException(404, "Unknown order_id")
    order, before, ctx = decisions[r.order_id]
    fields, full, source = address.parse_reply(ctx["address"], r.text)
    pin, place = ctx["pincode"], ctx["place"]
    if fields.get("pincode") and fields["pincode"] != pin:
        pin, place = fields["pincode"], address.lookup(fields["pincode"])
    addr = address.check(full, pin, place)
    engine = state["engine"]
    if order.address == "incomplete":  # the buyer answered the address request: learn whether it fixed it
        engine.learn(order, "ship", address_fixed=addr["status"] == "complete")
    order = replace(order, address=addr["status"], tier=place["tier"] if place else order.tier)
    decision = engine.decide(order)
    decisions[r.order_id] = (order, decision, ctx | {"address": full, "pincode": pin, "place": place})
    answer, answer_source = address.followup_message(full, addr["missing"] + addr["problems"],
                                                     next_step(order, decision), ctx.get("lang", "en"))
    return payload(r.order_id, order, place, ctx["pin_error"], addr, decision) | {"reply": {
        "fields": fields, "full_address": full, "source": source,
        "answer": answer, "answer_source": answer_source,
        "before": {"risk": before["risk"]["risk"], "label": before["label"], "expected_profit": before["expected_profit"]}}}


@app.post("/outcome")
def outcome(o: OutcomeIn):
    if o.order_id not in decisions:
        raise HTTPException(404, "Unknown order_id")
    order, decision, _ = decisions[o.order_id]
    state["engine"].learn(order, decision["action"], o.accepted, o.returned, o.address_fixed, decision["advance"])
    return {"learned": True, "live_outcomes": len(state["engine"].history), "now": state["engine"].decide(order)}


class BatchIn(BaseModel):
    csv: str = Field(max_length=300_000, description="CSV text with a header row")


BATCH_LIMIT = 500


@app.post("/batch")
def batch(b: BatchIn):
    """A whole day's orders from a CSV: a recommendation for every row, riskiest first, plus the totals."""
    rows = list(csv.DictReader(io.StringIO(b.csv.lstrip("\ufeff"))))
    if not rows:
        raise HTTPException(422, "The file has no rows. Put the column names in the first line.")
    if len(rows) > BATCH_LIMIT:
        raise HTTPException(422, f"Up to {BATCH_LIMIT} orders per file; this one has {len(rows)}.")
    results, errors = [], []
    for n, raw in enumerate(rows, start=2):  # line 1 is the header
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        try:
            o = OrderIn(value=row.get("value") or 0, payment=(row.get("payment") or "cod").lower(),
                        buyer=(row.get("buyer") or "new").lower(), pincode=row.get("pincode") or None,
                        tier=int(row["tier"]) if row.get("tier") else None, address=row.get("address") or None)
        except (ValueError, ValidationError) as e:
            errors.append({"line": n, "error": str(e).splitlines()[0] if not isinstance(e, ValidationError)
                           else "; ".join(f"{x['loc'][0]}: {x['msg']}" for x in e.errors())})
            continue
        order, place, pin_error, _, addr, d = evaluate(o)
        results.append({"line": n, "id": row.get("order_id") or row.get("id") or str(n - 1), "input": o.model_dump(),
                        "value": o.value, "payment": o.payment, "tier": order.tier,
                        "place": f"{place['district']}, {place['state']}" if place else None,
                        "risk": d["risk"]["risk"], "action": d["action"], "label": d["label"], "ask_address": d["ask_address"],
                        "expected_profit": d["expected_profit"], "as_is_profit": d.get("as_is_profit", d["expected_profit"])})
    results.sort(key=lambda r: -r["risk"])
    expected = sum(r["expected_profit"] for r in results)
    as_is = sum(r["as_is_profit"] for r in results)
    return {"orders": len(results), "errors": errors, "expected_profit": round(expected), "as_is_profit": round(as_is),
            "gain": round(expected - as_is), "address_requests": sum(r["ask_address"] for r in results),
            "actions": {a: sum(r["action"] == a for r in results) for a in ("ship", "confirm", "prepaid_discount", "partial_cod")},
            "rows": results}


class AttemptIn(BaseModel):
    order_id: int
    attempts: Literal[1, 3] = Field(1, description="1 = first failed attempt, 3 = three or more")


@app.post("/attempt")
def attempt(a: AttemptIn):
    """The courier reports a failed delivery attempt: Bayes' theorem raises the risk, then price the next step."""
    if a.order_id not in decisions:
        raise HTTPException(404, "Unknown order_id")
    order, decision, _ = decisions[a.order_id]
    return state["engine"].after_failed_attempt(order, decision["risk"]["risk"], a.attempts)


@app.get("/pincode/{pincode}")
def pincode(pincode: str):
    try:
        place = address.lookup(pincode)
    except OSError as e:
        raise HTTPException(503, str(e))
    if not place:
        raise HTTPException(404, "Not in the India Post directory")
    return place


class CostsIn(BaseModel):
    margin: float = Field(0.30, ge=0, le=0.95)
    shipping: float = Field(70, ge=0, le=1000)
    rto_loss: float = Field(350, ge=0, le=5000)
    discount_pct: float = Field(0.05, ge=0, le=0.5)
    confirm_cost: float = Field(3, ge=0, le=100)
    lost_buyer: float = Field(60, ge=0, le=5000, description="Future profit lost when a buyer walks away")


class SimulateIn(BaseModel):
    orders: int = Field(3000, ge=100, le=20_000)
    seed: int = 1
    costs: CostsIn = CostsIn()
    train_live: bool = Field(False, description="Load what the run learned into the live engine")


@app.post("/simulate")
def simulate(s: SimulateIn):
    """Synthetic orders through CODSense and fixed policies on the same buyers, with the seller's costs."""
    costs = Costs(**s.costs.model_dump())
    before = synth.calibration(Engine(costs))  # industry rates only, no delivery history
    result = synth.simulate(s.orders, s.seed, costs)
    engine = result.pop("engine")
    engine.refit()
    if s.train_live:
        engine.rng = random.Random(7)
        state["engine"] = engine
    return result | {"world_checks": synth.check_world(), "calibration": synth.calibration(engine),
                     "calibration_before": before,
                     "live_outcomes": len(state["engine"].history)}


@app.get("/costs")
def get_costs():
    return {k: getattr(state["engine"].costs, k) for k in CostsIn.model_fields}


@app.put("/costs")
def put_costs(c: CostsIn):
    """Apply a rule tried in the simulator to live decisions."""
    for k, v in c.model_dump().items():
        setattr(state["engine"].costs, k, v)
    return get_costs()


@app.get("/sample")
def sample(seed: int | None = None):
    """A random order from the synthetic generator, with a realistic address for its tier."""
    rng = random.Random(seed)
    o = next(synth.make_orders(1, rng.randrange(10**9)))
    pin, text = rng.choice(SAMPLE_ADDRESSES[o.tier][o.address])
    return {"value": o.value, "payment": o.payment, "buyer": o.buyer, "tier": o.tier, "pincode": pin, "address": text}


SAMPLE_ADDRESSES = {  # illustrative addresses, not real customers
    1: {"complete": [("400053", "Flat 304, Sea Breeze CHS, near Infiniti Mall, Andheri West, Mumbai"),
                     ("560034", "No. 12, 3rd Cross, opposite BDA Complex, Koramangala, Bengaluru")],
        "incomplete": [("110092", "Laxmi Nagar, Delhi"), ("600017", "T Nagar, Chennai")]},
    2: {"complete": [("302017", "Plot 45, Malviya Nagar, behind Gaurav Tower, Jaipur"),
                     ("226010", "House 7, Vipul Khand 2, near Patrakarpuram Chauraha, Gomti Nagar, Lucknow")],
        "incomplete": [("452001", "Rajwada, Indore"), ("641012", "Gandhipuram, Coimbatore")]},
    3: {"complete": [("845305", "House 22, Ward 4, Station Road, near Hanuman Mandir, Raxaul"),
                     ("509001", "H.No 3-41, Kothapet, opposite Govt School, Mahabubnagar")],
        "incomplete": [("845305", "Raxaul Bazar"), ("763002", "Main Road, Sunabeda")]},
}


@app.post("/reset")
def reset():
    state["engine"] = Engine(seed=7)
    decisions.clear()
    return {"reset": True, "costs": get_costs()}


app.mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True), name="static")
