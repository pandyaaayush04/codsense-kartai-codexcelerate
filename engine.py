"""CODSense engine: Bayesian return-to-origin (RTO) risk per order, and the action with the highest expected profit.

[A] marks our assumptions (editable). Everything else is a published number, sources in README.
"""
import math
import random
from dataclasses import dataclass, replace

COD_RTO = 0.30  # [A] between Meesho ~23% and ClickPost 37.5% for COD orders
MODE_RTO = {  # root RTO rate per way the parcel ships; real outcomes take over from these quickly
    "cod": COD_RTO,
    "cod_confirmed": COD_RTO * 0.7,  # [A] buyer confirmed on WhatsApp before dispatch
    "partial": COD_RTO * 0.45,  # [A] buyer paid an advance
    "prepaid": COD_RTO * 5.28 / 37.51,  # ClickPost FY2026: prepaid 5.28% vs COD 37.51%
}
FACTORS = [  # (order field, prior multiplier per value, reason label)
    ("tier", {1: 6.6 / 9.3, 2: 1.0, 3: 12.0 / 9.3}, "tier-{} pincode"),  # ClickPost: tier-3 12.0% vs metro 6.6%; tier-2 [A] midpoint
    ("buyer", {"new": 1.15, "repeat": 0.6}, "{} buyer"),  # [A]
    ("address", {"complete": 0.9, "incomplete": 1.4}, "{} address"),  # [A]; address failure is 18-26% of RTOs (ClickPost)
    ("value_band", {"low": 0.9, "mid": 1.0, "high": 1.2}, "{} order value"),  # [A]
]
# Prior strength: the mode base is worth 50 orders, each factor 15 expected returns. Data outweighs them fast.
BASE_WEIGHT, FACTOR_WEIGHT = 50, 15
ACCEPT_PRIOR = {  # [A] Beta(yes, no): how often buyers say yes to each nudge
    "confirm": (8.5, 1.5),
    "prepaid_discount": (2.5, 7.5),
    "partial_cod@49": (7.0, 3.0),  # smaller advance: more buyers say yes
    "partial_cod@99": (6.0, 4.0),
    "partial_cod@149": (5.0, 5.0),
    "address_fix": (6.0, 4.0),
}
# After dispatch: a failed delivery attempt is strong evidence that the parcel will come back (Bayes' theorem).
FAILED_GIVEN_RTO = 0.97  # ClickPost: 97% of RTOs start with a failed delivery attempt
FAILED_GIVEN_DELIVERED = 0.12  # [A] share of delivered parcels that also had a failed attempt
RTO_AFTER_3_ATTEMPTS = 0.885  # ClickPost: 88.5% of orders with 3+ failed attempts end as RTO
FOLLOW_UPS = {  # [A] label, cost, chance the buyer responds, risk multiplier when they do
    "retry": ("Let the courier try again", 0, 0.0, 1.0),
    "call": ("Call the buyer, then re-attempt", 5, 0.6, 0.5),
    "whatsapp": ("WhatsApp for a location pin and a time slot", 1, 0.45, 0.6),
}
ADVANCES = (49, 99, 149)  # [A] advance amounts CODSense chooses between, learned per city tier
NUDGE_MODE = {"confirm": "cod_confirmed", "prepaid_discount": "prepaid", "partial_cod": "partial"}
ACTIONS = ["ship", *NUDGE_MODE]


@dataclass(frozen=True)
class Order:
    value: float
    tier: int = 2  # 1 metro, 2, 3 (from the pincode)
    buyer: str = "new"  # new | repeat
    address: str = "complete"  # complete | incomplete
    payment: str = "cod"  # cod | prepaid, as chosen at checkout

    @property
    def value_band(self):
        return "low" if self.value < 500 else "high" if self.value > 2000 else "mid"


@dataclass
class Costs:
    """Seller economics in rupees. Every seller's numbers differ, so all of these are editable."""

    margin: float = 0.30  # [A] gross margin on the order value
    shipping: float = 70  # [A] forward shipping
    cod_fee_pct: float = 0.02  # [A] courier COD fee, minimum below
    cod_fee_min: float = 35
    gateway_pct: float = 0.02  # [A] online payment fee
    rto_loss: float = 350  # ClickPost loaded cost of one RTO on a ₹1,200 order (range ₹285-490)
    discount_pct: float = 0.05  # [A] prepaid discount, capped below
    discount_cap: float = 100
    confirm_cost: float = 3  # [A] one WhatsApp or IVR confirmation
    message_cost: float = 1  # [A] one WhatsApp message
    lost_buyer: float = 60  # [A] future profit lost when a buyer walks away from a confirmation or advance

    def discount(self, value):
        return min(self.discount_cap, round(value * self.discount_pct))

    def gain(self, value, mode, discount=0, adv=0):
        """Profit if the parcel is delivered."""
        g = value * self.margin - self.shipping - discount
        if mode == "prepaid":
            return g - value * self.gateway_pct
        if mode == "partial":  # adv = the partial-COD advance, paid online
            return g - max(self.cod_fee_min, (value - adv) * self.cod_fee_pct) - adv * self.gateway_pct
        return g - max(self.cod_fee_min, value * self.cod_fee_pct)

    def loss(self, value, mode, adv=0):
        """Loss if the parcel comes back. A partial-COD advance is kept."""
        return max(0, self.rto_loss - adv) if mode == "partial" else self.rto_loss


def rupees(v):
    return f"{'−' if v < 0 else ''}₹{abs(v):,.0f}"


def _count(table, key, yes):
    row = table.setdefault(key, [0, 0])
    row[0 if yes else 1] += 1


class Engine:
    def __init__(self, costs=None, seed=None):
        self.costs = costs or Costs()
        self.rng = random.Random(seed)
        self.seen = {}  # (factor, value) -> [observed returns, expected returns, outcomes]
        self.accepts = {}  # (nudge, tier) -> [yes, no]
        self.history = []  # (order, mode it shipped as, returned)

    def _factors(self, order, mode):
        """Risk = mode base x one multiplier per order field. Each term has a Gamma-Poisson posterior:
        shape = prior + observed returns, rate = prior + returns the other terms expected. Every outcome
        updates every term, so a rare combination borrows from each factor's overall effect."""
        out = []
        for key, label in [(("mode", mode), mode)] + [
            ((f, getattr(order, f)), fmt.format(getattr(order, f))) for f, _, fmt in FACTORS
        ]:
            m0, w = self._prior(key)
            obs, exp, n = self.seen.get(key, (0, 0, 0))
            shape, rate = m0 * w + obs, w + exp
            out.append({"key": key, "label": label, "mean": shape / rate, "shape": shape, "n": n})
        return out

    @staticmethod
    def _prior(key):
        field, value = key
        if field == "mode":
            return MODE_RTO[value], BASE_WEIGHT
        return next(mult for f, mult, _ in FACTORS if f == field)[value], FACTOR_WEIGHT

    def risk(self, order, mode=None):
        terms = self._factors(order, mode or order.payment)
        log_p = sum(math.log(t["mean"]) for t in terms)
        spread = 1.645 * math.sqrt(sum(1 / t["shape"] for t in terms))  # ponytail: lognormal approx of the 90% range
        p = min(0.95, math.exp(log_p))
        reasons = [{"factor": t["label"], "effect": round(t["mean"] - 1, 2)} for t in terms[1:] if abs(t["mean"] - 1) >= 0.05]
        reasons.sort(key=lambda r: -abs(r["effect"]))
        return {"risk": round(p, 4), "low": round(min(0.95, math.exp(log_p - spread)), 4),
                "high": round(min(0.95, math.exp(log_p + spread)), 4), "outcomes_seen": terms[0]["n"],
                "reasons": reasons[:3]}

    def accept_rate(self, nudge, tier, sample=False):
        """Mean acceptance, or one Thompson sample of it when exploring."""
        a0, b0 = ACCEPT_PRIOR[nudge]
        yes, no = self.accepts.get((nudge, tier), (0, 0))
        return self.rng.betavariate(a0 + yes, b0 + no) if sample else (a0 + yes) / (a0 + yes + b0 + no)

    def decide(self, order, sample=False):
        c, v = self.costs, order.value
        est = self.risk(order)
        if order.payment != "cod":
            p = est["risk"]
            ev = (1 - p) * c.gain(v, order.payment) - p * c.loss(v, order.payment)
            return {"risk": est, "action": "ship", "ask_address": False, "label": "Ship (already prepaid)",
                    "expected_profit": round(ev, 2), "options": [], "why": f"Prepaid order, return risk {p:.0%}."}

        rate = lambda nudge: self.accept_rate(nudge, order.tier, sample)
        walk = lambda yes: (1 - yes) * c.lost_buyer  # a declined confirmation or advance loses the buyer
        fix = order.address == "incomplete"
        f = rate("address_fix") if fix else 0
        fixed = replace(order, address="complete")

        def ev(mode, discount=0, adv=0):
            p = (1 - f) * self.risk(order, mode)["risk"] + f * self.risk(fixed, mode)["risk"]
            return (1 - p) * c.gain(v, mode, discount, adv) - p * c.loss(v, mode, adv)

        ship, d = ev("cod"), c.discount(v)
        # partial COD: try each advance amount and keep the one with the highest expected profit
        accept_adv = {a: rate(f"partial_cod@{a}") for a in ADVANCES}
        advance_ev = {a: y * ev("partial", adv=min(a, v)) - walk(y) for a, y in accept_adv.items()}
        adv = max(advance_ev, key=advance_ev.get)
        a_disc = rate("prepaid_discount")
        extra = c.message_cost if fix else 0
        q = rate("confirm")
        # real money per option; a declined confirmation or advance cancels the order (no sale, no loss)
        options = {
            "ship": ship,
            "confirm": q * ev("cod_confirmed") - c.confirm_cost,
            "prepaid_discount": a_disc * ev("prepaid", d) + (1 - a_disc) * ship - c.message_cost,
            "partial_cod": accept_adv[adv] * ev("partial", adv=min(adv, v)) - c.message_cost,
        }
        lost = {"ship": 0.0, "confirm": 1 - q, "prepaid_discount": 0.0, "partial_cod": 1 - accept_adv[adv]}
        # ranking also counts the future orders lost when a buyer walks away; shown amounts stay real money
        score = {a: options[a] - lost[a] * c.lost_buyer for a in options}
        labels = {"ship": "Ship as COD", "confirm": "Confirm on WhatsApp before dispatch",
                  "prepaid_discount": f"Offer ₹{d} off to pay online", "partial_cod": f"Ask ₹{adv} advance (partial COD)"}
        ranked = sorted(score, key=score.get, reverse=True)
        best, suffix = ranked[0], " + ask for missing address details" if fix else ""
        p = est["risk"]
        as_is = (1 - p) * c.gain(v, "cod") - p * c.loss(v, "cod")
        return {
            "risk": est,
            "action": best,
            "ask_address": fix,
            "advance": adv,
            "label": labels[best] + suffix,
            "expected_profit": round(options[best] - extra, 2),
            "as_is_profit": round(as_is, 2),
            "options": [{"action": a, "label": labels[a] + suffix, "expected_profit": round(options[a] - extra, 2),
                         "buyers_lost": round(lost[a], 3)} for a in ranked],
            "why": f"Return risk {p:.0%} (90% range {est['low']:.0%}-{est['high']:.0%}). "
                   f"{labels[best]}{suffix} has the highest expected profit: "
                   f"{rupees(options[best] - extra)} per order vs {rupees(as_is)} shipping as COD without asking.",
        }

    def after_failed_attempt(self, order, risk, attempts=1):
        """Update the return risk after failed delivery attempts and price the follow-ups."""
        p = FAILED_GIVEN_RTO * risk / (FAILED_GIVEN_RTO * risk + FAILED_GIVEN_DELIVERED * (1 - risk))
        if attempts >= 3:  # repeated attempts are not independent evidence, so use the published rate instead
            p = max(p, RTO_AFTER_3_ATTEMPTS)
        c, v = self.costs, order.value
        gain, loss = c.gain(v, "cod"), c.loss(v, "cod")
        options = []
        for key, (label, cost, reach, mult) in FOLLOW_UPS.items():
            q = reach * p * mult + (1 - reach) * p
            options.append({"action": key, "label": label, "risk": round(q, 4),
                            "expected_profit": round((1 - q) * gain - q * loss - cost, 2)})
        options.sort(key=lambda o: -o["expected_profit"])
        return {"attempts": attempts, "risk_before": round(risk, 4), "risk_after": round(p, 4),
                "likelihood_ratio": round(FAILED_GIVEN_RTO / FAILED_GIVEN_DELIVERED, 1), "options": options}

    def learn(self, order, action, accepted=None, returned=None, address_fixed=None, advance=99):
        """Record what happened. returned=None means the order was cancelled before dispatch."""
        if order.address == "incomplete" and address_fixed is not None:
            _count(self.accepts, ("address_fix", order.tier), address_fixed)
            if address_fixed:
                order = replace(order, address="complete")
        if action != "ship" and accepted is not None:
            nudge = f"partial_cod@{advance}" if action == "partial_cod" else action
            _count(self.accepts, (nudge, order.tier), accepted)
        if returned is None:
            return
        mode = NUDGE_MODE[action] if action != "ship" and accepted else order.payment
        self.history.append((order, mode, returned))
        terms = self._factors(order, mode)
        total = math.prod(t["mean"] for t in terms)
        for t in terms:  # fast online update; refit() below removes the drift it causes
            row = self.seen.setdefault(t["key"], [0, 0.0, 0])
            row[0] += returned
            row[1] += total / t["mean"]
            row[2] += 1
        if len(self.history) % 250 == 0:
            self.refit()

    def refit(self, rounds=5):
        """Recompute expected returns from the full history, one factor group at a time (backfitting)."""
        rows = [[t["key"] for t in self._factors(o, m)] for o, m, _ in self.history]
        prior = {k: self._prior(k) for k in self.seen}
        for _ in range(rounds):  # ponytail: full pass over history; window it if history grows past ~100k
            for g in range(len(FACTORS) + 1):
                mean = {k: (m0 * w + self.seen[k][0]) / (w + self.seen[k][1]) for k, (m0, w) in prior.items()}
                exp = {}
                for keys in rows:
                    others = math.prod(mean[k] for j, k in enumerate(keys) if j != g)
                    exp[keys[g]] = exp.get(keys[g], 0.0) + others
                for k, e in exp.items():
                    self.seen[k][1] = e
