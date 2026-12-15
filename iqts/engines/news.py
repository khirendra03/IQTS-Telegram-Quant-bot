"""Engine 6: Financial News & Rule-Based Sentiment Intelligence (No Independent Orders)."""

from __future__ import annotations

import email.utils
import hashlib
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from iqts.database.connection import get_connection, transaction
from iqts.universe.security_master import list_instruments

POS_WORDS = ("surge", "beats", "profit jump", "dividend", "order win", "upgrade", "growth", "record revenue", "expansion")
NEG_WORDS = ("loss", "downgrade", "penalty", "fraud", "probe", "decline", "slump", "default", "warning", "fine")


@dataclass(frozen=True)
class ClassifiedNews:
    news_id: str
    symbol: str | None
    headline: str
    source: str
    category: str
    sentiment: str
    confidence: float
    published_at_utc: str
    source_url: str


def classify_headline(headline: str) -> tuple[str, str, float]:
    h = headline.lower()
    if any(k in h for k in ("q1", "q2", "q3", "q4", "quarter", "results", "ebitda", "profit")):
        cat = "QUARTERLY_RESULTS"
    elif any(k in h for k in ("dividend", "split", "bonus", "buyback", "merger")):
        cat = "CORPORATE_ACTION"
    elif any(k in h for k in ("sebi", "rbi", "regulator", "tax", "policy", "gst")):
        cat = "REGULATORY"
    elif any(k in h for k in ("ceo", "cfo", "board", "resign", "appoint")):
        cat = "MANAGEMENT"
    else:
        cat = "GENERAL"

    pos_hits = sum(1 for w in POS_WORDS if w in h)
    neg_hits = sum(1 for w in NEG_WORDS if w in h)
    if pos_hits > neg_hits:
        return cat, "POSITIVE", min(0.95, 0.60 + 0.12 * pos_hits)
    if neg_hits > pos_hits:
        return cat, "NEGATIVE", min(0.95, 0.60 + 0.12 * neg_hits)
    return cat, "NEUTRAL", 0.50


def normalize_rss_pubdate(raw: str | None) -> str:
    """Parse RFC 2822 / ISO RSS pubDate to UTC ISO-8601, or 'UNKNOWN' if missing/unparseable."""
    if not raw or not raw.strip():
        return "UNKNOWN"
    text = raw.strip()
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return "UNKNOWN"


def parse_rss_xml(db_path: Path, xml_text: str, source_label: str = "google_news_rss") -> list[ClassifiedNews]:
    root = ET.fromstring(xml_text)
    instruments = list_instruments(db_path, liquid_only=False)
    now_utc = datetime.now(timezone.utc).isoformat()
    results: list[ClassifiedNews] = []

    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_raw = (item.findtext("pubDate") or "").strip()
        pub_utc = normalize_rss_pubdate(pub_raw)
        if not title:
            continue

        matched_inst = None
        title_u = title.upper()
        for inst in instruments:
            if inst.nse_symbol and inst.nse_symbol in title_u:
                matched_inst = inst
                break

        cat, sent, conf = classify_headline(title)
        nid = hashlib.sha256(f"{title.lower()}|{source_label}".encode("utf-8")).hexdigest()[:16]
        cn = ClassifiedNews(
            news_id=nid,
            symbol=matched_inst.nse_symbol if matched_inst else None,
            headline=title,
            source=source_label,
            category=cat,
            sentiment=sent,
            confidence=round(conf, 2),
            published_at_utc=pub_utc,
            source_url=link,
        )
        results.append(cn)

        with transaction(db_path) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO news_items (
                    news_id, instrument_id, symbol, headline, source,
                    published_at_utc, published_at_raw, category, sentiment, confidence, source_url, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    cn.news_id,
                    matched_inst.instrument_id if matched_inst else None,
                    cn.symbol,
                    cn.headline,
                    cn.source,
                    cn.published_at_utc,
                    pub_raw or None,
                    cn.category,
                    cn.sentiment,
                    cn.confidence,
                    cn.source_url,
                    now_utc,
                ),
            )
    return results


def fetch_google_news_rss(db_path: Path, query: str | None = "NSE India stocks") -> list[ClassifiedNews]:
    clean_query = (query or "").strip() or "NSE India stocks"
    q = urllib.parse.quote(clean_query)
    url = f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        xml_text = resp.read().decode("utf-8", errors="replace")
    return parse_rss_xml(db_path, xml_text, source_label="google_news_rss")


def get_sentiment_summary(db_path: Path) -> dict[str, int]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT sentiment, COUNT(*) AS cnt FROM news_items GROUP BY sentiment;").fetchall()
    finally:
        conn.close()
    summary = {"POSITIVE": 0, "NEGATIVE": 0, "NEUTRAL": 0}
    for r in rows:
        summary[str(r["sentiment"])] = int(r["cnt"])
    return summary
