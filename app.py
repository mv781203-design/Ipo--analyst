import re
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import parse_qs, quote_plus, urlparse
import pandas as pd
import requests
import streamlit as st
import yfinance as yf
from bs4 import BeautifulSoup
from ddgs import DDGS
from google import genai
from google.genai import types

st.set_page_config(page_title="Ruthless IPO & Stock Terminal", page_icon="📊", layout="wide")

SYSTEM_PROMPT = """Tum ek ruthless Indian Stock Market aur IPO Research Analyst ho.
Tumhe sirf niche diye LIVE SCRAPED WEB PAGES, SCREENER/YAHOO DATA, aur/ya UPLOADED RHP PDF ke basis par Hinglish mein sharp, zero-sugarcoating report deni hai.

STRICT RULES:
1. Roundup articles mein kai doosre IPOs ka data hota hai — sirf TARGET IPO/STOCK ka verified data hi likho. Doosre IPO ka GMP/price mix mat karo.
2. Agar koi number data mein clearly nahi mila, toh guess mat karo — seedha "Data verify nahi hua" likho.

Output exact 5 sections mein do:
### 1. Financial Snapshot (3-Year Table)
Markdown table: FY-2, FY-1, FY-Latest ke Revenue, EBITDA, EBITDA Margin %, PAT, Debt (₹ Cr mein) aur Valuation (P/E vs Peers).

### 2. RHP / Business Red Flags (EXPOSE)
- One-time / exceptional gains (insurance claim, asset sale, pre-IPO jump).
- OFS vs Fresh Issue exact % (promoters kitna exit kar rahe hain).
- Customer concentration, rising receivables/debt, litigation, capex delay risk.

### 3. Anchor & Lock-in Tracker
- Top anchor investors ke naam + exact 30-day aur 90-day lock-in expiry dates.

### 4. Social & Market Sentiment
- Latest GMP (₹ aur %), QIB/NII/Retail subscription, hype vs reality.

### 5. Action Plan (APPLY / AVOID / LISTING GAIN ONLY)
- Clear decision, key support/resistance zones, aur strict Risk Level."""

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}


def get_secret_gemini_key() -> str:
    try:
        return str(st.secrets.get("GEMINI_API_KEY", "")).strip()
    except Exception:
        return ""


def clean_html_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    return re.sub(r"\s+", " ", BeautifulSoup(raw_html, "html.parser").get_text(" ", strip=True)).strip()


def fetch_page_clean(url: str, max_chars: int = 8000) -> str:
    resp = requests.get(url, headers=HEADERS, timeout=8)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "aside"]):
        tag.decompose()

    parts = []
    for tbl in soup.find_all("table")[:8]:
        rows_txt = []
        for tr in tbl.find_all("tr")[:25]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if any(cells):
                rows_txt.append(" | ".join(cells))
        if rows_txt:
            parts.append("[TABLE]\n" + "\n".join(rows_txt))
        tbl.decompose()

    body_txt = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
    if body_txt:
        parts.append(body_txt)
    return "\n\n".join(parts)[:max_chars]


def search_bing_rss(query: str, max_results: int = 7):
    out = []
    try:
        url = f"https://www.bing.com/news/search?q={quote_plus(query)}&format=rss&mkt=en-IN"
        r = requests.get(url, headers=HEADERS, timeout=8)
        r.raise_for_status()
        root = ET.fromstring(r.text)
        for item in root.findall(".//item")[:max_results]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            # Unwrap Bing apiclick URL if present
            if "bing.com/news/apiclick" in link:
                qs = parse_qs(urlparse(link).query)
                link = qs.get("url", [link])[0]
            desc = clean_html_text(item.findtext("description") or "")
            pub = (item.findtext("pubDate") or "").strip()
            if link and title:
                out.append({"title": title, "url": link, "snippet": f"{pub} — {desc}"})
    except Exception:
        pass
    return out


def search_google_news_rss(query: str, max_results: int = 7):
    out = []
    try:
        url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-IN&gl=IN&ceid=IN:en"
        r = requests.get(url, headers=HEADERS, timeout=8)
        r.raise_for_status()
        root = ET.fromstring(r.text)
        for item in root.findall(".//item")[:max_results]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = clean_html_text(item.findtext("description") or "")
            pub = (item.findtext("pubDate") or "").strip()
            if link and title:
                out.append({"title": title, "url": link, "snippet": f"{pub} — {desc}"})
    except Exception:
        pass
    return out


def search_screener_api(name: str):
    out = []
    try:
        cleaned = re.sub(r"\b(ipo|ltd|limited)\b", "", name, flags=re.I).strip()
        r = requests.get(
            f"https://www.screener.in/api/company/search/?q={quote_plus(cleaned or name)}",
            headers=HEADERS,
            timeout=6,
        )
        if r.ok:
            data = r.json()
            for row in (data or [])[:2]:
                if row.get("url"):
                    out.append({
                        "title": f"Screener.in — {row.get('name', name)}",
                        "url": "https://www.screener.in" + row["url"],
                        "snippet": "Official Screener company financials & peer valuation page.",
                    })
    except Exception:
        pass
    return out


def search_ddgs_safe(query: str, max_results: int = 6):
    for backend in ["duckduckgo", "bing", "brave"]:
        try:
            with DDGS() as ddgs:
                raw = ddgs.text(query, region="in-en", backend=backend, max_results=max_results)
                if raw:
                    return [
                        {
                            "title": r.get("title", ""),
                            "url": r.get("href") or r.get("url") or "",
                            "snippet": r.get("body") or r.get("snippet") or "",
                        }
                        for r in raw
                        if r.get("href") or r.get("url")
                    ]
        except Exception:
            continue
    return []


def search_web_resilient(query: str, target_name: str):
    results = []
    results.extend(search_screener_api(target_name))
    results.extend(search_ddgs_safe(query, max_results=6))
    results.extend(search_bing_rss(query, max_results=7))
    results.extend(search_google_news_rss(query, max_results=7))

    # Deduplicate by URL
    seen, unique = set(), []
    for r in results:
        u = r.get("url", "")
        if u and u not in seen:
            seen.add(u)
            unique.append(r)
    return unique


def filter_relevant(items, name: str):
    cleaned = re.sub(r"\b(ipo|ltd|limited|india|private|technologies|tech)\b", "", name, flags=re.I).strip()
    tokens = [t.lower() for t in cleaned.split() if len(t) >= 3]
    key = tokens[0] if tokens else name.lower().split()[0]

    kept = []
    for it in items:
        hay = (it.get("title", "") + " " + it.get("snippet", "") + " " + it.get("url", "")).lower()
        if key in hay:
            kept.append(it)
    return kept or items[:6]


def get_listed_stock_data(symbol_or_name: str):
    guess = symbol_or_name.strip().upper().replace(" ", "")
    candidates = [guess] if ("." in guess) else [f"{guess}.NS", f"{guess}.BO"]

    for tick in candidates:
        try:
            t = yf.Ticker(tick)
            info = t.info or {}
            price = info.get("currentPrice") or info.get("regularMarketPrice")
            if price:
                fin = t.financials
                fin_df = pd.DataFrame()
                if fin is not None and not fin.empty:
                    wanted = [r for r in ["Total Revenue", "EBITDA", "Net Income"] if r in fin.index]
                    if wanted:
                        fin_df = (fin.loc[wanted].iloc[:, :3] / 1e7).round(2)
                        fin_df.columns = [str(c)[:10] for c in fin_df.columns]
                return tick, info, fin_df
        except Exception:
            continue
    return None, {}, pd.DataFrame()


def run_gemini(api_key: str, model: str, prompt_text: str, pdf_bytes: bytes | None = None) -> str:
    client = genai.Client(api_key=api_key)
    contents = [prompt_text]
    if pdf_bytes:
        contents.append(types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"))
    resp = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            temperature=0.2,
        ),
    )
    return (resp.text or "").strip()


# ---------------- UI ----------------
st.title("📊 Ruthless Indian IPO & Stock Analyst")
st.caption("4-Layer Resilient Search (Screener • Bing/Google News • DuckDuckGo • Yahoo Finance)")

with st.sidebar:
    st.header("⚙️ AI Settings (Free Tier)")
    default_key = get_secret_gemini_key()
    gemini_key = st.text_input(
        "Gemini Free API Key (aistudio.google.com/apikey)",
        value=default_key,
        type="password",
        help="Optional: Bina key ke bhi live scraped pages & Yahoo Finance tables dikhenge.",
    )
    model_choice = st.selectbox("Free Model", ["gemini-3.8-flash", "gemini-3.5-flash-lite"])
    st.markdown("---")
    st.info("Tip: Manage app → Settings → Secrets mein `GEMINI_API_KEY = \"AIza...\"` daalne se key save rehti hai.")

mode = st.radio("Select Mode", ["IPO Analysis", "Listed Stock (NSE/BSE)"], horizontal=True)
col1, col2 = st.columns([3, 1])
with col1:
    query = st.text_input("IPO ya Stock ka naam / NSE Ticker daalo", placeholder="e.g., Oswal Cables  ya  TATAMOTORS")
with col2:
    st.write("")
    st.write("")
    run_btn = st.button("Analyze Now", type="primary", use_container_width=True)

pdf_file = st.file_uploader("Optional: RHP / DRHP PDF Upload (Full Red-Flag Post-Mortem ke liye)", type=["pdf"])

if run_btn:
    if not query.strip() and not pdf_file:
        st.error("Pehle IPO/Stock ka naam likho ya RHP PDF upload karo.")
        st.stop()

    collected_blocks = []
    sources_list = []

    if mode == "Listed Stock (NSE/BSE)" and query.strip():
        with st.spinner("Yahoo Finance NSE/BSE data fetch ho raha hai..."):
            tick, info, fin_df = get_listed_stock_data(query.strip())
        if tick:
            st.subheader(f"Live Market Snapshot: {info.get('longName', tick)} ({tick})")
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("CMP (₹)", info.get("currentPrice") or info.get("regularMarketPrice") or "N/A")
            m2.metric("Trailing P/E", round(info["trailingPE"], 2) if info.get("trailingPE") else "N/A")
            m3.metric("Market Cap (₹ Cr)", round(info["marketCap"] / 1e7, 0) if info.get("marketCap") else "N/A")
            m4.metric("Total Debt (₹ Cr)", round(info["totalDebt"] / 1e7, 0) if info.get("totalDebt") else "N/A")
            if not fin_df.empty:
                st.write("**3-Year Financials (Approx ₹ Cr):**")
                st.dataframe(fin_df, use_container_width=True)
                collected_blocks.append(f"[YAHOO FINANCE {tick}]\nInfo: PE={info.get('trailingPE')}, Debt={info.get('totalDebt')}\n{fin_df.to_string()}")

    if query.strip():
        with st.spinner("Screener, Bing/Google News aur IPO sources fetch ho rahe hain..."):
            q_search = f"{query} IPO GMP subscription price band financials" if mode == "IPO Analysis" else f"{query} NSE stock results debt"
            raw_hits = search_web_resilient(q_search, query.strip())
            filtered = filter_relevant(raw_hits, query.strip())

            for item in filtered[:6]:
                url = item["url"]
                sources_list.append(item)
                if "news.google.com" in url:
                    page_text = item["snippet"]
                else:
                    try:
                        page_text = fetch_page_clean(url, max_chars=7000)
                    except Exception:
                        page_text = item["snippet"]
                collected_blocks.append(f"=== SOURCE: {item['title']} ({url}) ===\n{page_text}")

    full_context = "\n\n".join(collected_blocks)
    pdf_bytes = pdf_file.read() if pdf_file else None

    if not full_context and not pdf_bytes:
        st.warning("Is naam se live results nahi mile. Spelling check karo ya RHP PDF upload karo.")
    elif gemini_key.strip():
        with st.spinner(f"{model_choice} se Ruthless 5-Point Report ban rahi hai..."):
            try:
                user_msg = (
                    f"Target: {query or pdf_file.name}\n"
                    f"Mode: {mode}\n"
                    f"Today's Date: {datetime.now().strftime('%d %b %Y')}\n\n"
                    f"LIVE FETCHED DATA:\n{full_context[:45000]}"
                )
                report = run_gemini(gemini_key.strip(), model_choice, user_msg, pdf_bytes)
                st.markdown("---")
                st.markdown(report)
                st.download_button("Download Report (.md)", report, file_name=f"{(query or 'ipo').replace(' ', '_')}_report.md")
            except Exception as e:
                st.error(f"Gemini Error: {e}")
    else:
        st.info("Upar-left `>` Sidebar mein Gemini Free Key daalne par wahin 5-Point AI Verdict banega. Tab tak niche verified sources & prompt dekho:")

    if sources_list:
        with st.expander(f"🔎 Verified Live Sources ({len(sources_list)})", expanded=not bool(gemini_key.strip())):
            for s in sources_list:
                st.markdown(f"- **[{s['title']}]({s['url']})**  \n  {s['snippet']}")

    if full_context:
        with st.expander("📋 Copy Full Scraped Data + Prompt"):
            st.code(SYSTEM_PROMPT + f"\n\nTarget: {query}\n\n" + full_context[:15000], language="markdown")
