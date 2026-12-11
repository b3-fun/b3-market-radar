from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from html import escape as html_escape
from typing import Any

USDC_ETH_ADDRESS = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"

STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "to",
    "will",
    "with",
    "before",
    "after",
    "during",
    "next",
    "yes",
    "no",
    "market",
    "price",
    "contract",
    "above",
    "below",
    "over",
    "under",
}

PHRASE_REPLACEMENTS: list[tuple[str, str]] = [
    ("federal reserve", "fed"),
    ("interest rates", "rate"),
    ("interest rate", "rate"),
    ("rate cuts", "rate cut"),
    ("rates cut", "rate cut"),
    ("cut rates", "rate cut"),
    ("no change", "hold"),
    ("basis points", "bps"),
    ("s&p 500", "spx"),
    ("s&p500", "spx"),
    ("sp 500", "spx"),
    ("united states", "us"),
    ("u.s.", "us"),
    ("consumer price index", "cpi"),
    ("gross domestic product", "gdp"),
]

TOKEN_SYNONYMS: dict[str, str] = {
    "bitcoin": "btc",
    "ethereum": "eth",
    "ether": "eth",
    "solana": "sol",
    "fomc": "fed",
    "powell": "fed",
    "rates": "rate",
    "cuts": "cut",
    "cutting": "cut",
    "decrease": "cut",
    "lower": "cut",
    "hikes": "hike",
    "hiking": "hike",
    "increase": "hike",
    "raise": "hike",
    "unchanged": "hold",
    "presidential": "election",
    "president": "election",
    "tariffs": "tariff",
    "january": "jan",
    "february": "feb",
    "march": "mar",
    "april": "apr",
    "june": "jun",
    "july": "jul",
    "august": "aug",
    "september": "sep",
    "sept": "sep",
    "october": "oct",
    "november": "nov",
    "december": "dec",
    "dollars": "usd",
    "dollar": "usd",
    "inflation": "cpi",
}

KALSHI_PARLAY_PREFIXES = (
    "KXMVE",
    "KXMULTILEG",
    "KXMULTIGAME",
    "KXPARLAY",
)
KALSHI_PARLAY_SUBSTRINGS = (
    "CROSSCATEGORY",
    "MULTIGAME",
    "MULTILEG",
    "PARLAY",
)
MULTI_LEG_TITLE_RE = re.compile(r"(?:^|,)\s*(?:yes|no)\s+[^,]+,\s*(?:yes|no)\s+", re.IGNORECASE)

MONTH_TOKENS = {
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
}

_YEAR_RE = re.compile(r"\b(20[2-3]\d)\b")
_BEFORE_YEAR_RE = re.compile(r"\b(?:before|prior\s+to|until|by)\s+(20[2-3]\d)\b", re.IGNORECASE)
_IN_YEAR_RE = re.compile(
    r"\b(?:in|during|for|throughout|happen\s+in|occur\s+in|within|by\s+(?:the\s+)?end\s+of|q[1-4])\s+(20[2-3]\d)\b",
    re.IGNORECASE,
)
_AFTER_YEAR_RE = re.compile(r"\b(?:after|following)\s+(20[2-3]\d)\b", re.IGNORECASE)
_QUARTER_RE = re.compile(r"\b(q[1-4])\b", re.IGNORECASE)
_MONTH_DAY_RE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b",
    re.IGNORECASE,
)

_TOUCH_CONTRACT_RE = re.compile(
    r"\b("
    r"dip\s+to|dips\s+to|dip\s+below|dips\s+below|"
    r"drop\s+to|drops\s+to|drop\s+below|drops\s+below|"
    r"fall\s+to|falls\s+to|fall\s+below|falls\s+below|"
    r"break\s+below|break\s+above|rise\s+to|climb\s+to|"
    r"reach|reaches|hit|hits|touch|touches|"
    r"crash\s+to|plunge\s+to|surge\s+to|"
    r"ever\s+(?:exceed|fall\s+below|drop\s+below|reach|hit)"
    r")\b",
    re.IGNORECASE,
)
_TOUCH_DOWN_RE = re.compile(
    r"\b(dip\s+to|dips\s+to|dip\s+below|dips\s+below|drop\s+to|drops\s+to|drop\s+below|drops\s+below|fall\s+to|falls\s+to|fall\s+below|falls\s+below|break\s+below|crash\s+to|plunge\s+to)\b",
    re.IGNORECASE,
)
_TOUCH_UP_RE = re.compile(
    r"\b(reach|reaches|hit|hits|break\s+above|rise\s+to|climb\s+to|surge\s+to)\b",
    re.IGNORECASE,
)
_EXPIRY_PRICE_ON_RE = re.compile(r"\bprice\s+on\b", re.IGNORECASE)
_EXPIRY_PRICE_BE_RE = re.compile(
    r"\bprice\s+(?:of\s+[a-z0-9\s.&'-]+?\s+)?(?:be|is|stay|remain)\s+(?:at\s+or\s+)?(?:above|below|over|under|between|at\s+least|at\s+most)\b",
    re.IGNORECASE,
)
_EXPIRY_CLOSE_RE = re.compile(
    r"\b(?:close|closes|closing|settle|settles|settlement|end|ends|finish|finishes)\s+(?:at\s+or\s+)?(?:above|below|over|under|at|between)\b",
    re.IGNORECASE,
)
_EXPIRY_LEVEL_RE = re.compile(
    r"\b(?:or\s+above|or\s+below|be\s+above|be\s+below|above|below|over|under|at\s+least|at\s+most)\b",
    re.IGNORECASE,
)
_POINT_IN_TIME_RE = re.compile(
    r"\b(?:"
    r"on\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+\d{1,2}"
    r"|on\s+\d{1,2}[/-]\d{1,2}"
    r"|at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)"
    r"|(?:on|at)\s+(?:expiry|expiration|close|settlement)"
    r")\b",
    re.IGNORECASE,
)

SAFE_SVG_TAGS = {
    "svg",
    "g",
    "rect",
    "line",
    "polyline",
    "polygon",
    "path",
    "circle",
    "ellipse",
    "text",
    "tspan",
    "title",
    "desc",
    "defs",
    "clipPath",
}

SAFE_SVG_ATTRS = {
    "viewBox",
    "width",
    "height",
    "xmlns",
    "role",
    "aria-label",
    "class",
    "id",
    "x",
    "y",
    "x1",
    "y1",
    "x2",
    "y2",
    "cx",
    "cy",
    "r",
    "rx",
    "ry",
    "d",
    "points",
    "fill",
    "fill-opacity",
    "stroke",
    "stroke-width",
    "stroke-dasharray",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-opacity",
    "opacity",
    "font-size",
    "font-family",
    "font-weight",
    "text-anchor",
    "dominant-baseline",
    "letter-spacing",
    "transform",
    "clip-path",
    "preserveAspectRatio",
}


def safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(val) else None
    if isinstance(val, str):
        cleaned = val.strip().replace(",", "").replace("$", "").replace("%", "")
        if not cleaned:
            return None
        try:
            num = float(cleaned)
            return num if math.isfinite(num) else None
        except ValueError:
            return None
    return None


def _first_float(item: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        if key in item and item[key] is not None:
            val = safe_float(item[key])
            if val is not None:
                return val
    return None


def _expand_numeric_token(token: str) -> str:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([kmb])", token)
    if not m:
        return token
    base = float(m.group(1))
    mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}[m.group(2)]
    val = base * mult
    return str(int(val)) if val.is_integer() else str(round(val, 2))


def _extract_month_days(text: str) -> set[tuple[str, int]]:
    pairs: set[tuple[str, int]] = set()
    for m_raw, d_raw in _MONTH_DAY_RE.findall(text):
        mon = TOKEN_SYNONYMS.get(m_raw.lower(), m_raw.lower()[:3])
        day = int(d_raw)
        if mon in MONTH_TOKENS and 1 <= day <= 31:
            pairs.add((mon, day))
    return pairs


def has_temporal_horizon_conflict(title_a: str, title_b: str) -> bool:
    """Return True when two contracts specify incompatible temporal horizons (years, before vs in, dates, quarters)."""
    a = title_a.lower()
    b = title_b.lower()

    years_a = set(_YEAR_RE.findall(a))
    years_b = set(_YEAR_RE.findall(b))
    if years_a and years_b:
        shared_years = years_a & years_b
        if not shared_years:
            return True
        before_a = set(_BEFORE_YEAR_RE.findall(a))
        before_b = set(_BEFORE_YEAR_RE.findall(b))
        in_a = set(_IN_YEAR_RE.findall(a))
        in_b = set(_IN_YEAR_RE.findall(b))
        after_a = set(_AFTER_YEAR_RE.findall(a))
        after_b = set(_AFTER_YEAR_RE.findall(b))
        for y in shared_years:
            if (y in before_a and y in in_b) or (y in before_b and y in in_a):
                return True
            if (y in before_a) != (y in before_b):
                return True
            if (y in after_a) != (y in after_b):
                return True

    dates_a = _extract_month_days(a)
    dates_b = _extract_month_days(b)
    if dates_a and dates_b and not (dates_a & dates_b):
        return True

    quarters_a = {q.lower() for q in _QUARTER_RE.findall(a)}
    quarters_b = {q.lower() for q in _QUARTER_RE.findall(b)}
    if quarters_a and quarters_b and not (quarters_a & quarters_b):
        return True

    return False


_RANGE_CONTRACT_RE = re.compile(
    r"(?:\bprice\s+range\b|\bbetween\s+\$?[\d,]+(?:\.\d+)?\s+and\s+\$?[\d,]+|\(\$?[\d,]+(?:\.\d+)?\s*(?:to|-|–)\s*\$?[\d,]+(?:\.\d+)?\))",
    re.IGNORECASE,
)


def contract_structure(title: str) -> str:
    """Classify derivative payoff structure: 'touch' (path-dependent barrier), 'range' (narrow bucket), 'expiry' (point-in-time threshold), or 'neutral'."""
    if _RANGE_CONTRACT_RE.search(title):
        return "range"
    if _TOUCH_CONTRACT_RE.search(title):
        return "touch"
    if (
        _EXPIRY_PRICE_ON_RE.search(title)
        or _EXPIRY_PRICE_BE_RE.search(title)
        or _EXPIRY_CLOSE_RE.search(title)
        or (_EXPIRY_LEVEL_RE.search(title) and _POINT_IN_TIME_RE.search(title))
    ):
        return "expiry"
    return "neutral"


_RANGE_BOUNDS_RE = re.compile(
    r"(?:between\s+\$?([\d,]+(?:\.\d+)?)\s+and\s+\$?([\d,]+(?:\.\d+)?)|\(\$?([\d,]+(?:\.\d+)?)\s*(?:to|-|–)\s*\$?([\d,]+(?:\.\d+)?)\))",
    re.IGNORECASE,
)


def _extract_range_bounds(title: str) -> tuple[float, float] | None:
    m = _RANGE_BOUNDS_RE.search(title)
    if not m:
        return None
    lo_s = m.group(1) or m.group(3)
    hi_s = m.group(2) or m.group(4)
    if not lo_s or not hi_s:
        return None
    try:
        lo, hi = float(lo_s.replace(",", "")), float(hi_s.replace(",", ""))
        return (min(lo, hi), max(lo, hi))
    except ValueError:
        return None


_RATE_CUT_RE = re.compile(r"\b(?:rate\s+cuts?|cut\s+rates?|cuts?|decrease|lower)\b", re.IGNORECASE)
_RATE_HIKE_RE = re.compile(r"\b(?:rate\s+hikes?|hike\s+rates?|hikes?|increase|raise)\b", re.IGNORECASE)


def has_contract_type_conflict(title_a: str, title_b: str) -> bool:
    """Reject pairing incompatible payoff structures (one-touch vs expiry, range vs threshold, mismatched range widths, or cut vs hike)."""
    a_cut, a_hike = bool(_RATE_CUT_RE.search(title_a)), bool(_RATE_HIKE_RE.search(title_a))
    b_cut, b_hike = bool(_RATE_CUT_RE.search(title_b)), bool(_RATE_HIKE_RE.search(title_b))
    if (a_cut and not a_hike and b_hike and not b_cut) or (b_cut and not b_hike and a_hike and not a_cut):
        return True
    kind_a = contract_structure(title_a)
    kind_b = contract_structure(title_b)
    if {kind_a, kind_b} == {"touch", "expiry"}:
        return True
    if "range" in (kind_a, kind_b):
        if kind_a != kind_b:
            return True
        ba, bb = _extract_range_bounds(title_a), _extract_range_bounds(title_b)
        if ba and bb:
            wa, wb = max(1.0, ba[1] - ba[0]), max(1.0, bb[1] - bb[0])
            # Reject pairing ranges whose lower/upper bounds or bucket widths differ meaningfully (e.g. $2k vs $500 bucket)
            if abs(ba[0] - bb[0]) > 1.0 or abs(ba[1] - bb[1]) > 5.0 or max(wa / wb, wb / wa) > 1.15:
                return True
    if kind_a == "touch" and kind_b == "touch":
        a_down, a_up = bool(_TOUCH_DOWN_RE.search(title_a)), bool(_TOUCH_UP_RE.search(title_a))
        b_down, b_up = bool(_TOUCH_DOWN_RE.search(title_b)), bool(_TOUCH_UP_RE.search(title_b))
        if (a_down and not a_up and b_up and not b_down) or (b_down and not b_up and a_up and not a_down):
            return True
    return False


def tokenize_market_title(text: str) -> tuple[set[str], set[str], set[str], set[str]]:
    """Return (content_tokens, strike_numbers, year_tokens, month_tokens) canonicalized for cross-venue matching."""
    lowered = text.lower().replace("’", "'").replace("$", " ")
    lowered = re.sub(r"(?<=\d),(?=\d{3}\b)", "", lowered)
    for phrase, replacement in PHRASE_REPLACEMENTS:
        lowered = lowered.replace(phrase, replacement)
    raw_tokens = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", lowered)
    tokens: set[str] = set()
    strikes: set[str] = set()
    years: set[str] = set()
    months: set[str] = set()
    prev_was_month = False
    for raw in raw_tokens:
        expanded = _expand_numeric_token(raw)
        mapped = TOKEN_SYNONYMS.get(expanded, expanded)
        if mapped in STOP_WORDS:
            prev_was_month = False
            continue
        if len(mapped) == 1 and not mapped.isdigit():
            prev_was_month = False
            continue
        tokens.add(mapped)
        is_month_day = prev_was_month and mapped.isdigit() and 1 <= int(mapped) <= 31
        if re.fullmatch(r"\d+(?:\.\d+)?", mapped):
            if re.fullmatch(r"20[2-3]\d", mapped):
                years.add(mapped)
            elif not is_month_day:
                strikes.add(mapped)
        if mapped in MONTH_TOKENS:
            months.add(mapped)
            prev_was_month = True
        else:
            prev_was_month = False
    return tokens, strikes, years, months


def title_similarity(title_a: str, title_b: str) -> float:
    """Compute a 0..1 similarity score between Polymarket and Kalshi titles with quant compatibility guards."""
    if has_temporal_horizon_conflict(title_a, title_b) or has_contract_type_conflict(title_a, title_b):
        return 0.0

    toks_a, strikes_a, years_a, months_a = tokenize_market_title(title_a)
    toks_b, strikes_b, years_b, months_b = tokenize_market_title(title_b)
    if not toks_a or not toks_b:
        return 0.0

    if months_a and months_b and not (months_a & months_b):
        return 0.0

    intersection = toks_a & toks_b
    if not intersection:
        return 0.0

    union = toks_a | toks_b
    jaccard = len(intersection) / len(union)
    dice = (2.0 * len(intersection)) / (len(toks_a) + len(toks_b))
    overlap_coeff = len(intersection) / min(len(toks_a), len(toks_b))
    score = 0.45 * dice + 0.30 * jaccard + 0.25 * overlap_coeff

    # Reward explicit shared strike numbers / dates, then apply contradiction penalty last so mismatched strikes never pass.
    if strikes_a & strikes_b:
        score = min(1.0, score + 0.08)
    if years_a & years_b:
        score = min(1.0, score + 0.04)
    if months_a & months_b:
        score = min(1.0, score + 0.06)

    if strikes_a and strikes_b and not (strikes_a & strikes_b):
        score *= 0.25

    return round(min(1.0, max(0.0, score)), 4)


def annualized_funding_pct(funding_rate: float, interval_hours: float = 1.0) -> tuple[float, str]:
    """Compute annualized funding APR (%) from per-interval funding rate."""
    interval = interval_hours if interval_hours and interval_hours > 0 else 1.0
    apr_pct = round(funding_rate * (8760.0 / interval) * 100.0, 2)
    if apr_pct > 1.0:
        label = "positive_carry"
    elif apr_pct < -1.0:
        label = "negative_carry"
    else:
        label = "neutral"
    return apr_pct, label


def compute_prediction_divergence(
    polymarket_prob: float,
    kalshi_prob: float,
    polymarket_liquidity: float = 0.0,
    kalshi_volume: float = 0.0,
    fee_bps: float = 150.0,
) -> dict[str, Any]:
    """Compute cross-venue implied probability spread, fee-adjusted edge, and liquidity-weighted edge."""
    p_poly = max(0.0, min(1.0, float(polymarket_prob)))
    p_kalshi = max(0.0, min(1.0, float(kalshi_prob)))
    spread_pp = round((p_kalshi - p_poly) * 100.0, 2)
    abs_spread_pp = round(abs(spread_pp), 2)
    abs_spread_bps = round(abs_spread_pp * 100.0, 1)
    fee_pp = fee_bps / 100.0
    net_edge_pp = round(max(0.0, abs_spread_pp - fee_pp), 2)

    depth_candidates = [v for v in (polymarket_liquidity, kalshi_volume) if v and v > 0]
    min_depth = min(depth_candidates) if depth_candidates else 0.0
    liq_weight = min(1.0, math.log10(min_depth + 1.0) / 6.0) if min_depth > 0 else 0.25
    liq_weighted_edge_pp = round(net_edge_pp * liq_weight, 2)

    if net_edge_pp <= 0:
        signal = "no_edge"
    elif p_kalshi > p_poly:
        signal = "buy_polymarket_sell_kalshi"
    else:
        signal = "buy_kalshi_sell_polymarket"

    return {
        "polymarket_prob": round(p_poly, 4),
        "kalshi_prob": round(p_kalshi, 4),
        "spread_pp": spread_pp,
        "abs_spread_pp": abs_spread_pp,
        "abs_spread_bps": abs_spread_bps,
        "fee_bps": fee_bps,
        "net_edge_pp": net_edge_pp,
        "liquidity_weight": round(liq_weight, 3),
        "liquidity_weighted_edge_pp": liq_weighted_edge_pp,
        "signal": signal,
    }


def kelly_fraction(
    true_prob: float,
    market_prob: float,
    kelly_scale: float = 0.5,
    max_fraction: float = 0.25,
) -> tuple[float, str]:
    """Fractional Kelly criterion for binary event contracts priced at `market_prob`."""
    p = max(0.0, min(1.0, float(true_prob)))
    q_price = max(0.001, min(0.999, float(market_prob)))
    if p <= q_price:
        return 0.0, "pass"
    full_kelly = (p - q_price) / (1.0 - q_price)
    sized = min(max_fraction, max(0.0, full_kelly * kelly_scale))
    return round(sized, 4), "long_yes" if sized > 0 else "pass"


def net_carry_spread(funding_apr_pct: float, morpho_usdc_apy_pct: float) -> tuple[float, str]:
    """Compare perp short-carry funding APR against benchmark Morpho USDC lending net APY."""
    spread = round(float(funding_apr_pct) - float(morpho_usdc_apy_pct), 2)
    if spread > 2.0:
        label = "perp_carry_dominant"
    elif spread < -2.0:
        label = "morpho_yield_dominant"
    else:
        label = "parity"
    return spread, label


def normalize_polymarket_markets(payload: Any) -> list[dict[str, Any]]:
    raw_markets: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("markets"), list):
            raw_markets.extend(m for m in payload["markets"] if isinstance(m, dict))
        if isinstance(payload.get("events"), list):
            for ev in payload["events"]:
                if not isinstance(ev, dict):
                    continue
                ev_title = str(ev.get("title") or "")
                ev_url = ev.get("url")
                for m in ev.get("markets") or []:
                    if isinstance(m, dict):
                        merged = dict(m)
                        if not merged.get("question") and ev_title:
                            merged["question"] = ev_title
                        if not merged.get("url") and ev_url:
                            merged["url"] = ev_url
                        merged.setdefault("event_title", ev_title)
                        raw_markets.append(merged)
    elif isinstance(payload, list):
        raw_markets.extend(m for m in payload if isinstance(m, dict))

    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for item in raw_markets:
        mid = str(item.get("id") or item.get("condition_id") or item.get("slug") or "")
        question = str(item.get("question") or item.get("title") or "").strip()
        if not question:
            continue
        dedupe_key = mid or question.lower()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        outcomes = item.get("outcomes") or []
        prices = item.get("outcome_prices") or []
        yes_prob: float | None = None
        if isinstance(outcomes, list) and isinstance(prices, list) and prices:
            for idx, outcome in enumerate(outcomes):
                if str(outcome).strip().lower() == "yes" and idx < len(prices):
                    yes_prob = safe_float(prices[idx])
                    break
            if yes_prob is None:
                yes_prob = safe_float(prices[0])
        if yes_prob is None:
            yes_prob = safe_float(item.get("yes_prob") or item.get("price"))
        if yes_prob is None:
            continue
        if yes_prob > 1.0 and yes_prob <= 100.0:
            yes_prob = yes_prob / 100.0
        yes_prob = max(0.0, min(1.0, yes_prob))
        vol_24h = round(safe_float(item.get("volume_24h")) or 0.0, 2)
        vol_total = round(safe_float(item.get("volume")) or 0.0, 2)
        liquidity = round(safe_float(item.get("liquidity")) or 0.0, 2)
        if yes_prob <= 0.0005 and vol_24h <= 0.0 and liquidity <= 0.0 and vol_total <= 0.0:
            continue

        normalized.append(
            {
                "venue": "polymarket",
                "id": mid or dedupe_key,
                "title": question,
                "slug": str(item.get("slug") or item.get("event_slug") or ""),
                "yes_prob": round(yes_prob, 4),
                "no_prob": round(1.0 - yes_prob, 4),
                "volume_24h": vol_24h,
                "volume": vol_total,
                "liquidity": liquidity,
                "end_date": item.get("end_date"),
                "url": item.get("url")
                or (
                    f"https://polymarket.com/event/{item['event_slug']}"
                    if item.get("event_slug")
                    else None
                ),
            }
        )

    normalized.sort(key=lambda m: (m["volume_24h"], m["liquidity"], m["volume"]), reverse=True)
    return normalized


def is_kalshi_parlay_or_spam(
    *,
    ticker: str,
    event_ticker: str = "",
    title: str = "",
    yes_prob: float = 0.0,
    volume: float | None = None,
    volume_24h: float | None = None,
    open_interest: float | None = None,
) -> bool:
    """Filter out Kalshi multi-leg sports parlays (KXMVE/KXMVECROSSCATEGORY) and zero-activity spam."""
    tick_up = ticker.upper()
    ev_up = event_ticker.upper()
    if any(tick_up.startswith(p) or ev_up.startswith(p) for p in KALSHI_PARLAY_PREFIXES):
        return True
    if any(sub in tick_up or sub in ev_up for sub in KALSHI_PARLAY_SUBSTRINGS):
        return True
    if title and MULTI_LEG_TITLE_RE.search(title):
        return True
    if (
        yes_prob <= 0.0005
        and (volume or 0.0) <= 0.0
        and (volume_24h or 0.0) <= 0.0
        and (open_interest or 0.0) <= 0.0
    ):
        return True
    return False


def _norm_label_key(title: str) -> str:
    return re.sub(r"\s+", " ", str(title or "").strip().lower())


def _format_kalshi_strike_detail(item: dict[str, Any], raw_title: str) -> str:
    floor_s = safe_float(item.get("floor_strike"))
    cap_s = safe_float(item.get("cap_strike"))
    if floor_s is None and cap_s is None:
        return ""
    strike_type = str(item.get("strike_type") or "").strip().lower()
    lower = raw_title.lower()
    is_usd = "$" in raw_title or any(w in lower for w in ("price", "bitcoin", "btc", "ethereum", "eth", "solana", "sol", "usd"))

    def _fmt(val: float) -> str:
        num = f"{val:,.0f}" if float(val).is_integer() else f"{val:,.2f}".rstrip("0").rstrip(".")
        return f"${num}" if is_usd else num

    if floor_s is not None and cap_s is not None:
        return f"{_fmt(floor_s)}–{_fmt(cap_s)}"
    if floor_s is not None:
        if strike_type in {"greater", "greater_or_equal", ""}:
            return f"{_fmt(floor_s)} or above"
        return f"≥ {_fmt(floor_s)}"
    if cap_s is not None:
        if strike_type in {"less", "less_or_equal", ""}:
            return f"{_fmt(cap_s)} or below"
        return f"≤ {_fmt(cap_s)}"
    return ""


def normalize_kalshi_markets(payload: Any) -> list[dict[str, Any]]:
    raw_markets: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("markets"), list):
            raw_markets.extend(m for m in payload["markets"] if isinstance(m, dict))
        if isinstance(payload.get("results"), list):
            for series in payload["results"]:
                if not isinstance(series, dict):
                    continue
                ev_title = str(series.get("event_title") or series.get("series_title") or "")
                ev_ticker = str(series.get("event_ticker") or "").strip()
                series_ticker = str(series.get("series_ticker") or "").strip()
                category = series.get("category")
                total_vol = safe_float(series.get("total_volume"))
                for m in series.get("markets") or []:
                    if isinstance(m, dict):
                        merged = dict(m)
                        if not merged.get("title") and ev_title:
                            merged["title"] = ev_title
                        merged.setdefault("event_title", ev_title)
                        if ev_ticker and not merged.get("event_ticker"):
                            merged["event_ticker"] = ev_ticker
                        if series_ticker:
                            merged.setdefault("series_ticker", series_ticker)
                        if category:
                            merged.setdefault("category", category)
                        if total_vol is not None:
                            merged.setdefault("series_volume", total_vol)
                        raw_markets.append(merged)
    elif isinstance(payload, list):
        raw_markets.extend(m for m in payload if isinstance(m, dict))

    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for item in raw_markets:
        ticker = str(item.get("ticker") or "").strip()
        event_ticker = str(item.get("event_ticker") or "").strip()
        raw_title = str(item.get("title") or item.get("event_title") or ticker).strip()
        sub = str(item.get("yes_sub_title") or item.get("yes_subtitle") or item.get("subtitle") or "").strip()
        title = raw_title
        if sub and sub.lower() not in raw_title.lower() and sub.lower() not in {"yes", "no"}:
            title = f"{raw_title} ({sub})"
        else:
            strike_detail = _format_kalshi_strike_detail(item, raw_title)
            if strike_detail and strike_detail.lower() not in raw_title.lower():
                title = f"{raw_title} ({strike_detail})"
        if not title:
            continue
        dedupe_key = ticker or title.lower()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        bid = safe_float(item.get("yes_bid_dollars"))
        ask = safe_float(item.get("yes_ask_dollars"))
        last = safe_float(item.get("last_price_dollars"))
        if bid is not None and ask is not None and (bid > 0 or ask > 0):
            yes_prob = (bid + ask) / 2.0
        elif last is not None and last > 0:
            yes_prob = last
        elif bid is not None:
            yes_prob = bid
        elif ask is not None:
            yes_prob = ask
        else:
            yes_prob = safe_float(item.get("yes_prob"))
        if yes_prob is None:
            continue
        if yes_prob > 1.0 and yes_prob <= 100.0:
            yes_prob = yes_prob / 100.0
        yes_prob = max(0.0, min(1.0, yes_prob))

        volume = _first_float(item, "volume_fp", "volume")
        volume_24h = _first_float(item, "volume_24h_fp", "volume_24h")
        open_interest = _first_float(item, "open_interest_fp", "open_interest")
        series_volume = _first_float(item, "series_volume")

        if is_kalshi_parlay_or_spam(
            ticker=ticker,
            event_ticker=event_ticker,
            title=title,
            yes_prob=yes_prob,
            volume=volume,
            volume_24h=volume_24h,
            open_interest=open_interest,
        ):
            continue

        normalized.append(
            {
                "venue": "kalshi",
                "ticker": ticker or dedupe_key,
                "event_ticker": event_ticker or None,
                "title": title,
                "yes_prob": round(yes_prob, 4),
                "yes_bid": round(bid, 4) if bid is not None else None,
                "yes_ask": round(ask, 4) if ask is not None else None,
                "volume": round(volume, 2) if volume is not None else None,
                "volume_24h": round(volume_24h, 2) if volume_24h is not None else None,
                "open_interest": round(open_interest, 2) if open_interest is not None else None,
                "series_volume": round(series_volume, 2) if series_volume is not None else None,
                "close_time": item.get("close_time"),
                "url": f"https://kalshi.com/markets/{ticker.lower()}" if ticker else None,
            }
        )

    normalized.sort(
        key=lambda m: (
            m["volume_24h"] if m["volume_24h"] is not None else -1.0,
            m["volume"] if m["volume"] is not None else -1.0,
            m["open_interest"] if m["open_interest"] is not None else -1.0,
            m["series_volume"] if m["series_volume"] is not None else -1.0,
            m["yes_prob"],
        ),
        reverse=True,
    )
    # Deduplicate identical normalized Kalshi titles, retaining the highest volume/OI contract.
    deduped: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for market in normalized:
        title_key = _norm_label_key(market["title"])
        if title_key in seen_titles:
            continue
        seen_titles.add(title_key)
        deduped.append(market)
    return deduped


def _contract_polarity(title: str) -> int:
    """Return -1 for downward/negated framing ('dip to', 'below', 'under', 'no ...'), +1 otherwise."""
    t = title.lower()
    if re.search(r"\b(dip\s+to|drop\s+to|fall\s+to|fall\s+below|below|under|less\s+than|at\s+most|no\s+\w+\s+cuts?|not\s+cut|won'?t|will\s+not)\b", t):
        return -1
    if re.search(r"\b(or\s+above|above|over|at\s+least|exceed|more\s+than|reach|hit)\b", t):
        return 1
    return 0


def _is_inverted_pair(poly_title: str, kalshi_title: str) -> bool:
    p_pol = _contract_polarity(poly_title)
    k_pol = _contract_polarity(kalshi_title)
    if p_pol != 0 and k_pol != 0 and p_pol != k_pol:
        return True
    p_neg = bool(re.search(r"\b(no\s+fed|no\s+rate|will\s+no\b|will\s+not\b|won'?t)\b", poly_title.lower()))
    k_neg = bool(re.search(r"\b(no\s+fed|no\s+rate|will\s+no\b|will\s+not\b|won'?t)\b", kalshi_title.lower()))
    return p_neg != k_neg


def match_cross_venue_markets(
    polymarket_markets: list[dict[str, Any]],
    kalshi_markets: list[dict[str, Any]],
    *,
    min_score: float = 0.30,
    fee_bps: float = 150.0,
    max_matches: int = 20,
) -> list[dict[str, Any]]:
    """Pair Polymarket and Kalshi contracts by canonicalized title overlap with quant guards and rank by edge."""
    candidates: list[tuple[float, float, int, int]] = []
    for p_idx, pm in enumerate(polymarket_markets):
        for k_idx, km in enumerate(kalshi_markets):
            sim = title_similarity(pm["title"], km["title"])
            if sim >= min_score:
                k_activity = (
                    float(km.get("volume_24h") or 0.0)
                    + float(km.get("volume") or 0.0)
                    + float(km.get("open_interest") or 0.0)
                )
                candidates.append((sim, k_activity, p_idx, k_idx))

    candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
    used_poly: set[int] = set()
    used_kalshi: set[int] = set()
    used_kalshi_titles: set[str] = set()
    matches: list[dict[str, Any]] = []

    for sim, _k_act, p_idx, k_idx in candidates:
        if p_idx in used_poly or k_idx in used_kalshi:
            continue
        pm = polymarket_markets[p_idx]
        km = kalshi_markets[k_idx]
        norm_k_title = _norm_label_key(km["title"])
        if norm_k_title in used_kalshi_titles:
            continue
        used_poly.add(p_idx)
        used_kalshi.add(k_idx)
        used_kalshi_titles.add(norm_k_title)
        inverted = _is_inverted_pair(pm["title"], km["title"])
        k_prob_aligned = round(1.0 - km["yes_prob"], 4) if inverted else km["yes_prob"]
        div = compute_prediction_divergence(
            pm["yes_prob"],
            k_prob_aligned,
            polymarket_liquidity=pm.get("liquidity") or pm.get("volume_24h") or 0.0,
            kalshi_volume=km.get("open_interest") or km.get("volume") or 0.0,
            fee_bps=fee_bps,
        )
        kalshi_label = f"{km['title']} [NO leg]" if inverted else km["title"]
        matches.append(
            {
                "match_score": round(sim, 3),
                "polymarket_id": pm["id"],
                "polymarket_title": pm["title"],
                "polymarket_url": pm.get("url"),
                "polymarket_prob": div["polymarket_prob"],
                "polymarket_liquidity": pm.get("liquidity", 0.0),
                "polymarket_volume_24h": pm.get("volume_24h", 0.0),
                "kalshi_ticker": km["ticker"],
                "kalshi_title": kalshi_label,
                "kalshi_url": km.get("url"),
                "kalshi_prob": div["kalshi_prob"],
                "kalshi_volume": km.get("volume"),
                "kalshi_open_interest": km.get("open_interest"),
                "polarity_inverted": inverted,
                "spread_pp": div["spread_pp"],
                "abs_spread_pp": div["abs_spread_pp"],
                "abs_spread_bps": div["abs_spread_bps"],
                "net_edge_pp": div["net_edge_pp"],
                "liquidity_weight": div["liquidity_weight"],
                "liquidity_weighted_edge_pp": div["liquidity_weighted_edge_pp"],
                "signal": div["signal"],
            }
        )
        if len(matches) >= max_matches:
            break

    matches.sort(
        key=lambda row: (row["liquidity_weighted_edge_pp"], row["abs_spread_pp"], row["match_score"]),
        reverse=True,
    )
    return matches


def _extract_cex_interval_hours(item: dict[str, Any], venue: str, default: float = 8.0) -> float:
    """Resolve CEX funding interval hours (e.g. 4h vs 8h), never leaking Hyperliquid's 1h `intervalHours`."""
    venue_keys = (
        f"{venue}FundingIntervalHours",
        f"{venue}_funding_interval_hours",
        f"{venue}IntervalHours",
        f"{venue}_interval_hours",
    )
    val = _first_float(item, *venue_keys)
    if val is not None and val > 0:
        return val
    nested = item.get(venue)
    if isinstance(nested, dict):
        nested_val = _first_float(
            nested,
            "fundingIntervalHours",
            "funding_interval_hours",
            "intervalHours",
            "interval_hours",
        )
        if nested_val is not None and nested_val > 0:
            return nested_val
    shared = _first_float(
        item,
        "cexFundingIntervalHours",
        "cex_funding_interval_hours",
        "cexIntervalHours",
        "cex_interval_hours",
        "fundingIntervalHours",
        "funding_interval_hours",
        "interval_hours",
    )
    if shared is not None and shared > 0:
        return shared
    return default


def normalize_hyperliquid_funding(
    funding_payload: Any,
    mids_payload: Any,
    *,
    morpho_benchmark_apy_pct: float | None = None,
) -> list[dict[str, Any]]:
    raw_rates = (
        funding_payload.get("fundingRates")
        if isinstance(funding_payload, dict)
        else funding_payload
    )
    if not isinstance(raw_rates, list):
        raw_rates = []

    raw_mids = (
        mids_payload.get("mids")
        if isinstance(mids_payload, dict) and isinstance(mids_payload.get("mids"), dict)
        else (mids_payload if isinstance(mids_payload, dict) else {})
    )

    rows: list[dict[str, Any]] = []
    for item in raw_rates:
        if not isinstance(item, dict):
            continue
        coin = str(item.get("coin") or "").strip()
        if not coin:
            continue
        rate = safe_float(item.get("fundingRate"))
        if rate is None:
            continue
        interval = safe_float(item.get("intervalHours")) or 1.0
        ann_raw = safe_float(item.get("annualizedRate"))
        hl_apr_pct = (
            round(ann_raw * 100.0, 2)
            if ann_raw is not None
            else annualized_funding_pct(rate, interval)[0]
        )
        _, direction = annualized_funding_pct(rate, interval)

        binance_nested = item.get("binance") if isinstance(item.get("binance"), dict) else {}
        bybit_nested = item.get("bybit") if isinstance(item.get("bybit"), dict) else {}
        binance_rate = _first_float(item, "binanceRate", "binance_rate")
        if binance_rate is None and binance_nested:
            binance_rate = _first_float(binance_nested, "fundingRate", "funding_rate", "rate")
        bybit_rate = _first_float(item, "bybitRate", "bybit_rate")
        if bybit_rate is None and bybit_nested:
            bybit_rate = _first_float(bybit_nested, "fundingRate", "funding_rate", "rate")

        binance_interval_h = _extract_cex_interval_hours(item, "binance", default=8.0)
        bybit_interval_h = _extract_cex_interval_hours(item, "bybit", default=8.0)
        binance_apr_pct = (
            round(binance_rate * (24.0 / binance_interval_h) * 365.0 * 100.0, 2)
            if binance_rate is not None
            else None
        )
        bybit_apr_pct = (
            round(bybit_rate * (24.0 / bybit_interval_h) * 365.0 * 100.0, 2)
            if bybit_rate is not None
            else None
        )

        cex_aprs = [x for x in (binance_apr_pct, bybit_apr_pct) if x is not None]
        cex_avg_apr = round(sum(cex_aprs) / len(cex_aprs), 2) if cex_aprs else None
        hl_vs_cex_apr = round(hl_apr_pct - cex_avg_apr, 2) if cex_avg_apr is not None else None

        carry_vs_morpho = (
            round(hl_apr_pct - morpho_benchmark_apy_pct, 2)
            if morpho_benchmark_apy_pct is not None
            else None
        )
        mid_price = safe_float(raw_mids.get(coin))

        rows.append(
            {
                "coin": coin,
                "mid_price": mid_price,
                "funding_rate_pct": round(rate * 100.0, 5),
                "interval_hours": interval,
                "annualized_apr_pct": hl_apr_pct,
                "binance_apr_pct": binance_apr_pct,
                "binance_interval_hours": binance_interval_h if binance_rate is not None else None,
                "bybit_apr_pct": bybit_apr_pct,
                "bybit_interval_hours": bybit_interval_h if bybit_rate is not None else None,
                "hl_vs_cex_apr_pct": hl_vs_cex_apr,
                "net_carry_vs_morpho_pct": carry_vs_morpho,
                "direction": direction,
                "next_funding_time": item.get("nextFundingTime"),
            }
        )

    rows.sort(key=lambda r: abs(r["annualized_apr_pct"]), reverse=True)
    return rows


def normalize_morpho_vaults(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    token_symbol = str(payload.get("tokenSymbol") or "USDC")
    raw_vaults = payload.get("allVaults") or []
    if not isinstance(raw_vaults, list) and isinstance(payload.get("bestVault"), dict):
        raw_vaults = [payload["bestVault"]]

    vaults: list[dict[str, Any]] = []
    for item in raw_vaults:
        if not isinstance(item, dict):
            continue
        state = item.get("state") if isinstance(item.get("state"), dict) else {}
        apy_dec = safe_float(state.get("apy"))
        net_apy_dec = safe_float(state.get("netApy"))
        tvl_usd = safe_float(state.get("totalAssetsUsd"))
        vaults.append(
            {
                "address": str(item.get("address") or ""),
                "name": str(item.get("name") or "Unnamed Vault"),
                "asset": token_symbol,
                "chain_id": item.get("chainId"),
                "chain_name": str(item.get("chainName") or "ethereum"),
                "apy_pct": round((apy_dec or 0.0) * 100.0, 2),
                "net_apy_pct": round((net_apy_dec or 0.0) * 100.0, 2),
                "tvl_usd": round(tvl_usd, 2) if tvl_usd is not None else None,
            }
        )

    vaults.sort(key=lambda v: v["net_apy_pct"], reverse=True)
    return vaults


def normalize_dexscreener(
    boosted_payload: Any,
    pairs_payload: Any = None,
) -> dict[str, list[dict[str, Any]]]:
    boosted_raw = (
        boosted_payload.get("tokens")
        if isinstance(boosted_payload, dict)
        else (boosted_payload if isinstance(boosted_payload, list) else [])
    )
    boosted: list[dict[str, Any]] = []
    for item in boosted_raw[:25]:
        if not isinstance(item, dict):
            continue
        boosted.append(
            {
                "chain_id": str(item.get("chainId") or "unknown"),
                "token_address": str(item.get("tokenAddress") or ""),
                "amount": safe_float(item.get("amount")) or 0.0,
                "total_amount": safe_float(item.get("totalAmount")) or 0.0,
                "description": (str(item.get("description") or "").strip()[:140]) or None,
                "url": item.get("url"),
                "promoted": True,
            }
        )

    pairs_raw = (
        pairs_payload.get("pairs")
        if isinstance(pairs_payload, dict)
        else (pairs_payload if isinstance(pairs_payload, list) else [])
    )
    pairs: list[dict[str, Any]] = []
    for item in pairs_raw[:25]:
        if not isinstance(item, dict):
            continue
        base = item.get("baseToken") if isinstance(item.get("baseToken"), dict) else {}
        quote_tok = item.get("quoteToken") if isinstance(item.get("quoteToken"), dict) else {}
        liq = item.get("liquidity") if isinstance(item.get("liquidity"), dict) else {}
        vol = item.get("volume") if isinstance(item.get("volume"), dict) else {}
        chg = item.get("priceChange") if isinstance(item.get("priceChange"), dict) else {}
        pairs.append(
            {
                "chain_id": str(item.get("chainId") or "unknown"),
                "dex_id": str(item.get("dexId") or "unknown"),
                "pair_address": str(item.get("pairAddress") or ""),
                "symbol": f"{base.get('symbol') or '?'} / {quote_tok.get('symbol') or '?'}",
                "base_symbol": str(base.get("symbol") or "?"),
                "quote_symbol": str(quote_tok.get("symbol") or "?"),
                "price_usd": safe_float(item.get("priceUsd")),
                "liquidity_usd": round(safe_float(liq.get("usd")) or 0.0, 2),
                "volume_24h": round(safe_float(vol.get("h24")) or 0.0, 2),
                "price_change_24h_pct": safe_float(chg.get("h24")),
                "fdv": safe_float(item.get("fdv")),
                "url": item.get("url"),
            }
        )

    pairs.sort(key=lambda p: (p["volume_24h"], p["liquidity_usd"]), reverse=True)
    return {"boosted": boosted, "pairs": pairs}


def normalize_fx(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"base": "USD", "date": None, "rates": {}}
    raw_rates = payload.get("rates") if isinstance(payload.get("rates"), dict) else {}
    rates: dict[str, float] = {}
    for sym, val in raw_rates.items():
        num = safe_float(val)
        if num is not None:
            rates[str(sym).upper()] = round(num, 4)
    return {
        "base": str(payload.get("base") or "USD").upper(),
        "date": payload.get("date"),
        "rates": rates,
    }


def sanitize_svg(svg_text: str) -> str:
    """Strictly parse and rebuild an SVG document using an explicit tag and attribute allowlist."""
    if not svg_text or "<svg" not in svg_text.lower():
        return ""
    if "<!doctype" in svg_text.lower() or "<!entity" in svg_text.lower():
        return ""

    start = svg_text.lower().find("<svg")
    end = svg_text.lower().rfind("</svg>")
    if start < 0 or end < 0:
        return ""
    fragment = svg_text[start : end + 6].strip()
    try:
        root = ET.fromstring(fragment)
    except ET.ParseError:
        return ""

    def _strip_ns(tag: str) -> str:
        return tag.split("}", 1)[-1] if "}" in tag else tag

    if _strip_ns(root.tag) != "svg":
        return ""

    def _clean(elem: ET.Element) -> ET.Element | None:
        tag = _strip_ns(elem.tag)
        if tag not in SAFE_SVG_TAGS:
            return None
        clean_attrs: dict[str, str] = {}
        for k, v in elem.attrib.items():
            attr_name = _strip_ns(k)
            lower_name = attr_name.lower()
            if lower_name.startswith("on"):
                continue
            if attr_name not in SAFE_SVG_ATTRS:
                continue
            val = str(v).strip()
            lower_val = val.lower()
            if "javascript:" in lower_val or "data:" in lower_val or "expression(" in lower_val:
                continue
            if lower_name in {"clip-path", "fill", "stroke"} and "url(" in lower_val and not re.fullmatch(
                r"url\(#[A-Za-z0-9_-]+\)", val
            ):
                continue
            clean_attrs[attr_name] = val

        new_elem = ET.Element(tag, clean_attrs)
        if elem.text:
            new_elem.text = elem.text
        for child in list(elem):
            cleaned_child = _clean(child)
            if cleaned_child is not None:
                if child.tail:
                    cleaned_child.tail = child.tail
                new_elem.append(cleaned_child)
        return new_elem

    cleaned = _clean(root)
    if cleaned is None:
        return ""
    cleaned.set("xmlns", "http://www.w3.org/2000/svg")
    cleaned.set("class", "quant-svg")
    return ET.tostring(cleaned, encoding="unicode")


def build_funding_vs_yield_svg(
    funding_rows: list[dict[str, Any]],
    morpho_benchmark_apy_pct: float | None = None,
) -> str:
    """Render a crisp B3IQ-styled vector chart comparing top Hyperliquid funding APRs vs Morpho USDC APY."""
    top = funding_rows[:10]
    if not top:
        return ""

    width = 680
    row_h = 26
    top_pad = 36
    bottom_pad = 26
    height = top_pad + len(top) * row_h + bottom_pad
    label_x = 64
    chart_left = 80
    chart_right = 595
    chart_w = chart_right - chart_left

    values = [r["annualized_apr_pct"] for r in top]
    if morpho_benchmark_apy_pct is not None:
        values.append(morpho_benchmark_apy_pct)
    max_abs = max(15.0, max(abs(v) for v in values)) * 1.12
    zero_x = chart_left + chart_w / 2.0

    def x_for(v: float) -> float:
        return zero_x + (v / max_abs) * (chart_w / 2.0)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="Hyperliquid annualized funding APR vs Morpho USDC APY">',
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="8" fill="#fafafa" stroke="#e4e4e7"/>',
        '<text x="16" y="22" fill="#71717a" font-size="11" font-weight="500" font-family="Manrope App, ui-sans-serif, system-ui, sans-serif">Hyperliquid funding APR (%) vs Morpho USDC benchmark</text>',
        f'<line x1="{zero_x:.1f}" y1="{top_pad - 6}" x2="{zero_x:.1f}" y2="{height - bottom_pad}" stroke="#d4d4d8" stroke-width="1"/>',
    ]

    if morpho_benchmark_apy_pct is not None:
        bx = x_for(morpho_benchmark_apy_pct)
        parts.append(
            f'<line x1="{bx:.1f}" y1="{top_pad - 6}" x2="{bx:.1f}" y2="{height - bottom_pad}" stroke="#006f31" stroke-width="1.5" stroke-dasharray="4 3"/>'
        )
        parts.append(
            f'<text x="{min(bx + 4, chart_right - 90):.1f}" y="{height - 8}" fill="#006f31" font-size="10.5" font-weight="600" font-family="Manrope App, ui-sans-serif, system-ui, sans-serif">Morpho {morpho_benchmark_apy_pct:.2f}%</text>'
        )

    for idx, row in enumerate(top):
        y = top_pad + idx * row_h
        apr = row["annualized_apr_pct"]
        bar_x = x_for(apr)
        rect_x = min(zero_x, bar_x)
        rect_w = max(2.0, abs(bar_x - zero_x))
        bar_fill = "#306aff" if apr >= 0 else "#bd1530"
        parts.append(
            f'<text x="{label_x}" y="{y + 15}" text-anchor="end" fill="#3f3f46" font-size="11.5" font-weight="600" font-family="Manrope App, ui-sans-serif, system-ui, sans-serif">{html_escape(row["coin"])}</text>'
        )
        parts.append(
            f'<rect x="{rect_x:.1f}" y="{y + 4}" width="{rect_w:.1f}" height="15" rx="3" fill="{bar_fill}"/>'
        )
        parts.append(
            f'<text x="{chart_right + 8}" y="{y + 15}" fill="#3f3f46" font-size="11.5" font-weight="600" font-family="Manrope App, ui-sans-serif, system-ui, sans-serif">{apr:+.1f}%</text>'
        )

    parts.append(
        f'<text x="{zero_x:.1f}" y="{height - 8}" text-anchor="middle" fill="#71717a" font-size="10.5" font-family="Manrope App, ui-sans-serif, system-ui, sans-serif">0%</text>'
    )
    parts.append("</svg>")
    return sanitize_svg("".join(parts))


def evaluate_quant_case(payload: dict[str, Any]) -> dict[str, Any]:
    """Deterministic evaluator for B3IQ evals (`POST /api/eval`)."""
    task = str(payload.get("task") or "").strip().lower()

    if task == "annualized_funding":
        rate = float(payload["funding_rate"])
        interval = float(payload.get("interval_hours", 1.0))
        apr, label = annualized_funding_pct(rate, interval)
        return {"task": task, "value": apr, "label": label, "unit": "percent_apr"}

    if task == "prediction_divergence":
        div = compute_prediction_divergence(
            polymarket_prob=float(payload["polymarket_prob"]),
            kalshi_prob=float(payload["kalshi_prob"]),
            polymarket_liquidity=float(payload.get("polymarket_liquidity", 0.0)),
            kalshi_volume=float(payload.get("kalshi_volume", 0.0)),
            fee_bps=float(payload.get("fee_bps", 150.0)),
        )
        return {
            "task": task,
            "value": div["net_edge_pp"],
            "label": div["signal"],
            "details": div,
        }

    if task == "kelly_fraction":
        frac, label = kelly_fraction(
            true_prob=float(payload["true_prob"]),
            market_prob=float(payload["market_prob"]),
            kelly_scale=float(payload.get("kelly_scale", 0.5)),
            max_fraction=float(payload.get("max_fraction", 0.25)),
        )
        return {"task": task, "value": frac, "label": label}

    if task == "net_carry_spread":
        spread, label = net_carry_spread(
            funding_apr_pct=float(payload["funding_apr_pct"]),
            morpho_usdc_apy_pct=float(payload["morpho_usdc_apy_pct"]),
        )
        return {"task": task, "value": spread, "label": label, "unit": "percent_apr"}

    if task == "match_markets":
        sim = title_similarity(
            str(payload["polymarket_title"]),
            str(payload["kalshi_title"]),
        )
        threshold = float(payload.get("min_score", 0.30))
        matched = sim >= threshold
        return {
            "task": task,
            "value": 1.0 if matched else 0.0,
            "label": "matched" if matched else "unmatched",
            "similarity": sim,
        }

    raise ValueError(f"Unsupported eval task: {task!r}")


def build_quant_sandbox_script(question: str, *, fee_bps: float = 150.0, kelly_scale: float = 0.5) -> str:
    """Build a self-contained Python quant verification + SVG chart script for the isolated hands sandbox."""
    safe_question = question.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'''import json
import math
from html import escape

with open("/workspace/market_data.json", "r", encoding="utf-8") as fh:
    data = json.load(fh)

question = "{safe_question}"
fee_bps = {float(fee_bps)}
kelly_scale = {float(kelly_scale)}

divergences = data.get("divergences", [])
funding = data.get("funding", [])
vaults = data.get("morpho_vaults", [])
fx = data.get("fx", {{}})
dex_pairs = (data.get("dex") or {{}}).get("pairs", [])

best_morpho_apy = max((v.get("net_apy_pct", 0.0) for v in vaults), default=0.0)
best_morpho_name = vaults[0]["name"] if vaults else "None"

enriched_divs = []
for row in divergences[:10]:
    p_poly = float(row.get("polymarket_prob", 0.0))
    p_kalshi = float(row.get("kalshi_prob", 0.0))
    fair = (p_poly + p_kalshi) / 2.0
    cheap = min(p_poly, p_kalshi)
    k_full = max(0.0, (fair - cheap) / max(0.001, 1.0 - cheap))
    k_sized = round(min(0.25, k_full * kelly_scale), 4)
    enriched_divs.append({{
        "title": row.get("polymarket_title", "")[:68],
        "polymarket_prob": p_poly,
        "kalshi_prob": p_kalshi,
        "spread_pp": row.get("spread_pp", 0.0),
        "net_edge_pp": row.get("net_edge_pp", 0.0),
        "kelly_fraction": k_sized,
        "signal": row.get("signal", "no_edge"),
    }})

top_funding = []
for row in funding[:10]:
    apr = float(row.get("annualized_apr_pct", 0.0))
    net_carry = round(apr - best_morpho_apy, 2)
    top_funding.append({{
        "coin": row.get("coin"),
        "mid_price": row.get("mid_price"),
        "annualized_apr_pct": apr,
        "binance_apr_pct": row.get("binance_apr_pct"),
        "bybit_apr_pct": row.get("bybit_apr_pct"),
        "net_carry_vs_morpho_pct": net_carry,
    }})

mean_abs_apr = (
    round(sum(abs(r["annualized_apr_pct"]) for r in top_funding) / len(top_funding), 2)
    if top_funding else 0.0
)

summary = {{
    "question": question,
    "fee_bps": fee_bps,
    "kelly_scale": kelly_scale,
    "matched_prediction_pairs": len(divergences),
    "actionable_divergences": sum(1 for d in divergences if d.get("net_edge_pp", 0) > 0),
    "top_divergences": enriched_divs[:5],
    "best_morpho_vault": best_morpho_name,
    "best_morpho_net_apy_pct": round(best_morpho_apy, 2),
    "mean_top10_abs_funding_apr_pct": mean_abs_apr,
    "top_funding": top_funding[:8],
    "fx_base": fx.get("base", "USD"),
    "fx_rates": fx.get("rates", {{}}),
    "dex_pair_count": len(dex_pairs),
}}

print("QUANT_SUMMARY_JSON_START")
print(json.dumps(summary, indent=2))
print("QUANT_SUMMARY_JSON_END")

# Build clean comparative SVG chart
chart_items = []
if enriched_divs and any(k in question.lower() for k in ("poly", "kalshi", "pred", "odds", "fed", "spread", "rate")):
    chart_title = "CROSS-VENUE PREDICTION SPREAD (PP) &amp; NET EDGE"
    for d in enriched_divs[:7]:
        chart_items.append((d["title"][:26], float(d["spread_pp"]), f"{{d['spread_pp']:+.1f}}pp"))
elif top_funding:
    chart_title = "HYPERLIQUID CARRY APR (%) NET OF MORPHO USDC BENCHMARK"
    for f in top_funding[:8]:
        chart_items.append((str(f["coin"]), float(f["net_carry_vs_morpho_pct"]), f"{{f['net_carry_vs_morpho_pct']:+.1f}}%"))

if chart_items:
    w = 660
    row_h = 28
    h = 44 + len(chart_items) * row_h + 24
    left = 190
    right = 575
    mid = left + (right - left) / 2.0
    max_v = max(10.0, max(abs(x[1]) for x in chart_items)) * 1.15
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {{w}} {{h}}" role="img" aria-label="Quantitative Market Chart">',
        f'<rect x="0.5" y="0.5" width="{{w - 1}}" height="{{h - 1}}" rx="8" fill="#fafafa" stroke="#e4e4e7"/>',
        f'<text x="16" y="24" fill="#71717a" font-size="10.5" font-weight="600" font-family="ui-monospace, monospace" letter-spacing="0.05em">{{chart_title}}</text>',
        f'<line x1="{{mid:.1f}}" y1="36" x2="{{mid:.1f}}" y2="{{h - 18}}" stroke="#d4d4d8" stroke-width="1"/>',
    ]
    for i, (lbl, val, txt) in enumerate(chart_items):
        y = 42 + i * row_h
        x = mid + (val / max_v) * ((right - left) / 2.0)
        rx = min(mid, x)
        rw = max(2.0, abs(x - mid))
        color = "#306aff" if val >= 0 else "#e11d48"
        svg.append(f'<text x="{{left - 10}}" y="{{y + 15}}" text-anchor="end" fill="#3f3f46" font-size="11" font-weight="600" font-family="ui-monospace, monospace">{{escape(lbl)}}</text>')
        svg.append(f'<rect x="{{rx:.1f}}" y="{{y + 4}}" width="{{rw:.1f}}" height="16" rx="3" fill="{{color}}"/>')
        svg.append(f'<text x="{{right + 10}}" y="{{y + 15}}" fill="#111114" font-size="11" font-weight="600" font-family="ui-monospace, monospace">{{escape(txt)}}</text>')
    svg.append("</svg>")
    print("<<SVG_START>>")
    print("".join(svg))
    print("<<SVG_END>>")
'''


def build_demo_pack_responses() -> dict[str, Any]:
    """Deterministic fixture payloads used ONLY when DEMO_MODE=1 is explicitly set."""
    return {
        "polymarket_list": {
            "markets": [
                {
                    "id": "pm-fed-jun",
                    "question": "Will the Federal Reserve cut interest rates at the June FOMC meeting?",
                    "slug": "fed-cut-june-fomc",
                    "outcomes": ["Yes", "No"],
                    "outcome_prices": [0.54, 0.46],
                    "volume": 14820000,
                    "volume_24h": 1920000,
                    "liquidity": 845000,
                    "end_date": "2026-06-18T18:00:00Z",
                    "active": True,
                    "closed": False,
                    "event_slug": "fed-decision-june",
                    "url": "https://polymarket.com/event/fed-decision-june",
                },
                {
                    "id": "pm-btc-150k",
                    "question": "Will Bitcoin reach $150,000 before December 2026?",
                    "slug": "btc-150k-dec-2026",
                    "outcomes": ["Yes", "No"],
                    "outcome_prices": [0.38, 0.62],
                    "volume": 22100000,
                    "volume_24h": 2650000,
                    "liquidity": 1120000,
                    "end_date": "2026-12-31T23:59:00Z",
                    "active": True,
                    "closed": False,
                    "event_slug": "bitcoin-150k-2026",
                    "url": "https://polymarket.com/event/bitcoin-150k-2026",
                },
                {
                    "id": "pm-us-recession",
                    "question": "US recession in 2026?",
                    "slug": "us-recession-2026",
                    "outcomes": ["Yes", "No"],
                    "outcome_prices": [0.29, 0.71],
                    "volume": 9100000,
                    "volume_24h": 780000,
                    "liquidity": 530000,
                    "end_date": "2026-12-31T23:59:00Z",
                    "active": True,
                    "closed": False,
                    "event_slug": "us-recession-2026",
                    "url": "https://polymarket.com/event/us-recession-2026",
                },
                {
                    "id": "pm-eth-5k",
                    "question": "Will Ethereum trade above $5,000 in Q3 2026?",
                    "slug": "eth-5000-q3-2026",
                    "outcomes": ["Yes", "No"],
                    "outcome_prices": [0.43, 0.57],
                    "volume": 6420000,
                    "volume_24h": 610000,
                    "liquidity": 410000,
                    "end_date": "2026-09-30T23:59:00Z",
                    "active": True,
                    "closed": False,
                    "event_slug": "eth-5k-q3-2026",
                    "url": "https://polymarket.com/event/eth-5k-q3-2026",
                },
            ]
        },
        "kalshi_list": {
            "markets": [
                {
                    "ticker": "KXFED-26JUN-CUT",
                    "title": "Fed interest rate cut at June FOMC meeting",
                    "event_ticker": "KXFED-26JUN",
                    "status": "open",
                    "yes_bid_dollars": "0.6100",
                    "yes_ask_dollars": "0.6300",
                    "last_price_dollars": "0.6200",
                    "volume_fp": "482500.00",
                    "volume_24h_fp": "71200.00",
                    "open_interest_fp": "298000.00",
                    "close_time": "2026-06-18T18:00:00Z",
                },
                {
                    "ticker": "KXBTC-26DEC-150K",
                    "title": "Bitcoin above $150,000 before December 2026",
                    "event_ticker": "KXBTC-26DEC",
                    "status": "open",
                    "yes_bid_dollars": "0.3100",
                    "yes_ask_dollars": "0.3300",
                    "last_price_dollars": "0.3200",
                    "volume_fp": "615000.00",
                    "volume_24h_fp": "94300.00",
                    "open_interest_fp": "341000.00",
                    "close_time": "2026-12-31T23:59:00Z",
                },
                {
                    "ticker": "KXREC-26-US",
                    "title": "United States recession in 2026",
                    "event_ticker": "KXREC-26",
                    "status": "open",
                    "yes_bid_dollars": "0.3200",
                    "yes_ask_dollars": "0.3400",
                    "last_price_dollars": "0.3300",
                    "volume_fp": "324000.00",
                    "volume_24h_fp": "41800.00",
                    "open_interest_fp": "185000.00",
                    "close_time": "2026-12-31T23:59:00Z",
                },
                {
                    "ticker": "KXETH-26Q3-5K",
                    "title": "Ethereum price above $5,000 in Q3 2026",
                    "event_ticker": "KXETH-26Q3",
                    "status": "open",
                    "yes_bid_dollars": "0.4200",
                    "yes_ask_dollars": "0.4400",
                    "last_price_dollars": "0.4300",
                    "volume_fp": "198000.00",
                    "volume_24h_fp": "22400.00",
                    "open_interest_fp": "114000.00",
                    "close_time": "2026-09-30T23:59:00Z",
                },
            ]
        },
        "hyperliquid_funding": {
            "fundingRates": [
                {
                    "coin": "HYPE",
                    "fundingRate": 0.000048,
                    "intervalHours": 1,
                    "annualizedRate": 0.42048,
                    "nextFundingTime": 1796958000000,
                    "binanceRate": None,
                    "bybitRate": 0.00018,
                },
                {
                    "coin": "SOL",
                    "fundingRate": 0.000031,
                    "intervalHours": 1,
                    "annualizedRate": 0.27156,
                    "nextFundingTime": 1796958000000,
                    "binanceRate": 0.00014,
                    "bybitRate": 0.00012,
                },
                {
                    "coin": "BTC",
                    "fundingRate": 0.000018,
                    "intervalHours": 1,
                    "annualizedRate": 0.15768,
                    "nextFundingTime": 1796958000000,
                    "binanceRate": 0.0001,
                    "bybitRate": 0.00011,
                },
                {
                    "coin": "ETH",
                    "fundingRate": 0.000014,
                    "intervalHours": 1,
                    "annualizedRate": 0.12264,
                    "nextFundingTime": 1796958000000,
                    "binanceRate": 0.00009,
                    "bybitRate": 0.00008,
                },
                {
                    "coin": "DOGE",
                    "fundingRate": -0.000022,
                    "intervalHours": 1,
                    "annualizedRate": -0.19272,
                    "nextFundingTime": 1796958000000,
                    "binanceRate": -0.00006,
                    "bybitRate": -0.00008,
                },
                {
                    "coin": "ARB",
                    "fundingRate": -0.000012,
                    "intervalHours": 1,
                    "annualizedRate": -0.10512,
                    "nextFundingTime": 1796958000000,
                    "binanceRate": 0.00005,
                    "bybitRate": 0.00004,
                },
            ]
        },
        "hyperliquid_mids": {
            "mids": {
                "BTC": "98420.50",
                "ETH": "3625.80",
                "SOL": "214.35",
                "HYPE": "28.90",
                "DOGE": "0.3420",
                "ARB": "1.18",
            }
        },
        "morpho_best_apy": {
            "tokenAddress": USDC_ETH_ADDRESS,
            "tokenSymbol": "USDC",
            "chainId": 1,
            "allVaults": [
                {
                    "address": "0xBEEF01735c132Ada46AA9aA4c54623cAA92A64CB",
                    "name": "Steakhouse USDC",
                    "chainId": 1,
                    "chainName": "ethereum",
                    "state": {
                        "apy": 0.0812,
                        "netApy": 0.0794,
                        "totalAssets": "248500000000000",
                        "totalAssetsUsd": 248500000.0,
                    },
                },
                {
                    "address": "0x8eB67A509616cd6A7c1B3c8C21D48FF57df3d458",
                    "name": "Gauntlet USDC Prime",
                    "chainId": 1,
                    "chainName": "ethereum",
                    "state": {
                        "apy": 0.0756,
                        "netApy": 0.0738,
                        "totalAssets": "182300000000000",
                        "totalAssetsUsd": 182300000.0,
                    },
                },
                {
                    "address": "0xdd0f28e19C1780eb6396170735D45153D261490d",
                    "name": "Re7 USDC Core",
                    "chainId": 1,
                    "chainName": "ethereum",
                    "state": {
                        "apy": 0.0684,
                        "netApy": 0.0669,
                        "totalAssets": "91200000000000",
                        "totalAssetsUsd": 91200000.0,
                    },
                },
            ],
        },
        "dexscreener_boosted": {
            "tokens": [
                {
                    "chainId": "solana",
                    "tokenAddress": "So11111111111111111111111111111111111111112",
                    "amount": 500,
                    "totalAmount": 2500,
                    "description": "Solana ecosystem liquidity leader (boosted listing)",
                    "url": "https://dexscreener.com/solana/sol",
                },
                {
                    "chainId": "base",
                    "tokenAddress": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
                    "amount": 250,
                    "totalAmount": 1100,
                    "description": "Base DeFi routing pair (boosted listing)",
                    "url": "https://dexscreener.com/base/usdc",
                },
            ]
        },
        "dexscreener_pairs": {
            "pairs": [
                {
                    "chainId": "solana",
                    "dexId": "raydium",
                    "pairAddress": "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2",
                    "baseToken": {"address": "So111", "name": "Solana", "symbol": "SOL"},
                    "quoteToken": {"address": "EPjFW", "name": "USD Coin", "symbol": "USDC"},
                    "priceUsd": "214.42",
                    "liquidity": {"usd": 64200000},
                    "volume": {"h24": 188500000},
                    "priceChange": {"h24": 4.25},
                    "fdv": 124000000000,
                    "url": "https://dexscreener.com/solana/58oqchx4",
                },
                {
                    "chainId": "base",
                    "dexId": "aerodrome",
                    "pairAddress": "0xcdac0d6c6c59727a65f871236188350531885c43",
                    "baseToken": {"address": "0x4200", "name": "Wrapped Ether", "symbol": "WETH"},
                    "quoteToken": {"address": "0x8335", "name": "USD Coin", "symbol": "USDC"},
                    "priceUsd": "3626.10",
                    "liquidity": {"usd": 49100000},
                    "volume": {"h24": 141200000},
                    "priceChange": {"h24": 1.85},
                    "fdv": 436000000000,
                    "url": "https://dexscreener.com/base/0xcdac0d6c",
                },
            ]
        },
        "frankfurter_fx": {
            "base": "USD",
            "date": "2026-12-10",
            "amount": 1.0,
            "rates": {"EUR": 0.9184, "GBP": 0.7812, "JPY": 151.45, "CHF": 0.8765},
        },
    }
