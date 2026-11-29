# CODSense

COD return-risk decision engine for small sellers. Code to Cart Buildathon (KartAI x CodeXcelerate), Team SoloNaut.

For every cash-on-delivery order, CODSense estimates the chance it comes back (RTO), compares the expected profit of
each action (ship as COD, confirm on WhatsApp, prepaid discount, partial COD, plus asking for missing address details),
and recommends the best one with the reasons and the rupee impact. Every delivery result updates the model.

## Run

```
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt     # macOS/Linux: .venv/bin/pip
cp .env.example .env                              # add GEMINI_API_KEY for AI-written buyer messages (optional)
.venv/Scripts/uvicorn app:app --reload
```

Open http://127.0.0.1:8000 for the seller console, or /docs for the API. Self-check: `.venv/Scripts/python test_engine.py`. Simulation report: `python synth.py`.

| Endpoint | What it does |
|---|---|
| `POST /decide` | Risk, range, reasons, every option's expected profit, the recommendation, address check and buyer message |
| `POST /batch` | A whole day's orders as CSV (`order_id, value, payment, buyer, pincode, address`, up to 500): a recommendation per order, riskiest first, and the extra profit for the file. Sample: `static/sample_orders.csv` |
| `POST /reply` | The buyer's WhatsApp reply (any language): Gemini extracts house, street, landmark, city, pincode; rules re-check it; the order is decided again; Gemini writes the reply back (address confirmed plus the next step, or what is still missing) |
| `POST /attempt` | The courier reports a failed delivery attempt: Bayes' theorem updates the risk and the next step is priced |
| `POST /outcome` | Feed back what happened (accepted? delivered or returned?), the model updates |
| `GET /simulate` | Synthetic orders through CODSense and fixed policies, with calibration checks |
| `GET /pincode/{pin}` | India Post directory lookup with city tier |

## How it works

- **Risk** (`engine.py`): risk = mode base x tier effect x buyer effect x address effect x value effect. Each term is a
  Gamma-Poisson posterior seeded from published rates, so the engine is useful from the first order and every outcome
  updates every term. A rare combination borrows from each factor's overall effect. The 90% range narrows with data.
- **Decision**: expected profit of each action from the seller's own costs (all editable). Declined confirmations and
  advances count as cancelled orders, so lost sales are priced in. Nudge acceptance rates are learned per city tier
  (Thompson sampling in the simulator).
- **Pincodes** (`data/pincodes.csv`): one row per pincode with district, state and whether any office delivers,
  built from the full India Post directory by `build_pincodes.py` (needs a free data.gov.in key). Lookups are local,
  so the app works without that API. City tier follows the HRA city classes by district (approximate).
- **Advance amount**: for partial COD, CODSense chooses between ₹49, ₹99 and ₹149 and learns per city tier how
  often buyers accept each (Thompson sampling). A seller-editable "cost of a lost buyer" prices the future orders lost
  when a buyer walks away, so it does not trade fairness away for a few rupees.
- **After dispatch**: a failed delivery attempt updates the risk with Bayes' theorem (97% of RTOs start with a failed
  attempt, ClickPost; 12% of delivered parcels assumed); 3 or more attempts use ClickPost's 88.5%. Follow-ups (retry,
  call, WhatsApp for a location pin) are priced like any other action.
- **Calibration**: the simulator reports predicted vs true risk in 10 bands, before and after learning, shown as a
  reliability diagram.
- **Address** (`address.py`): pincode rules first (India Post directory), then an LLM writes the WhatsApp message asking
  the buyer for the missing details in Hindi or English, and later reads the buyer's reply into structured fields.
  Falls back to a template and plain rules without an API key.

## Real vs simulated

Real: the published rates below, the India Post pincode directory, the cost model. Simulated: every order outcome.
Courier delivery data is not public, so `synth.py` generates orders from published ranges and checks that the
simulated world reproduces them before using it. Results show the mechanism working, not real-world accuracy.

## Sources

- ClickPost RTO statistics, FY2026 D2C network: COD 37.51% vs prepaid 5.28%; tier-3 12.0% vs metro 6.6%; loaded cost
  of one RTO on a ₹1,200 order ₹350 (₹285-490); address failure 18-26% of RTOs.
- Meesho IPO filings: ~1 in 4 COD orders undelivered.
- Shipmozo RTO guide: direct loss ₹150-300 per failed order.
- India Post All India Pincode Directory, data.gov.in, Government Open Data License - India.
- Values marked `[A]` in the code are our assumptions and are editable.
