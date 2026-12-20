import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET

SECTIONS = [
    ("secserv", "Securities Services Priority (Max 1)"),
    ("macro", "US Overnight & Global Macro"),
    ("geopolitics", "Geopolitics & Policy"),
    ("banks_fintech", "Banks, Fintech & Payments"),
    ("digital_assets", "Digital Assets & Market Infrastructure"),
    ("india", "India"),
    ("malaysia", "Malaysia"),
    ("research", "Cyber, Tech & Research Papers"),
]

SYSTEM_PROMPT = """You are a strict news triage editor for a securities services professional.
Rules:
1. Use ONLY the provided candidate items. Do NOT invent, extrapolate, or backfill.
2. Max 1 item for 'secserv' (clearing, settlement, custody, depositories, collateral, FX plumbing, market reg/infra). If none qualifies, return [].
3. Max 5 items for every other section. If none qualifies, return [].
4. Separate Fact from Framing. Keep bullets concise.
5. Output STRICT JSON matching:
{"secserv":[...],"macro":[...],"geopolitics":[...],"banks_fintech":[...],"digital_assets":[...],"india":[...],"malaysia":[...],"research":[...]}
Each item: {"title":"","source":"","url":"","published":"","fact":"","framing":""}
"""

def fetch_rss(url: str) -> list[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "SecServBriefBot/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read()
    root = ET.fromstring(raw)
    items = []
    for elem in root.iter():
        if elem.tag.endswith("item"):
            title = (elem.findtext("title") or "").strip()
            link = (elem.findtext("link") or "").strip()
            pub = (elem.findtext("pubDate") or "").strip()
            desc = re.sub(r"<[^>]+>", " ", elem.findtext("description") or "")
            desc = re.sub(r"\s+", " ", desc).strip()[:240]
            if title and link:
                items.append({"title": title, "url": link, "published": pub, "snippet": desc})
    return items[:25]

def call_gemini(payload: dict) -> dict:
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        return {}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
    body = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": json.dumps(payload)}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(txt)
        except Exception:
            time.sleep(2 ** attempt)
    return {}

def enforce_caps(bucketed: dict, allowed_urls: set[str]) -> dict:
    out = {}
    for key, _ in SECTIONS:
        cap = 1 if key == "secserv" else 5
        rows = bucketed.get(key) or []
        valid = []
        for r in rows:
            if r.get("url") in allowed_urls and r.get("fact"):
                valid.append(r)
            if len(valid) >= cap:
                break
        out[key] = valid
    return out

def render_markdown(run_utc: str, out: dict, status_note: str = "") -> str:
    lines = [f"# Morning Securities & Macro Brief", f"_Generated (UTC): {run_utc}_"]
    if status_note:
        lines.append(f"_Status: {status_note}_")
    lines.append("")
    for key, label in SECTIONS:
        lines.append(f"## {label}")
        rows = out.get(key) or []
        if not rows:
            lines.append("—")
            lines.append("")
            continue
        for i, r in enumerate(rows, 1):
            lines.append(f"{i}. **[{r['title']}]({r['url']})** — {r.get('source','')}")
            lines.append(f"   - Fact: {r['fact']}")
            if r.get("framing"):
                lines.append(f"   - Framing: {r['framing']}")
        lines.append("")
    return "\n".join(lines)

def main():
    with open("feeds.json", encoding="utf-8") as f:
        cfg = json.load(f)
    max_candidates = int(cfg.get("max_candidates", 60))
    seen_hash = set()
    candidates = []
    failed_sources = []

    for src in cfg.get("sources", []):
        if src.get("kind") != "rss":
            continue
        try:
            for it in fetch_rss(src["url"]):
                h = hashlib.sha256((it["title"] + it["url"]).encode()).hexdigest()[:16]
                if h in seen_hash:
                    continue
                seen_hash.add(h)
                it["source"] = src["name"]
                it["section_hint"] = src["section"]
                candidates.append(it)
        except Exception:
            failed_sources.append(src["name"])

    candidates = candidates[:max_candidates]
    allowed_urls = {c["url"] for c in candidates}
    bucketed = call_gemini({"candidates": candidates}) if candidates else {}
    final = enforce_caps(bucketed, allowed_urls)

    status = ""
    if not candidates:
        status = "No RSS candidates fetched; sections left blank."
    elif not bucketed:
        status = "LLM unavailable or rate-limited; sections left blank."
    elif failed_sources:
        status = f"Skipped unreachable feeds: {', '.join(failed_sources)}"

    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
    md = render_markdown(now, final, status)
    os.makedirs("briefs", exist_ok=True)
    with open("briefs/latest.md", "w", encoding="utf-8") as f:
        f.write(md)

if __name__ == "__main__":
    main()
