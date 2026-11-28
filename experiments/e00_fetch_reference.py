"""Fetch real reference data: hospital capacity (HHS Protect) and drugs (FDA NDC directory)."""
import csv
import hashlib
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

RAW = Path(__file__).resolve().parents[1] / "data" / "raw"
WEEK = "2024-04-21T00:00:00.000"  # final collection week in the published dataset
STATE = "IN"


def get_json(url: str):
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mediagent-research"}), timeout=90) as r:
                return json.load(r)
        except Exception as exc:
            print("retry", exc)
            time.sleep(3 * (attempt + 1))
    raise SystemExit(f"could not fetch {url}")


def fetch_hospitals() -> None:
    params = urllib.parse.urlencode({
        "$select": "hospital_pk,ccn,hospital_name,city,state,hospital_subtype,total_beds_7_day_avg,inpatient_beds_used_7_day_avg,collection_week",
        "$where": f"collection_week='{WEEK}' AND state='{STATE}'", "$limit": 5000, "$order": "hospital_pk"})
    rows = get_json("https://healthdata.gov/resource/anag-cw7u.json?" + params)
    path = RAW / "hhs_hospital_capacity_in.csv"
    fields = ["hospital_pk", "ccn", "hospital_name", "city", "state", "hospital_subtype",
              "total_beds_7_day_avg", "inpatient_beds_used_7_day_avg", "collection_week"]
    with path.open("w", newline="", encoding="utf8") as fh:
        w = csv.DictWriter(fh, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print("hospitals", len(rows), hashlib.sha256(path.read_bytes()).hexdigest())


def fetch_drugs(pages: int = 10, page_size: int = 1000) -> None:
    out = []
    for i in range(pages):
        q = urllib.parse.urlencode({"search": 'product_type:"HUMAN PRESCRIPTION DRUG"', "limit": page_size, "skip": i * page_size})
        for d in get_json("https://api.fda.gov/drug/ndc.json?" + q)["results"]:
            if d.get("generic_name") and d.get("product_ndc"):
                ai = d.get("active_ingredients") or [{}]
                out.append({"ndc": d["product_ndc"], "generic_name": d["generic_name"].lower(),
                            "brand_name": d.get("brand_name", ""), "dosage_form": d.get("dosage_form", ""),
                            "strength": str(ai[0].get("strength", ""))})
        time.sleep(0.4)
    path = RAW / "fda_ndc_rx.json"
    path.write_text(json.dumps(out))
    print("drugs", len(out), hashlib.sha256(path.read_bytes()).hexdigest())


fetch_hospitals()
fetch_drugs()
