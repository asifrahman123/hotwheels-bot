import html
import json
import os
import re
import time
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup

FIRSTCRY_URL = "https://www.firstcry.com/hot-wheels/0/0/113"
STATE_FILE = "stock_state.json"

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9",
}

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


def load_state():
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state_dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state_dict, f, indent=2, sort_keys=True)


def fetch_listing_urls():
    resp = requests.get(FIRSTCRY_URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    found = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "hot-wheels" in href.lower():
            full_url = urljoin("https://www.firstcry.com", href.split("?")[0])
            if full_url not in found and "/hot-wheels/0/0/113" not in full_url:
                found[full_url] = title_from_url(full_url)
    return found


def inspect_product(url):
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    image_url = None
    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        image_url = urljoin(url, og_img["content"].strip())

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    visible_text = " ".join(soup.get_text(" ", strip=True).lower().split())

    if any(phrase in visible_text for phrase in OUT_OF_STOCK_PHRASES):
        status = "out_of_stock"
    elif any(phrase in visible_text for phrase in IN_STOCK_PHRASES):
        status = "in_stock"
    else:
        status = "out_of_stock"

    return status, image_url


def send_car_alert(badge, title, product_url, image_url=None):
    safe_badge = html.escape(badge)
    safe_title = html.escape(title)
    safe_url = html.escape(product_url, quote=True)
    caption = f'<b>{safe_badge}</b>\n<a href="{safe_url}">{safe_title}</a>'

    if image_url:
        photo_api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        photo_payload = {
            "chat_id": CHAT_ID,
            "photo": image_url,
            "caption": caption,
            "parse_mode": "HTML",
        }
        r = requests.post(photo_api, json=photo_payload, timeout=15)
        if r.ok:
            return

    msg_api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    msg_payload = {
        "chat_id": CHAT_ID,
        "text": f"<b>{safe_badge}</b>\n{safe_title}\n{product_url}",
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    r = requests.post(msg_api, json=msg_payload, timeout=15)
    r.raise_for_status()


def main():
    state = load_state()
    listings = fetch_listing_urls()

    urls_to_check = list(listings.keys())[:320]
    current_info = {}

    for url in urls_to_check:
        try:
            status, image_url = inspect_product(url)
            current_info[url] = (status, image_url)
            time.sleep(0.3)
        except requests.RequestException:
            if url in state:
                current_info[url] = (state[url]["status"], None)

    if not state and current_info:
        for url, (status, _) in current_info.items():
            state[url] = {"title": listings[url], "status": status}
        save_state(state)
        print(f"First run: saved baseline status for {len(state)} items.")
        return

    alerts = []
    for url, (new_status, image_url) in current_info.items():
        title = listings.get(url, title_from_url(url))
        prev_status = state.get(url, {}).get("status")

        if prev_status is None:
            alerts.append((f"🆕 New Listing ({new_status.replace('_', ' ').title()})", title, url, image_url))
        elif prev_status != new_status:
            if new_status == "in_stock":
                alerts.append(("✅ Back in Stock", title, url, image_url))
            elif new_status == "out_of_stock":
                alerts.append(("❌ Out of Stock", title, url, image_url))

        state[url] = {"title": title, "status": new_status}

    save_state(state)

    if alerts:
        # Cap at 15 individual alerts per run to avoid Telegram rate limits
        for badge, title, url, image_url in alerts[:15]:
            send_car_alert(badge, title, url, image_url)
            time.sleep(0.4)
        print(f"Sent {len(alerts[:15])} individual car alerts.")
    else:
        print("No stock status changes detected.")


if __name__ == "__main__":
    main()
