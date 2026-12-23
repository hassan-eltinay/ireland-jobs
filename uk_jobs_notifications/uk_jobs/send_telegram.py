import hashlib
import hmac
import html
import json
import os
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlencode, urlparse

import requests

BASE_DIR = Path(__file__).resolve().parent
RESULTS_FILE = BASE_DIR / "results.json"
SEEN_JOBS_FILE = BASE_DIR / "seen_jobs.json"

MAX_MESSAGES_PER_RUN = 15
IRELAND_FLAG = "🇮🇪"
VIEW_JOB_BUTTON_TEXT = "🔗 View job"
MONTH_NAMES = (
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
)


class NotificationError(Exception):
    """Raised when the notifier cannot safely run."""


def get_credentials():
    raw_token = (os.getenv("TELEGRAM_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()

    if not raw_token or not chat_id:
        raise NotificationError(
            "TELEGRAM_TOKEN or TELEGRAM_CHAT_ID is missing from the environment."
        )

    # Remove an accidental "bot" prefix without altering the rest of the token.
    token = raw_token[3:] if raw_token.startswith("bot") else raw_token
    return token, chat_id


def get_redirector_config():
    url = (os.getenv("REDIRECTOR_URL") or "").strip()
    secret = (os.getenv("REDIRECTOR_SECRET") or "").strip()

    if not url and not secret:
        return None

    if not url or not secret:
        raise NotificationError(
            "REDIRECTOR_URL and REDIRECTOR_SECRET must either both be set "
            "or both be empty."
        )

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise NotificationError("REDIRECTOR_URL must be a full http(s) URL.")

    return url, secret


def load_seen_urls(path=SEEN_JOBS_FILE):
    path = Path(path)
    if not path.exists():
        return set()

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise NotificationError(f"Could not read {path.name}: {exc}") from exc

    if not isinstance(data, list):
        raise NotificationError(f"{path.name} must contain a JSON list of job URLs.")

    return {item.strip() for item in data if isinstance(item, str) and item.strip()}


def save_seen_urls(seen_urls, path=SEEN_JOBS_FILE):
    path = Path(path)
    temp_path = path.with_name(f"{path.name}.tmp")
    payload = json.dumps(sorted(seen_urls), indent=2, ensure_ascii=False) + "\n"
    temp_path.write_text(payload, encoding="utf-8")
    temp_path.replace(path)


def format_published_date(value):
    raw = str(value or "").strip()
    try:
        published = date.fromisoformat(raw[:10])
    except ValueError as exc:
        raise ValueError(f"Invalid published_date: {value!r}") from exc

    return f"{published.day}-{MONTH_NAMES[published.month - 1]}-{published.year}"


def normalise_job(job):
    if not isinstance(job, dict):
        return None

    title = " ".join(str(job.get("title") or "").split())
    link = str(job.get("link") or "").strip()
    published_date = str(job.get("published_date") or "").strip()

    if not title or not link.startswith(("http://", "https://")):
        return None

    try:
        format_published_date(published_date)
    except ValueError:
        return None

    return {
        "title": title,
        "link": link,
        "published_date": published_date,
    }


def build_job_message(job):
    title = html.escape(job["title"], quote=False)
    published_date = html.escape(
        format_published_date(job["published_date"]), quote=False
    )

    text = f"{IRELAND_FLAG} <b>{title}</b>\n📅 Published: {published_date}"
    reply_markup = {
        "inline_keyboard": [[{"text": VIEW_JOB_BUTTON_TEXT, "url": job["link"]}]]
    }
    return text, reply_markup


def build_tracked_link(redirector_url, secret, chat_id, message_id, target_link):
    params = {
        "chat_id": str(chat_id),
        "message_id": str(message_id),
        "target": target_link,
    }
    signing_value = f"{params['chat_id']}:{params['message_id']}:{target_link}"
    params["sig"] = hmac.new(
        secret.encode("utf-8"),
        signing_value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    separator = "&" if "?" in redirector_url else "?"
    return f"{redirector_url}{separator}{urlencode(params)}"


def _telegram_error(response, data):
    description = ""
    if isinstance(data, dict):
        description = str(data.get("description") or "")
    if not description:
        description = getattr(response, "text", "") or "Unknown Telegram error"
    return f"HTTP {response.status_code}: {description}"


def send_job_to_telegram(
    job, token, chat_id, post=requests.post, redirector=None
):
    text, reply_markup = build_job_message(job)
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": reply_markup,
    }
    api_base = f"https://api.telegram.org/bot{token}"

    try:
        response = post(f"{api_base}/sendMessage", json=payload, timeout=30)
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        return False, str(exc), False, None

    if not (
        response.status_code == 200 and isinstance(data, dict) and data.get("ok")
    ):
        return False, _telegram_error(response, data), False, None

    if redirector is None:
        return True, None, False, None

    result = data.get("result")
    message_id = result.get("message_id") if isinstance(result, dict) else None
    if not isinstance(message_id, int):
        return True, None, False, "Telegram did not return a message_id."

    redirector_url, secret = redirector
    tracked_link = build_tracked_link(
        redirector_url, secret, chat_id, message_id, job["link"]
    )
    tracking_markup = {
        "inline_keyboard": [[{"text": VIEW_JOB_BUTTON_TEXT, "url": tracked_link}]]
    }
    edit_payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "reply_markup": tracking_markup,
    }

    try:
        edit_response = post(
            f"{api_base}/editMessageReplyMarkup", json=edit_payload, timeout=30
        )
        edit_data = edit_response.json()
    except (requests.RequestException, ValueError) as exc:
        return True, None, False, str(exc)

    if (
        edit_response.status_code == 200
        and isinstance(edit_data, dict)
        and edit_data.get("ok")
    ):
        return True, None, True, None

    return True, None, False, _telegram_error(edit_response, edit_data)


def notify_from_files(
    results_file=RESULTS_FILE,
    seen_file=SEEN_JOBS_FILE,
    token=None,
    chat_id=None,
    post=requests.post,
    redirector=None,
    max_messages=MAX_MESSAGES_PER_RUN,
):
    results_path = Path(results_file)
    if not results_path.exists():
        raise NotificationError(f"{results_path.name} not found. Run the scraper first.")

    try:
        raw_jobs = json.loads(results_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise NotificationError(f"Could not read {results_path.name}: {exc}") from exc

    if not isinstance(raw_jobs, list):
        raise NotificationError(
            f"{results_path.name} must contain a JSON list of jobs."
        )

    seen_urls = load_seen_urls(seen_file)

    candidates = []
    queued_links = set()
    skipped = 0

    for raw_job in raw_jobs:
        job = normalise_job(raw_job)
        if job is None:
            skipped += 1
            continue

        if job["link"] in seen_urls or job["link"] in queued_links:
            skipped += 1
            continue

        queued_links.add(job["link"])
        candidates.append(job)

    batch = candidates[:max_messages]
    pending = len(candidates) - len(batch)

    print("-" * 50)
    print("📊 [NOTIFICATION SUMMARY]")
    print(f"🔎 Jobs in results.json: {len(raw_jobs)}")
    print(f"✨ New jobs queued: {len(candidates)}")
    print(f"⏭️ Skipped (seen or incomplete): {skipped}")
    print(f"📡 Sending this run: {len(batch)}")
    print(
        "🔗 Opened tracking: "
        + ("enabled" if redirector is not None else "disabled (using direct job links)")
    )
    if pending:
        print(f"⏳ Left for next run: {pending}")
    print("-" * 50)

    sent = 0
    tracked = 0
    failed = 0

    for job in batch:
        ok, error, was_tracked, tracking_warning = send_job_to_telegram(
            job, token, chat_id, post=post, redirector=redirector
        )

        if ok:
            sent += 1
            if was_tracked:
                tracked += 1

            seen_urls.add(job["link"])
            save_seen_urls(seen_urls, seen_file)

            suffix = " (opened tracking enabled)" if was_tracked else ""
            print(f"✅ Sent: {job['title']}{suffix}")
            if tracking_warning:
                print(
                    f"⚠️ Opened tracking not enabled for '{job['title']}': "
                    f"{tracking_warning}"
                )
        else:
            failed += 1
            print(f"❌ Failed to send '{job['title']}': {error}")

    if not candidates:
        print("✅ No new jobs to notify.")

    if redirector is not None:
        print(f"🔗 Opened tracking enabled on {tracked}/{sent} sent message(s).")

    return {
        "total_jobs": len(raw_jobs),
        "new_jobs": len(candidates),
        "skipped": skipped,
        "sent": sent,
        "tracked": tracked,
        "failed": failed,
        "pending": pending,
    }


def main():
    try:
        token, chat_id = get_credentials()
        redirector = get_redirector_config()
        summary = notify_from_files(
            token=token, chat_id=chat_id, redirector=redirector
        )
    except NotificationError as exc:
        print(f"❌ Error: {exc}")
        return 1

    if summary["pending"]:
        print(f"ℹ️ {summary['pending']} new job(s) left for the next run.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
