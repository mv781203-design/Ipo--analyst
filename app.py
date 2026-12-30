import re
from datetime import datetime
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
Tumhe sirf niche diye LIVE SCRAPED WEB PAGES, YAHOO FINANCE DATA, aur/ya UPLOADED RHP PDF ke basis par Hinglish mein sharp, zero-sugarcoating report deni hai.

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


def get_secret_gemini_key() -> str:
    try:
        return str(st.secrets.get("GEMINI_API_KEY", "")).strip()
    except Exception:
        return ""


def fetch_page_clean(url: str, max_chars: int = 8000) -> str:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    }
    resp = requests.get(url, headers=headers, timeout=10)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript", "aside"]):
        tag.decompose()

    parts = []
    # Preserve HTML tables as pipe-separated rows for accurate financial reading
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

    combined = "\n\n".join(parts)
    return combined[:max_chars]


def search_web(query: str, max_results: int = 6):
    results = []
    with DDGS() as ddgs:
        raw = ddgs.text(query, region="in-en", max_results=max_results)
        for r in raw or []:
            results.append({
                "title": r.get("title", ""),
                "url": r.get("href") or r.get("url") or "",
                "snippet": r.get("body") or r.get("snippet") or "",
            })
    return results


def filter_relevant(items, name: str):
    cleaned = re.sub(r"\b(ipo|ltd|limited|india|private|technologies|tech)\b", "", name, flags=re.I).strip()
    tokens = [t.lower() for t in cleaned.split() if len(t) >= 3]
    key = tokens[0] if tokens else name.lower().split()[0]

    seen, kept = set(), []
    for it in items:
        url = it.get("url", "")
        if not url or url in seen:
            continue
        hay = (it.get("title", "") + " " + it.get("snippet", "")).lower()
        if key in hay:
            seen.add(url)
            kept.append(it)
    return kept


def get_listed_stock_data(symbol_or_name: str):
    guess = symbol_or_name.strip().upper().replace(" ", "")
    candidates = [guess] if ("." in guess) else [f"{guess}.NS", f"{guess}.BO"]

    # If user typed full company name, try finding NSE ticker via search
    if " " in symbol_or_name.strip():
        hits = search_web(f"{symbol_or_name} NSE ticker symbol Yahoo Finance", max_results=3)
        for h in hits:
            m = re.search(r"\b([A-Z]{2,15}\.(?:NS|BO))\b", h["title"] + " " + h["url"] + " " + h["snippet"])
            if m and m.group(1) not in candidates:
                candidates.insert(0, m.group(1))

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
                        fin_df = (fin.loc[wanted].iloc[:, :3] / 1e7).round(2)  # ₹ Cr approx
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
st.caption("Server-Side Live Scraping (Chittorgarh • InvestorGain • Screener • Yahoo Finance) — Zero CORS Errors")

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
    st.info("Tip: Streamlit Cloud Settings → Secrets mein `GEMINI_API_KEY = \"AIza...\"` daal doge toh baar-baar key nahi daalni padegi.")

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
        else:
            st.warning("Yahoo Finance pe exact ticker nahi mila—web search se data nikaal rahe hain.")

    if query.strip():
        with st.spinner("Chittorgarh, InvestorGain, Screener aur News search ho rahe hain..."):
            q1 = f'"{query}" IPO site:chittorgarh.com OR site:investorgain.com OR site:screener.in'
            q2 = f'"{query}" {"IPO GMP subscription price band OFS financials" if mode == "IPO Analysis" else "NSE stock quarterly results debt red flags"}'
            raw_hits = search_web(q1, 5) + search_web(q2, 6)
            filtered = filter_relevant(raw_hits, query.strip())
            if not filtered:
                filtered = raw_hits[:5]

            for item in filtered[:5]:
                url = item["url"]
                sources_list.append(item)
                page_text = ""
                try:
                    page_text = fetch_page_clean(url, max_chars=7000)
                except Exception:
                    page_text = item["snippet"]
                collected_blocks.append(f"=== SOURCE: {item['title']} ({url}) ===\n{page_text}")

    full_context = "\n\n".join(collected_blocks)
    pdf_bytes = pdf_file.read() if pdf_file else None

    if gemini_key.strip():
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
        st.info("Sidebar mein Gemini Free Key nahi daali hai — isliye niche raw scraped data aur AI-ready prompt diya hai.")

    with st.expander(f"🔎 Verified Scraped Sources ({len(sources_list)})"):
        for s in sources_list:
            st.markdown(f"- **[{s['title']}]({s['url']})**  \n  {s['snippet']}")

    if full_context:
        with st.expander("📋 Copy Full Scraped Data + Prompt (Bina API Key ke kisi bhi AI mein paste karne ke liye)"):
            st.code(SYSTEM_PROMPT + f"\n\nTarget: {query}\n\n" + full_context[:15000], language="markdown")
