import html
import json
import os
import re
import time
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
import requests

FIRSTCRY_URL = "https://www.firstcry.com/hot-wheels/0/0/113"
STATE_FILE = "stock_state.json"
DEFAULT_PINCODE = "783380"
MAX_PAGES = 6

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
FORCE_TEST_ALERT = os.environ.get("FORCE_TEST_ALERT", "false").strip().lower() == "true"

OUT_OF_STOCK_PHRASES = [
    "currently out of stock",
    "this product is out of stock",
    "sold out",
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


def fetch_listing_urls(page, max_pages=MAX_PAGES):
    found = {}
    for p in range(1, max_pages + 1):
        page_url = FIRSTCRY_URL if p == 1 else f"{FIRSTCRY_URL}?page={p}"
        try:
            page.goto(page_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            html_content = page.content()
        except Exception as exc:
            print(f"Stopped pagination at page {p}: {exc}")
            break

        soup = BeautifulSoup(html_content, "html.parser")
        new_on_page = 0

        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "hot-wheels" in href.lower():
                full_url = urljoin("https://www.firstcry.com", href.split("?")[0])
                if full_url not in found and "/hot-wheels/0/0/113" not in full_url:
                    found[full_url] = title_from_url(full_url)
                    new_on_page += 1

        print(f"Page {p}: found {new_on_page} new product links (total {len(found)}).")
        if p > 1 and new_on_page == 0:
            break

    return found


def extract_pricing_and_stock(visible_text, raw_html):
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
            mrp_fmt = f"{max(mrp_candidates):g}"
            price_str = f"₹{sale_fmt} (MRP ₹{mrp_fmt})"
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


def build_badge(event_type, qty_num):
    if event_type == "new":
        if qty_num is not None and qty_num <= 2:
            return "⚠️ ONLY 1 LEFT · NEW LISTING" if qty_num == 1 else f"⚠️ ONLY {qty_num} LEFT · NEW LISTING"
        return "🆕 NEW LISTING (IN STOCK)"
    if event_type == "new_oos":
        return "🆕 NEW LISTING · ❌ PAGE SAYS OUT OF STOCK"
    if event_type == "back_in_stock":
        if qty_num is not None and qty_num <= 2:
            return "⚠️ ONLY 1 LEFT · GRAB IT FAST" if qty_num == 1 else f"⚠️ ONLY {qty_num} LEFT · GRAB IT FAST"
        return "🟢 BACK IN STOCK"
    if event_type == "test":
        return "🧪 TEST ALERT"
    return "❌ PAGE SAYS OUT OF STOCK (CHECK SHORTLIST / CART)"


def inspect_product(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(1500)
    raw_html = page.content()
    soup = BeautifulSoup(raw_html, "html.parser")

    image_url = None
    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        image_url = urljoin(url, og_img["content"].strip())

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    visible_text = " ".join(soup.get_text(" ", strip=True).lower().split())
    price_str, qty_num, qty_str, delivery_str = extract_pricing_and_stock(visible_text, raw_html)

    if any(phrase in visible_text for phrase in OUT_OF_STOCK_PHRASES) or qty_num == 0:
        status = "out_of_stock"
    elif any(phrase in visible_text for phrase in IN_STOCK_PHRASES) or (qty_num and qty_num > 0):
        status = "in_stock"
    else:
        status = "out_of_stock"

    details = {
        "price": price_str,
        "qty_num": qty_num,
        "qty_str": qty_str,
        "delivery": delivery_str,
        "status": status,
    }
    return status, image_url, details


def send_car_alert(badge, title, product_url, image_url=None, details=None):
    details = details or {}
    safe_badge = html.escape(badge)
    safe_title = html.escape(title)
    safe_url = html.escape(product_url, quote=True)

    lines = [f"<b>{safe_badge}</b>", f"<b>{safe_title}</b>"]

    price_qty = [x for x in [details.get("price"), details.get("qty_str")] if x]
    if price_qty:
        lines.append(html.escape(" · ".join(price_qty)))

    if details.get("delivery"):
        lines.append(html.escape(details["delivery"]))

    if details.get("status") == "out_of_stock":
        lines.append(
            html.escape(f"💡 Tip: Try Shortlist / Add to Cart for pincode {PINCODE} even if page shows OOS.")
        )

    lines.append(f'<a href="{safe_url}">View on FirstCry</a>')
    caption = "\n".join(lines)[:1020]

    if image_url:
        photo_api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        photo_payload = {
            "chat_id": CHAT_ID,
            "photo": image_url,
            "caption": caption,
            "parse_mode": "HTML",
        }
        r = requests.post(photo_api, json=photo_payload, timeout=15)
        try:
            data = r.json()
        except ValueError:
            data = {"ok": False, "description": r.text}
        if r.ok and data.get("ok"):
            print(f"Sent photo alert for: {title}")
            return
        print(f"sendPhoto failed ({r.status_code}): {data.get('description')} — falling back to sendMessage")

    msg_api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    msg_payload = {
        "chat_id": CHAT_ID,
        "text": f"{caption}\n{product_url}"[:4090],
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    r = requests.post(msg_api, json=msg_payload, timeout=15)
    try:
        data = r.json()
    except ValueError:
        data = {"ok": False, "description": r.text}
    if not (r.ok and data.get("ok")):
        raise RuntimeError(f"Telegram sendMessage failed ({r.status_code}): {data.get('description')}")
    print(f"Sent text alert for: {title}")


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

        listings = fetch_listing_urls(page, max_pages=MAX_PAGES)
        filtered_urls = [
            url for url, title in listings.items() if matches_watchlist(title, url)
        ]
        urls_to_check = filtered_urls[:100]
        print(f"Matched {len(urls_to_check)} watchlist items out of {len(listings)} listings.")

        current_info = {}
        for url in urls_to_check:
            try:
                status, image_url, details = inspect_product(page, url)
                current_info[url] = (status, image_url, details)
            except Exception as exc:
                print(f"Failed inspecting {url}: {exc}")
                if url in state:
                    current_info[url] = (state[url]["status"], None, {"status": state[url]["status"]})

        browser.close()

    if not state and current_info:
        for url, (status, _, _) in current_info.items():
            state[url] = {"title": listings[url], "status": status}
        save_state(state)
        print(f"First run: saved baseline status for {len(state)} watchlist items.")
        if not FORCE_TEST_ALERT:
            return

    alerts = []
    for url, (new_status, image_url, details) in current_info.items():
        title = listings.get(url, title_from_url(url))
        prev_status = state.get(url, {}).get("status")

        if prev_status is None:
            badge = build_badge("new" if new_status == "in_stock" else "new_oos", details.get("qty_num"))
            alerts.append((badge, title, url, image_url, details))
        elif prev_status != new_status:
            if new_status == "in_stock":
                badge = build_badge("back_in_stock", details.get("qty_num"))
                alerts.append((badge, title, url, image_url, details))
            elif new_status == "out_of_stock":
                badge = build_badge("out_of_stock", details.get("qty_num"))
                alerts.append((badge, title, url, image_url, details))

        state[url] = {"title": title, "status": new_status}

    save_state(state)

    if not alerts and FORCE_TEST_ALERT:
        if current_info:
            sample_url, (_, sample_img, sample_details) = next(iter(current_info.items()))
            sample_title = listings.get(sample_url, title_from_url(sample_url))
        else:
            sample_url = FIRSTCRY_URL
            sample_img = None
            sample_details = {"status": "out_of_stock"}
            sample_title = "FirstCry Hot Wheels Watchlist Test"
        alerts.append((build_badge("test", None), sample_title, sample_url, sample_img, sample_details))

    if alerts:
        for badge, title, url, image_url, details in alerts[:15]:
            send_car_alert(badge, title, url, image_url, details)
            time.sleep(1.1)
        print(f"Sent {len(alerts[:15])} individual car alerts.")
    else:
        print("No stock status changes detected for watchlist items.")


if __name__ == "__main__":
    main()
