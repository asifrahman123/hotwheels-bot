import json
import os
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

FIRSTCRY_URL = "https://www.firstcry.com/hot-wheels/0/0/113"
SEEN_FILE = "seen_items.json"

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


def load_seen():
    if not os.path.exists(SEEN_FILE):
        return set()
    with open(SEEN_FILE, "r", encoding="utf-8") as f:
        return set(json.load(f))


def save_seen(seen_set):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_set)), f, indent=2)


def fetch_hotwheels():
    resp = requests.get(FIRSTCRY_URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    found = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        title = " ".join(a.get_text(" ", strip=True).split())
        if "hot-wheels" in href.lower() and len(title) > 4:
            full_url = urljoin("https://www.firstcry.com", href.split("?")[0])
            if full_url not in found and "/hot-wheels/0/0/113" not in full_url:
                found[full_url] = title
    return found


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
    seen = load_seen()
    current_items = fetch_hotwheels()

    if not seen and current_items:
        save_seen(set(current_items.keys()))
        print(f"First run: saved {len(current_items)} existing items.")
        return

    new_items = {url: title for url, title in current_items.items() if url not in seen}

    if new_items:
        lines = ["🚗 New Hot Wheels on FirstCry!"]
        for url, title in list(new_items.items())[:15]:
            lines.append(f"• {title}\n{url}")
        send_telegram("\n\n".join(lines))
        seen.update(new_items.keys())
        save_seen(seen)
        print(f"Sent alert for {len(new_items)} new items.")
    else:
        print("No new items found.")


if __name__ == "__main__":
    main()
