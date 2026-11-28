"""Download the India Post All India Pincode Directory (data.gov.in, GODL-India) into data/pincodes.csv.

One row per pincode: district, state, and whether any office there delivers. Needs DATA_GOV_IN_KEY in .env.
Run: .venv/Scripts/python build_pincodes.py
"""
import csv
import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

from address import PINCODE_API

ROOT = Path(__file__).parent
for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
    k, sep, v = line.partition("=")
    if sep and not k.strip().startswith("#"):
        os.environ.setdefault(k.strip(), v.strip().strip('"'))


def page(offset):
    q = urllib.parse.urlencode({"api-key": os.environ["DATA_GOV_IN_KEY"], "format": "json", "limit": 1000, "offset": offset})
    for attempt in range(5):
        try:
            req = urllib.request.Request(f"{PINCODE_API}?{q}", headers={"User-Agent": "codsense/0.1"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except (OSError, ValueError) as e:
            print(f"offset {offset}: {e}, retrying")
            time.sleep(2 * (attempt + 1))
    raise SystemExit(f"Gave up at offset {offset}")


pins, offset, total = {}, 0, None
while total is None or offset < total:
    d = page(offset)
    total = int(d["total"])
    for r in d["records"]:
        pin = str(r["pincode"]).strip()
        row = pins.setdefault(pin, {"district": r["district"].strip(), "state": r["statename"].strip(), "delivery": False})
        row["delivery"] |= r["delivery"].strip().lower() == "delivery"
    offset += 1000
    print(f"{min(offset, total)}/{total} offices, {len(pins)} pincodes")

(ROOT / "data").mkdir(exist_ok=True)
with open(ROOT / "data" / "pincodes.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["pincode", "district", "state", "delivery"])
    for pin in sorted(pins):
        p = pins[pin]
        w.writerow([pin, p["district"], p["state"], int(p["delivery"])])
print(f"Wrote {len(pins)} pincodes to data/pincodes.csv")
