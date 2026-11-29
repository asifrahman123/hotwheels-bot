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
    if len(parts) >= 2 and parts[-1] == "product-detail":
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


def check_product_status(url):
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    visible_text = " ".join(soup.get_text(" ", strip=True).lower().split())

    if any(phrase in visible_text for phrase in OUT_OF_STOCK_PHRASES):
        return "out_of_stock"
    if any(phrase in visible_text for phrase in IN_STOCK_PHRASES):
        return "in_stock"
    return "out_of_stock"


def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": False,
    }
    r = requests.post(url, json=payload, timeout=15)
    r.raise_for_status()


def main():
    state = load_state()
    listings = fetch_listing_urls()

    urls_to_check = list(listings.keys())[:320]
    current_statuses = {}

    for url in urls_to_check:
        try:
            current_statuses[url] = check_product_status(url)
            time.sleep(0.3)
        except requests.RequestException:
            if url in state:
                current_statuses[url] = state[url]["status"]

    if not state and current_statuses:
        for url, status in current_statuses.items():
            state[url] = {"title": listings[url], "status": status}
        save_state(state)
        print(f"First run: saved baseline status for {len(state)} items.")
        return

    alerts = []
    for url, new_status in current_statuses.items():
        title = listings.get(url, state.get(url, {}).get("title", title_from_url(url)))
        prev_status = state.get(url, {}).get("status")

        if prev_status is None:
            alerts.append(f"🆕 *New Listing ({new_status.replace('_', ' ').title()}):* {title}\n{url}")
        elif prev_status != new_status:
            if new_status == "in_stock":
                alerts.append(f"✅ *Back in Stock:* {title}\n{url}")
            elif new_status == "out_of_stock":
                alerts.append(f"❌ *Out of Stock:* {title}\n{url}")

        state[url] = {"title": title, "status": new_status}

    save_state(state)

    if alerts:
        send_telegram("\n\n".join(alerts[:15]))
        print(f"Sent {len(alerts)} stock alerts.")
    else:
        print("No stock status changes detected.")


if __name__ == "__main__":
    main()
