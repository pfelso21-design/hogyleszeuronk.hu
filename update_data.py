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


def compute_strides(dims: list, sizes: list) -> dict:
    strides = {}
    stride = 1
    for d, s in zip(reversed(dims), reversed(sizes)):
        strides[d] = stride
        stride *= s
    return strides


def extract_series_for_geo(payload: dict, target_geo: str = "HU") -> tuple[list[str], list[float]]:
    """Kiolvas egy teljes valódi idősort (címkék és értékek) egy adott országhoz."""
    if not payload or "value" not in payload or "dimension" not in payload:
        return [], []

    dims = payload["id"]
    sizes = payload["size"]
    values = payload["value"]

    time_index = payload["dimension"].get("time", {}).get("category", {}).get("index", {})
    if not time_index:
        return [], []

    strides = compute_strides(dims, sizes)
    geo_index = payload["dimension"].get("geo", {}).get("category", {}).get("index", {})
    g_idx = geo_index.get(target_geo, 0) if geo_index else 0
    geo_stride = strides.get("geo", 0)
    time_stride = strides.get("time", 1)

    labels = []
    series_vals = []
    for t_label, t_idx in sorted(time_index.items(), key=lambda x: x[0]):
        flat_idx = g_idx * geo_stride + t_idx * time_stride
        val = values.get(str(flat_idx))
        if val is not None:
            labels.append(t_label)
            series_vals.append(round(float(val), 2))

    return labels, series_vals


def extract_reference_series(payload: dict, margin: float, labels: list[str]) -> list[float | None]:
    """Minden adott időpontra kiszámolja a 3 legalacsonyabb EU-tagállam átlaga + margin értéket."""
    if not payload or "value" not in payload or "dimension" not in payload:
        return []

    dims = payload["id"]
    sizes = payload["size"]
    values = payload["value"]
    strides = compute_strides(dims, sizes)

    geo_index = payload["dimension"].get("geo", {}).get("category", {}).get("index", {})
    time_index = payload["dimension"].get("time", {}).get("category", {}).get("index", {})
    geo_stride = strides.get("geo", 0)
    time_stride = strides.get("time", 1)

    refs = []
    for t_label in labels:
        t_idx = time_index.get(t_label)
        if t_idx is None:
            refs.append(None)
            continue
        eu_vals = []
        for country in EU_COUNTRIES:
            g_idx = geo_index.get(country)
            if g_idx is None:
                continue
            val = values.get(str(g_idx * geo_stride + t_idx * time_stride))
            if val is not None:
                eu_vals.append(float(val))
        if len(eu_vals) >= 10:
            eu_sorted = sorted(eu_vals)
            refs.append(round(sum(eu_sorted[:3]) / 3 + margin, 2))
        else:
            refs.append(None)
    return refs


def extract_latest_by_geo(payload: dict) -> tuple[str | None, dict[str, float]]:
    """Visszaadja a legfrissebb, elég országadatot tartalmazó időszak címkéjét és az országonkénti értékeket."""
    if not payload or "value" not in payload or "dimension" not in payload:
        return None, {}

    dims = payload["id"]
    sizes = payload["size"]
    values = payload["value"]

    geo_index = payload["dimension"].get("geo", {}).get("category", {}).get("index", {})
    time_index = payload["dimension"].get("time", {}).get("category", {}).get("index", {})

    if not geo_index or not time_index:
        return None, {}

    strides = compute_strides(dims, sizes)
    sorted_times = sorted(time_index.items(), key=lambda x: x[0], reverse=True)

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
    history = {}

    # 1. HICP infláció (prc_hicp_manr — éves ráták, havonta, elmúlt 24 hónap)
    hicp_payload = fetch_eurostat(
        "prc_hicp_manr",
        {
            "format": "JSON",
            "lang": "en",
            "coicop": "CP00",
            "unit": "RCH_A",
            "lastTimePeriod": "24",
        },
    )
    hicp_period, hicp_values = extract_latest_by_geo(hicp_payload)
    hicp_labels, hicp_series = extract_series_for_geo(hicp_payload, "HU")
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
            if hicp_labels and hicp_series:
                history["inflation"] = {
                    "title": "Árstabilitás (HICP infláció)",
                    "label": "HICP infláció (%)",
                    "unit": "%",
                    "color": "#3b82f6",
                    "bg": "rgba(59, 130, 246, 0.12)",
                    "target": ref_hicp,
                    "target_values": extract_reference_series(hicp_payload, 1.5, hicp_labels),
                    "target_label": f"Adott havi referencia (akt.: ≤ {fmt_pct(ref_hicp)})",
                    "source": f"Eurostat (prc_hicp_manr, {hicp_labels[0]} – {hicp_labels[-1]})",
                    "source_url": "https://ec.europa.eu/eurostat/databrowser/view/prc_hicp_manr/default/table",
                    "note": "Valós Eurostat havi idősor. A szaggatott vonal az adott hónapra számított (3 legárstabilabb EU-tagállam átlaga + 1,5 szp.) referenciaértéket mutatja.",
                    "labels": hicp_labels,
                    "values": hicp_series,
                }
            print(f"[OK] HICP ({hicp_period}): HU={hu_hicp}%, ref≤{ref_hicp}%, pontok={len(hicp_series)}")

    # 2–3. Költségvetési hiány (B9) és Bruttó államadósság (GD) — gov_10dd_edpt1 (éves)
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
                "lastTimePeriod": "6",
            },
        )
        edp_labels, edp_series = extract_series_for_geo(edp_payload, "HU")
        if edp_labels and edp_series:
            period = edp_labels[-1]
            hu_val = round(edp_series[-1], 1)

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
                history["deficit"] = {
                    "title": "Költségvetési hiány (ESA)",
                    "label": "GDP-arányos egyenleg (%)",
                    "unit": "%",
                    "color": "#f43f5e",
                    "bg": "rgba(244, 63, 94, 0.12)",
                    "target": -3.0,
                    "target_label": "Maastrichti határ (-3,0%)",
                    "source": f"Eurostat (gov_10dd_edpt1, {edp_labels[0]} – {edp_labels[-1]})",
                    "source_url": "https://ec.europa.eu/eurostat/databrowser/view/gov_10dd_edpt1/default/table",
                    "note": "Valós Eurostat éves idősor. A rögzített felső határ -3,0%.",
                    "labels": edp_labels,
                    "values": edp_series,
                }
                print(f"[OK] Deficit ({period}): HU={hu_val}%, pontok={len(edp_series)}")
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
                history["debt"] = {
                    "title": "Bruttó államadósság",
                    "label": "GDP-arányos adósság (%)",
                    "unit": "%",
                    "color": "#a855f7",
                    "bg": "rgba(168, 85, 247, 0.12)",
                    "target": 60.0,
                    "target_label": "Maastrichti határ (60%)",
                    "source": f"Eurostat (gov_10dd_edpt1, {edp_labels[0]} – {edp_labels[-1]})",
                    "source_url": "https://ec.europa.eu/eurostat/databrowser/view/gov_10dd_edpt1/default/table",
                    "note": "Valós Eurostat éves idősor. A rögzített küszöb 60%.",
                    "labels": edp_labels,
                    "values": edp_series,
                }
                print(f"[OK] Államadósság ({period}): HU={hu_val}%, pontok={len(edp_series)}")

    # 4. Hosszú távú kamatláb (irt_lt_mcby_m — 10 éves államkötvényhozam, elmúlt 24 hónap)
    irt_payload = fetch_eurostat(
        "irt_lt_mcby_m",
        {
            "format": "JSON",
            "lang": "en",
            "lastTimePeriod": "24",
        },
    )
    irt_period, irt_values = extract_latest_by_geo(irt_payload)
    irt_labels, irt_series = extract_series_for_geo(irt_payload, "HU")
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
            if irt_labels and irt_series:
                history["interest"] = {
                    "title": "Hosszú távú kamatláb (10 éves hozam)",
                    "label": "10 éves hozam (%)",
                    "unit": "%",
                    "color": "#f59e0b",
                    "bg": "rgba(245, 158, 11, 0.12)",
                    "target": round(ref_irt, 1),
                    "target_values": extract_reference_series(irt_payload, 2.0, irt_labels),
                    "target_label": f"Adott havi referencia (akt.: ≤ {fmt_pct(ref_irt, 1)})",
                    "source": f"Eurostat (irt_lt_mcby_m, {irt_labels[0]} – {irt_labels[-1]})",
                    "source_url": "https://ec.europa.eu/eurostat/databrowser/view/irt_lt_mcby_m/default/table",
                    "note": "Valós Eurostat havi idősor. A szaggatott vonal az adott hónapra számított (3 legárstabilabb EU-tagállam átlaga + 2,0 szp.) referenciaértéket mutatja.",
                    "labels": irt_labels,
                    "values": irt_series,
                }
            print(f"[OK] Kamatláb ({irt_period}): HU={hu_irt}%, ref≤{ref_irt}%, pontok={len(irt_series)}")

    # A history-t kizárólag a valódi letöltött adatokkal írjuk felül
    data["history"] = history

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
