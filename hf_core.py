"""Hugging Face Inference Providers promos, read from the public router.

`is_free` is documented by Hugging Face as a temporary promo, and $0/$0
pricing is the same idea expressed as a price. Both are time-limited, so
these rows belong on the Promo Models tab, never on the permanent free list.
"""
import json
import urllib.request

_ROUTER_URL = "https://router.huggingface.co/v1/models"
_HEADERS = {"User-Agent": "hfmm/1.0"}


def _get_json(url):
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _free_price(price):
    try:
        return float(price) == 0.0
    except (TypeError, ValueError):
        return False


def fetch_promos():
    """Return (rows, meta). Row keys match the free rows from nous_core."""
    payload = _get_json(_ROUTER_URL)
    models = payload.get("data", [])
    rows = []
    for model in models:
        offers = []
        for provider in model.get("providers") or []:
            pricing = provider.get("pricing") or {}
            zero = (_free_price(pricing.get("input"))
                    and _free_price(pricing.get("output")))
            if provider.get("is_free") or zero:
                offers.append(provider)
        if not offers:
            continue
        live = [p for p in offers if p.get("status") == "live"]
        chosen = (live or offers)[0]
        name = chosen.get("provider_name") or chosen.get("provider") or "provider"
        reason = "free promo" if chosen.get("is_free") else "$0 in / $0 out"
        modalities = (model.get("architecture") or {}).get("input_modalities") or ["text"]
        rows.append({
            "name": model.get("id") or "",
            "context": chosen.get("context_length"),
            "inputs": ", ".join(str(m) for m in modalities),
            "vision": "image" in modalities,
            "video": "video" in modalities,
            "compaction": False,
            "output": None,
            "created": model.get("created"),
            "temp": "promo",
            "end": "",
            "source": "huggingface",
            "route": "huggingface",
            "extra": {
                "hf": model.get("id") or "",
                "reason": reason,
                "provider": name,
                "promo": True,
                "description": (
                    f"Hugging Face Inference Providers · {reason} via {name}. "
                    "Promos are temporary: check the tab before relying on one."
                ),
            },
        })
    return rows, {"models": len(models), "promos": len(rows)}
