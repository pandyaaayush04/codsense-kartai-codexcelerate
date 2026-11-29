# CODSense

**Tells a small online seller what to do with every cash-on-delivery order, and shows the money behind the decision.**

Live demo: **https://codsense.onrender.com** (free server: the first visit after a quiet spell takes about a minute to wake up)

Code to Cart Buildathon (KartAI x CodeXcelerate) · Team SoloNaut

## The problem

- **COD orders come back far more often than prepaid ones:** about 37.5% against 5.3% (ClickPost, FY2026). Meesho's IPO filings show about 1 in 4 COD orders is not delivered.
- **Every return costs real money:** about ₹350 on a ₹1,200 order. A seller shipping 1,000 COD orders a month loses ₹45,000 to ₹1 lakh every month.
- **Small sellers have no data to fight it.** Big platforms train risk scores on billions of orders. A new seller has none, so the usual answer is to switch off COD for whole pincodes, which shuts out honest buyers in smaller towns.

## Main modules

### 1. Decision for every COD order

The return risk with its range and the reasons behind it, every option priced with the seller's own costs, and the most profitable recommendation. The seller can always pick a different option.

![Decision card: a ₹1,450 COD order from a tier-3 town with an incomplete address, 74% return risk with reasons, every option priced, and the recommendation to ask a ₹49 advance plus the missing address details](docs/screenshots/1-decision.png)

### 2. AI address check with the buyer

Pincode checked against the India Post directory. Gemini writes the WhatsApp message asking for what is missing (Hindi or English), reads the buyer's reply (here in Hinglish), and answers back with the next step. Return risk drops from 74% to 34%.

![The buyer's reply read by the AI: house, street and landmark extracted, return risk falling from 74% to 34%, and the AI-written reply asking for the ₹49 advance](docs/screenshots/2-buyer-reply.png)

### 3. A whole day's orders at once

Upload a CSV: a recommendation for every order, riskiest first, and the extra profit for the file. Try it with [the sample file](static/sample_orders.csv).

![CSV upload: 25 orders, expected profit ₹3,124 with CODSense against ₹1,911 shipping all as COD, and a table of recommendations sorted by risk](docs/screenshots/3-csv-upload.png)

### 4. Results against fixed rules

On 3,000 simulated orders, CODSense makes 40% more profit than shipping everything as COD and 7.8% more than the best fixed rule ("always confirm"), while the share of parcels coming back falls from 19.9% to 9.2%. The seller can change any cost and see the result before using it.

![Cumulative profit over 3,000 orders: CODSense ₹4.40 lakh against ₹4.09 lakh for always-confirm and ₹3.15 lakh for shipping everything as COD, with the policy table](docs/screenshots/4-results.png)

Also in the app: a warning after a failed delivery attempt (Bayes' theorem, with the next step priced), a calibration check of the risk numbers, and a fairness report by city tier. No tier is ever blocked from COD.

## How it works

1. **Read the order:** value, COD or prepaid, new or repeat buyer, pincode.
2. **Check the address:** India Post pincode rules first, then the LLM for the conversation with the buyer.
3. **Estimate the risk:** a Bayesian model (Gamma-Poisson) that starts from published industry rates, so it works from the first order, and updates with every delivery result.
4. **Compare actions:** ship as COD, confirm on WhatsApp, prepaid discount, or an advance of ₹49, ₹99 or ₹149, each priced by expected profit, including buyers who walk away.
5. **Recommend and learn:** Thompson sampling learns which nudge and which advance each city tier accepts.

## Data

| Used | For |
|---|---|
| ClickPost RTO statistics, FY2026 | Starting risk rates, the city-tier effect, cost of a return, failed-attempt evidence, checks on the simulator |
| Meesho IPO filings | The starting COD return rate |
| India Post All India Pincode Directory (data.gov.in, GODL-India) | 19,586 pincodes with district, state and city tier, stored locally |

**Not used:** real order-level delivery outcomes, because no public dataset exists for India and the platforms keep theirs private. So every delivery outcome in the demo is simulated from the published numbers, and the simulator is checked against them first. The results show the method working, not real-world accuracy; that needs a pilot with a real seller.

## Run it locally

```
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt     # macOS/Linux: .venv/bin/pip
cp .env.example .env                              # add GEMINI_API_KEY for AI messages (optional)
.venv/Scripts/uvicorn app:app --reload
```

Open http://127.0.0.1:8000 for the seller console, or `/docs` for the API. Self-check: `.venv/Scripts/python test_engine.py`.

**Stack:** Python, FastAPI, plain HTML/CSS/JS, Gemini, deployed on Render.

| File | What it holds |
|---|---|
| `engine.py` | Risk model, decision rule and learning |
| `address.py` | Pincode lookup, address rules and the Gemini conversation |
| `app.py` | The API and CSV upload |
| `static/index.html` | The seller console |
