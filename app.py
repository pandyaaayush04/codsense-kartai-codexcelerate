"""CODSense API. Run: .venv/Scripts/uvicorn app:app --reload   then open http://127.0.0.1:8000/docs"""
import itertools
import os
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

import address
import synth
from engine import Engine, Order

env = Path(__file__).with_name(".env")  # OPENAI_API_KEY, OPENAI_MODEL, DATA_GOV_IN_KEY
if env.exists():
    for line in env.read_text(encoding="utf-8").splitlines():
        k, sep, v = line.partition("=")
        if sep and not k.strip().startswith("#"):
            os.environ.setdefault(k.strip(), v.strip().strip('"'))

app = FastAPI(title="CODSense", description="Recommends what to do with each COD order and shows the money behind it.")
state = {"engine": Engine(seed=7)}
decisions = {}  # order_id -> (order, decision); ponytail: in memory, lost on restart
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


@app.post("/decide")
def decide(o: OrderIn):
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
    decision = state["engine"].decide(order)
    if addr and decision["ask_address"]:
        addr["message"], addr["message_source"] = address.buyer_message(o.address, addr["missing"] + addr["problems"], o.lang)
    order_id = next(ids)
    decisions[order_id] = (order, decision)
    return {"order_id": order_id, "order": order.__dict__ | {"value_band": order.value_band}, "pincode": place,
            "pincode_error": pin_error, "address_check": addr, **decision}


@app.post("/outcome")
def outcome(o: OutcomeIn):
    if o.order_id not in decisions:
        raise HTTPException(404, "Unknown order_id")
    order, decision = decisions[o.order_id]
    state["engine"].learn(order, decision["action"], o.accepted, o.returned, o.address_fixed)
    return {"learned": True, "risk_now": state["engine"].risk(order, "cod")}


@app.get("/pincode/{pincode}")
def pincode(pincode: str):
    try:
        place = address.lookup(pincode)
    except OSError as e:
        raise HTTPException(503, str(e))
    if not place:
        raise HTTPException(404, "Not in the India Post directory")
    return place


@app.get("/simulate")
def simulate(orders: int = Query(3000, ge=100, le=20_000), seed: int = 1, train_live: bool = False):
    """Run synthetic orders through CODSense and fixed policies. train_live=true loads what it learned into the live engine."""
    result = synth.simulate(orders, seed)
    engine = result.pop("engine")
    engine.refit()
    if train_live:
        state["engine"] = engine
    return result | {"world_checks": synth.check_world(), "calibration": synth.calibration(engine)}


@app.post("/reset")
def reset():
    state["engine"] = Engine(seed=7)
    decisions.clear()
    return {"reset": True}
