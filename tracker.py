import html
import json
import os
import re
import time
from urllib.parse import quote_plus, urljoin, urlparse
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
import requests

SEARCH_BASE_URL = "https://www.firstcry.com/search?q="
FALLBACK_CATEGORY_URL = "https://www.firstcry.com/hot-wheels/0/0/113"
STATE_FILE = "stock_state.json"
DEFAULT_PINCODE = "783380"
MAX_ALERTS_PER_RUN = 20

WATCHLIST_KEYWORDS = [
    "porsche",
    "nissan",
    "skyline",
    "lincoln continental",
    "ferrari",
    "bmw",
]

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()
PINCODE = os.environ.get("FIRSTCRY_PINCODE", DEFAULT_PINCODE).strip() or DEFAULT_PINCODE
ALERT_ALL_MATCHES = os.environ.get("ALERT_ALL_MATCHES", "false").strip().lower() == "true"

OUT_OF_STOCK_PHRASES = [
    "currently out of stock",
    "this product is out of stock",
    "sold out",
    "notify me",
]

IN_STOCK_PHRASES = [
    "add to cart",
    "buy now",
]


def title_from_url(url):
    parts = [p for p in urlparse(url).path.split("/") if p]
    if len(parts) >= 3 and parts[-1] == "product-detail" and parts[-2].isdigit():
        slug = parts[-3]
    elif len(parts) >= 2 and parts[-1] == "product-detail":
        slug = parts[-2]
    elif parts:
        slug = parts[-1]
    else:
        return "Hot Wheels Item"
    slug = re.sub(r"-\d+$", "", slug)
    return slug.replace("-", " ").title()


def is_hot_wheels_relevant(title, url):
    text = f"{title} {url}".lower().replace("-", " ")
    if "hot wheels" in text or "hotwheels" in text or "hot-wheels" in url.lower():
        return True
    return any(kw in text for kw in WATCHLIST_KEYWORDS)


def matches_watchlist(title, url):
    haystack = f"{title} {url}".lower().replace("-", " ")
    return any(kw.lower() in haystack for kw in WATCHLIST_KEYWORDS)


def load_state():
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state_dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state_dict, f, indent=2, sort_keys=True)


def collect_candidate_urls(page):
    found = {}

    for kw in WATCHLIST_KEYWORDS:
        query = quote_plus(f"hot wheels {kw}")
        search_url = f"{SEARCH_BASE_URL}{query}"
        try:
            page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2000)
            soup = BeautifulSoup(page.content(), "html.parser")
            added = 0
            for a in soup.find_all("a", href=True):
                href = a["href"]
                full_url = urljoin("https://www.firstcry.com", href.split("?")[0])
                if "/product-detail" in full_url or "hot-wheels" in full_url.lower():
                    inferred_title = a.get_text(" ", strip=True) or title_from_url(full_url)
                    if is_hot_wheels_relevant(inferred_title, full_url) and matches_watchlist(inferred_title, full_url):
                        if full_url not in found:
                            found[full_url] = inferred_title
                            added += 1
            print(f"Search '{kw}': found {added} matching product links.")
        except Exception as exc:
            print(f"Search error for '{kw}': {exc}")

    # Also check main Hot Wheels page for any additional matching items
    try:
        page.goto(FALLBACK_CATEGORY_URL, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)
        soup = BeautifulSoup(page.content(), "html.parser")
        cat_added = 0
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "hot-wheels" in href.lower():
                full_url = urljoin("https://www.firstcry.com", href.split("?")[0])
                if full_url not in found and "/hot-wheels/0/0/113" not in full_url:
                    inferred_title = a.get_text(" ", strip=True) or title_from_url(full_url)
                    if matches_watchlist(inferred_title, full_url):
                        found[full_url] = inferred_title
                        cat_added += 1
        print(f"Category page: found {cat_added} additional matching links.")
    except Exception as exc:
        print(f"Category page error: {exc}")

    return found


def extract_details(visible_text, raw_html):
    prices = [
        float(m.replace(",", ""))
        for m in re.findall(r"(?:₹|rs\.?\s*)(\d[\d,]*(?:\.\d{1,2})?)", visible_text)
    ]
    price_str = None
    if prices:
        sale_price = prices[0]
        mrp_candidates = [p for p in prices[1:] if p > sale_price]
        sale_fmt = f"{sale_price:g}"
        if mrp_candidates:
            price_str = f"₹{sale_fmt} (MRP ₹{max(mrp_candidates):g})"
        else:
            price_str = f"₹{sale_fmt}"

    qty_num = None
    qty_match = re.search(r"\b(\d{1,4})\s+(?:available|left|in stock)\b", visible_text)
    if qty_match:
        qty_num = int(qty_match.group(1))
    else:
        json_qty = re.search(r'"(?:stock|qty|quantity|avail_qty)"\s*:\s*(\d+)', raw_html.lower())
        if json_qty:
            val = int(json_qty.group(1))
            if 0 <= val <= 5000:
                qty_num = val

    qty_str = f"{qty_num} available" if qty_num is not None else None

    delivery_str = None
    if PINCODE and PINCODE in visible_text:
        deliv_match = re.search(
            rf"{re.escape(PINCODE)}[^.!?\n]{{0,90}}(?:delivery|get it|tomorrow|day|available)",
            visible_text,
        )
        if deliv_match:
            delivery_str = f"🚚 {deliv_match.group(0).strip()}"

    return price_str, qty_num, qty_str, delivery_str


def inspect_product(page, url, fallback_title):
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(2000)
    raw_html = page.content()
    soup = BeautifulSoup(raw_html, "html.parser")

    heading = soup.find(["h1", "h2"])
    title = heading.get_text(" ", strip=True) if heading else fallback_title
    if not title or len(title) < 4:
        title = title_from_url(url)

    image_url = None
    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        image_url = urljoin(url, og_img["content"].strip())

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    visible_text = " ".join(soup.get_text(" ", strip=True).lower().split())
    price_str, qty_num, qty_str, delivery_str = extract_details(visible_text, raw_html)

    has_oos = any(p in visible_text for p in OUT_OF_STOCK_PHRASES) or qty_num == 0
    has_add_to_cart = any(p in visible_text for p in IN_STOCK_PHRASES) or (qty_num and qty_num > 0)

    if has_add_to_cart and not has_oos:
        status = "in_stock"
    elif has_oos:
        status = "out_of_stock"
    else:
        status = "in_stock" if has_add_to_cart else "out_of_stock"

    details = {
        "title": title,
        "price": price_str,
        "qty_num": qty_num,
        "qty_str": qty_str,
        "delivery": delivery_str,
        "status": status,
    }
    return status, image_url, details


def send_telegram_alert(badge, title, product_url, image_url=None, details=None):
    details = details or {}
    safe_badge = html.escape(badge)
    safe_title = html.escape(title)
    safe_url = html.escape(product_url, quote=True)

    lines = [f"<b>{safe_badge}</b>", f"<b>{safe_title}</b>"]

    meta = [x for x in [details.get("price"), details.get("qty_str")] if x]
    if meta:
        lines.append(html.escape(" · ".join(meta)))

    if details.get("delivery"):
        lines.append(html.escape(details["delivery"]))

    if details.get("status") != "in_stock":
        lines.append(
            html.escape(f"Check Shortlist / Add to Cart on FirstCry for pincode {PINCODE} in case item is deliverable.")
        )

    lines.append(f'<a href="{safe_url}">Open Product on FirstCry</a>')
    caption = "\n".join(lines)[:1020]

    if image_url:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
            json={
                "chat_id": CHAT_ID,
                "photo": image_url,
                "caption": caption,
                "parse_mode": "HTML",
            },
            timeout=15,
        )
        try:
            payload = r.json()
        except ValueError:
            payload = {"ok": False, "description": r.text}
        if r.ok and payload.get("ok"):
            print(f"Sent photo alert: {title}")
            return
        print(f"Photo send failed ({payload.get('description')}); sending text message.")

    r = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={
            "chat_id": CHAT_ID,
            "text": f"{caption}\n{product_url}"[:4090],
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        },
        timeout=15,
    )
    try:
        payload = r.json()
    except ValueError:
        payload = {"ok": False, "description": r.text}
    if not (r.ok and payload.get("ok")):
        raise RuntimeError(f"Telegram API error: {payload.get('description')}")
    print(f"Sent text alert: {title}")


def main():
    state = load_state()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            locale="en-IN",
        )
        page = context.new_page()
        candidates = collect_candidate_urls(page)
        print(f"Total unique watchlist candidates: {len(candidates)}")

        results = {}
        for url, fallback_title in candidates.items():
            try:
                status, image_url, details = inspect_product(page, url, fallback_title)
                results[url] = (status, image_url, details)
            except Exception as exc:
                print(f"Error inspecting {url}: {exc}")
                if url in state:
                    results[url] = (
                        state[url].get("status", "out_of_stock"),
                        None,
                        {"title": state[url].get("title", fallback_title), "status": state[url].get("status", "out_of_stock")},
                    )

        browser.close()

    alerts = []
    for url, (new_status, image_url, details) in results.items():
        title = details.get("title") or candidates.get(url) or title_from_url(url)
        prev_status = state.get(url, {}).get("status")
        is_new = url not in state

        if is_new:
            badge = "🆕 NEW LISTING · IN STOCK" if new_status == "in_stock" else "🆕 NEW LISTING · OUT OF STOCK"
            alerts.append((badge, title, url, image_url, details))
        elif prev_status != new_status:
            badge = "🟢 BACK IN STOCK" if new_status == "in_stock" else "🔴 WENT OUT OF STOCK"
            alerts.append((badge, title, url, image_url, details))
        elif ALERT_ALL_MATCHES:
            badge = "🟢 IN STOCK" if new_status == "in_stock" else "⚪ OUT OF STOCK"
            alerts.append((badge, title, url, image_url, details))

        state[url] = {"title": title, "status": new_status}

    save_state(state)

    for badge, title, url, image_url, details in alerts[:MAX_ALERTS_PER_RUN]:
        send_telegram_alert(badge, title, url, image_url, details)
        time.sleep(1.1)

    print(f"Done. Alerts sent: {min(len(alerts), MAX_ALERTS_PER_RUN)} / {len(alerts)}.")


if __name__ == "__main__":
    main()
