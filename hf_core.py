"""Hugging Face rows for the Promo Models tab.

Two kinds belong there: temporary price promos (`is_free` or $0/$0 pricing),
and models whose own id marks them preview/alpha/beta/exp. A preview is a
release stage, not a promo, and is often paid — the Reason column says which
one a row is.
"""
import json
import re
import urllib.request

_ROUTER_URL = "https://router.huggingface.co/v1/models"
_HEADERS = {"User-Agent": "hfmm/1.0"}
_TEMP_TOKENS = ("preview", "alpha", "beta", "exp")


def _get_json(url):
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _free_price(price):
    try:
        return float(price) == 0.0
    except (TypeError, ValueError):
        return False


def _temp_type(slug):
    """Same whole-token rule as nous_core._temp_type, for HF model ids."""
    tokens = re.split(r"[/:._-]", str(slug or "").lower())
    for token in _TEMP_TOKENS:
        if token in tokens:
            return token
    return ""


def fetch_promos():
    """Return (rows, meta). Row keys match the free rows from nous_core."""
    payload = _get_json(_ROUTER_URL)
    models = payload.get("data", [])
    rows = []
    promos = previews = 0
    for model in models:
        providers = model.get("providers") or []
        offers = []
        for provider in providers:
            pricing = provider.get("pricing") or {}
            zero = (_free_price(pricing.get("input"))
                    and _free_price(pricing.get("output")))
            if provider.get("is_free") or zero:
                offers.append(provider)
        temp = _temp_type(model.get("id"))
        if not offers and not temp:
            continue
        pool = offers or providers
        live = [p for p in pool if p.get("status") == "live"]
        chosen = (live or pool)[0] if pool else {}
        name = chosen.get("provider_name") or chosen.get("provider") or "provider"
        if offers:
            promos += 1
            reason = "free promo" if chosen.get("is_free") else "$0 in / $0 out"
            if temp:
                reason = f"{temp.upper()} · {reason}"
            detail = (
                f"Hugging Face Inference Providers · {reason} via {name}. "
                "Promos are temporary: check the tab before relying on one."
            )
        else:
            previews += 1
            reason = temp.upper()
            detail = (
                f"Hugging Face model id marked {reason}. This is a release "
                "stage, not a free promo — normal pricing applies."
            )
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
            "temp": temp or "promo",
            "end": "",
            "source": "huggingface",
            "route": "huggingface",
            "extra": {
                "hf": model.get("id") or "",
                "reason": reason,
                "provider": name,
                "promo": bool(offers),
                "description": detail,
            },
        })
    return rows, {"models": len(models), "promos": promos, "previews": previews}
