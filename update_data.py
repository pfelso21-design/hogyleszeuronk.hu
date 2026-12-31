import json
import urllib.request
from datetime import datetime
from pathlib import Path

DATA_FILE = Path("data.json")
EUROSTAT_BASE = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data"

EU_COUNTRIES = [
    "BE", "BG", "CZ", "DK", "DE", "EE", "IE", "EL", "ES", "FR",
    "HR", "IT", "CY", "LV", "LT", "LU", "HU", "MT", "NL", "AT",
    "PL", "PT", "RO", "SI", "SK", "FI", "SE"
]


def fetch_eurostat(dataset: str, params: dict) -> dict | None:
    query = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{EUROSTAT_BASE}/{dataset}?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (hogyleszeuronk.hu)"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[FIGYELEM] Hiba a(z) {dataset} lekérdezésekor: {exc}")
        return None


def extract_latest_by_geo(payload: dict) -> tuple[str | None, dict[str, float]]:
    """Visszaadja a legfrissebb, elég adattal rendelkező időszak címkéjét és az országonkénti értékeket."""
    if not payload or "value" not in payload or "dimension" not in payload:
        return None, {}

    dims = payload["id"]
    sizes = payload["size"]
    values = payload["value"]

    geo_dim = payload["dimension"].get("geo", {}).get("category", {})
    time_dim = payload["dimension"].get("time", {}).get("category", {})

    geo_index = geo_dim.get("index", {})
    time_index = time_dim.get("index", {})

    if not geo_index or not time_index:
        return None, {}

    # Időrendben csökkenő sorrendben végigmegyünk az összes időszakon
    sorted_times = sorted(time_index.items(), key=lambda x: x[0], reverse=True)

    # Dimenzió-szorzók kiszámítása a lapos indexhez
    strides = {}
    stride = 1
    for d, s in zip(reversed(dims), reversed(sizes)):
        strides[d] = stride
        stride *= s

    for candidate_time, t_idx in sorted_times:
        result = {}
        for geo, g_idx in geo_index.items():
            flat_idx = g_idx * strides["geo"] + t_idx * strides["time"]
            val = values.get(str(flat_idx))
            if val is not None:
                result[geo] = float(val)
        if "HU" in result and len(result) >= 10:
            return candidate_time, result

    return None, {}


def fmt_pct(value: float, decimals: int = 1) -> str:
    return f"{value:.{decimals}f}%".replace(".", ",")


def update_criterion(criteria: list, cid: str, updates: dict) -> None:
    for item in criteria:
        if item.get("id") == cid:
            item.update(updates)
            return


def main() -> None:
    if not DATA_FILE.exists():
        raise FileNotFoundError("A data.json fájl nem található.")

    with DATA_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)

    criteria = data.get("criteria", [])
    history = data.get("history", {})

    # 1. HICP infláció (prc_hicp_manr — éves ráták, havonta)
    hicp_payload = fetch_eurostat(
        "prc_hicp_manr",
        {
            "format": "JSON",
            "lang": "en",
            "coicop": "CP00",
            "unit": "RCH_A",
            "lastTimePeriod": "15",
        },
    )
    hicp_period, hicp_values = extract_latest_by_geo(hicp_payload)
    if hicp_period and "HU" in hicp_values:
        hu_hicp = hicp_values["HU"]
        eu_sorted = sorted(v for k, v in hicp_values.items() if k in EU_COUNTRIES)
        if len(eu_sorted) >= 3:
            ref_hicp = round(sum(eu_sorted[:3]) / 3 + 1.5, 1)
            diff = hu_hicp - ref_hicp
            if diff <= 0:
                status, label = "success", "Teljesül"
            elif diff <= 1.0:
                status, label = "warning", "Közel a célhoz"
            else:
                status, label = "fail", "Nem teljesül"

            update_criterion(
                criteria,
                "inflation",
                {
                    "target_display": f"≤ {fmt_pct(ref_hicp)}",
                    "target_value": ref_hicp,
                    "current_display": fmt_pct(hu_hicp),
                    "current_value": round(hu_hicp, 1),
                    "status": status,
                    "status_label": label,
                    "source": f"Eurostat (prc_hicp_manr, {hicp_period})",
                },
            )
            if "inflation" in history:
                history["inflation"]["target"] = ref_hicp
                history["inflation"]["target_label"] = f"Aktuális referencia (≤ {fmt_pct(ref_hicp)})"
                history["inflation"]["source"] = f"Eurostat (prc_hicp_manr, {hicp_period})"
            print(f"[OK] HICP ({hicp_period}): HU={hu_hicp}%, ref≤{ref_hicp}%")

    # 2–3. Költségvetési hiány (B9) és Bruttó államadósság (GD) — gov_10dd_edpt1
    for cid, na_item in [("deficit", "B9"), ("debt", "GD")]:
        edp_payload = fetch_eurostat(
            "gov_10dd_edpt1",
            {
                "format": "JSON",
                "lang": "en",
                "geo": "HU",
                "sector": "S13",
                "unit": "PC_GDP",
                "na_item": na_item,
                "lastTimePeriod": "5",
            },
        )
        period, vals = extract_latest_by_geo(edp_payload)
        if not vals and edp_payload and "value" in edp_payload:
            time_idx = edp_payload["dimension"]["time"]["category"]["index"]
            sorted_t = sorted(time_idx.items(), key=lambda x: x[0])
            for t_label, t_i in reversed(sorted_t):
                if str(t_i) in edp_payload["value"]:
                    vals = {"HU": float(edp_payload["value"][str(t_i)])}
                    period = t_label
                    break

        if period and "HU" in vals:
            hu_val = round(vals["HU"], 1)
            if cid == "deficit":
                if hu_val >= -3.0:
                    status, label = "success", "Teljesül"
                elif hu_val >= -4.0:
                    status, label = "warning", "Közel a célhoz"
                else:
                    status, label = "fail", "Nem teljesül"
                update_criterion(
                    criteria,
                    "deficit",
                    {
                        "current_display": fmt_pct(hu_val),
                        "current_value": hu_val,
                        "status": status,
                        "status_label": label,
                        "source": f"Eurostat (gov_10dd_edpt1, {period})",
                    },
                )
                if "deficit" in history:
                    history["deficit"]["source"] = f"Eurostat (gov_10dd_edpt1, {period})"
                print(f"[OK] Deficit ({period}): HU={hu_val}%")
            else:
                if hu_val <= 60.0:
                    status, label = "success", "Teljesül"
                elif hu_val <= 65.0:
                    status, label = "warning", "Közel a célhoz"
                else:
                    status, label = "fail", "Nem teljesül"
                update_criterion(
                    criteria,
                    "debt",
                    {
                        "current_display": fmt_pct(hu_val),
                        "current_value": hu_val,
                        "status": status,
                        "status_label": label,
                        "source": f"Eurostat (gov_10dd_edpt1, {period})",
                    },
                )
                if "debt" in history:
                    history["debt"]["source"] = f"Eurostat (gov_10dd_edpt1, {period})"
                print(f"[OK] Államadósság ({period}): HU={hu_val}%")

    # 4. Hosszú távú kamatláb (irt_lt_mcby_m — 10 éves államkötvényhozam)
    irt_payload = fetch_eurostat(
        "irt_lt_mcby_m",
        {
            "format": "JSON",
            "lang": "en",
            "lastTimePeriod": "15",
        },
    )
    irt_period, irt_values = extract_latest_by_geo(irt_payload)
    if irt_period and "HU" in irt_values:
        hu_irt = round(irt_values["HU"], 2)
        eu_sorted = sorted(v for k, v in irt_values.items() if k in EU_COUNTRIES)
        if len(eu_sorted) >= 3:
            ref_irt = round(sum(eu_sorted[:3]) / 3 + 2.0, 2)
            diff = hu_irt - ref_irt
            if diff <= 0:
                status, label = "success", "Teljesül"
            elif diff <= 0.8:
                status, label = "warning", "Közel a célhoz"
            else:
                status, label = "fail", "Nem teljesül"

            update_criterion(
                criteria,
                "interest",
                {
                    "target_display": f"≤ {fmt_pct(ref_irt, 1)}",
                    "target_value": round(ref_irt, 1),
                    "current_display": fmt_pct(hu_irt, 1),
                    "current_value": round(hu_irt, 1),
                    "status": status,
                    "status_label": label,
                    "source": f"Eurostat (irt_lt_mcby_m, {irt_period})",
                },
            )
            if "interest" in history:
                history["interest"]["target"] = round(ref_irt, 1)
                history["interest"]["target_label"] = f"Aktuális referencia (≤ {fmt_pct(ref_irt, 1)})"
                history["interest"]["source"] = f"Eurostat (irt_lt_mcby_m, {irt_period})"
            print(f"[OK] Kamatláb ({irt_period}): HU={hu_irt}%, ref≤{ref_irt}%")

    # Összesítés újraszámolása
    fulfilled = sum(1 for item in criteria if item.get("status") == "success")
    data["summary"] = {
        "fulfilled_count": fulfilled,
        "total_count": len(criteria),
    }
    data["last_updated"] = datetime.now().strftime("%Y.%m.%d.")

    with DATA_FILE.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(f"[KÉSZ] data.json frissítve. Teljesített kritériumok: {fulfilled}/{len(criteria)}")


if __name__ == "__main__":
    main()
