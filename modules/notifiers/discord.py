import os
import time
import requests
from loguru import logger

import modules.notifiers.embeds.zendesk as zendesk_embeds
import modules.notifiers.embeds.blog as blog_embeds
from modules.core.constants import ZENDESK_SOURCES, BLOG_SOURCE
from modules.core.exceptions import parse_retry_after
from modules.notifiers.embeds import MAX_FIELD_VALUE_LEN, truncate


class DiscordNotifier:
    WEBHOOK_LABELS = ["UNI", "WUMPUSCENTRAL"]
    ERROR_LABELS = ["UNI"]
    PING_ROLES = {
        "WUMPUSCENTRAL": "1106559083391238276",
    }
    SEND_DELAY_SECONDS = 2
    MAX_WEBHOOK_ATTEMPTS = 3
    BUCKET_ACTIONS = [
        ("added", "ADDED"),
        ("updated", "UPDATED"),
        ("removed", "REMOVED"),
    ]
    SOURCE_CREATORS = {
        BLOG_SOURCE: blog_embeds.create_blog_embed,
        **{source: zendesk_embeds.create_zendesk_embed for source in ZENDESK_SOURCES},
    }
    EMBED_COLOR_FAIL = 0xED4245

    def send(self, diff, commit_url=None, line_stats=None):
        if self._is_empty(diff):
            logger.info("Diff is empty — nothing to notify.")
            return

        logger.info(f"Dispatching changes to {len(self.WEBHOOK_LABELS)} webhook target(s)...")

        sent = 0
        pending_pings = set(self.PING_ROLES.keys())

        for source, buckets in diff.items():
            creator = self.SOURCE_CREATORS.get(source)
            if creator is None:
                logger.warning(f"No embed handler for source '{source}' — skipping.")
                continue

            for bucket, action in self.BUCKET_ACTIONS:
                entries = buckets.get(bucket, {})
                for entry_key, entry in entries.items():
                    message = creator(action, entry, commit_url, source, line_stats)
                    if message is None:
                        continue
                    self._dispatch(message, source, action, entry_key, pending_pings=pending_pings)
                    sent += 1
                    time.sleep(self.SEND_DELAY_SECONDS)

        logger.success(f"Notify complete: dispatched {sent} embed(s).")

    def send_error(self, monitor, run_url=None):
        status = monitor.to_dict() if hasattr(monitor, "to_dict") else monitor
        failed = [
            name for name, s in status.items() if s.get("status") not in ("ok", "skipped")
        ]
        total = len(status)
        embed = {
            "title": "Scrape aborted — source health failure",
            "color": self.EMBED_COLOR_FAIL,
            "description": (
                f"{len(failed)}/{total} source(s) failed. "
                f"Run aborted to protect data integrity."
            ),
            "fields": [],
        }
        for name, info in status.items():
            state = info.get("status")
            if state == "ok":
                marker = "OK"
            elif state == "skipped":
                marker = "SKIP"
            else:
                marker = "FAIL"
            value = (
                f"**{marker}**  `{info.get('status', '?')}`\n"
                f"articles: `{info.get('articles', 0)}`  attempts: `{info.get('attempts', 0)}`"
            )
            if info.get("error"):
                err = info["error"]
                if len(err) > 200:
                    err = err[:197] + "..."
                value += f"\nerror: `{err}`"
            embed["fields"].append({
                "name": name,
                "value": truncate(value, MAX_FIELD_VALUE_LEN),
                "inline": True,
            })
        if run_url:
            embed["fields"].append({
                "name": "Actions Run",
                "value": f"[View run logs]({run_url})",
                "inline": False,
            })
        message = {"embeds": [embed]}
        for label in self.ERROR_LABELS:
            webhook_url = os.environ.get(f"DISCORD_WEBHOOK_{label}")
            if not webhook_url:
                logger.warning(f"DISCORD_WEBHOOK_{label} not set — skipping error embed.")
                continue
            self._post_webhook(webhook_url, message, label, "health-failure error embed")

    def _dispatch(self, message, source, action, entry_key, pending_pings=None):
        if pending_pings is None:
            pending_pings = set()

        for label in self.WEBHOOK_LABELS:
            webhook_url = os.environ.get(f"DISCORD_WEBHOOK_{label}")
            if not webhook_url:
                logger.warning(f"DISCORD_WEBHOOK_{label} not set — skipping.")
                continue

            payload = message
            role_id = self.PING_ROLES.get(label)
            should_ping = label in pending_pings and role_id
            if should_ping:
                payload = {"content": f"<@&{role_id}>", **message}

            ok = self._post_webhook(
                webhook_url,
                payload,
                label,
                f"{action} embed for {source}/{entry_key}",
            )
            if ok and should_ping:
                pending_pings.discard(label)

    def _post_webhook(self, webhook_url, payload, label, context):
        for attempt in range(1, self.MAX_WEBHOOK_ATTEMPTS + 1):
            try:
                response = requests.post(
                    webhook_url,
                    json=payload,
                    timeout=10,
                )
            except Exception as e:
                if attempt < self.MAX_WEBHOOK_ATTEMPTS:
                    delay = 2 ** (attempt - 1)
                    logger.warning(
                        f"Failed to dispatch {context} to Discord ({label}) "
                        f"(attempt {attempt}/{self.MAX_WEBHOOK_ATTEMPTS}): {e} — retrying in {delay}s"
                    )
                    time.sleep(delay)
                    continue
                logger.error(f"Failed to dispatch {context} to Discord ({label}): {e}")
                return False

            if response.status_code in (200, 204):
                logger.success(f"Dispatched {context} to Discord ({label}).")
                return True

            if response.status_code == 429:
                retry_after = self._extract_discord_retry_after(response)
                delay = retry_after if retry_after is not None else 2 ** (attempt - 1)
                if attempt < self.MAX_WEBHOOK_ATTEMPTS:
                    logger.warning(
                        f"Discord ({label}) rate limited (429) for {context} "
                        f"(attempt {attempt}/{self.MAX_WEBHOOK_ATTEMPTS}) — retrying in {delay:.2f}s"
                    )
                    time.sleep(delay)
                    continue
                logger.error(
                    f"Discord ({label}) returned 429 for {context} after "
                    f"{self.MAX_WEBHOOK_ATTEMPTS} attempts: {response.text}"
                )
                return False

            if 500 <= response.status_code < 600 and attempt < self.MAX_WEBHOOK_ATTEMPTS:
                delay = 2 ** (attempt - 1)
                logger.warning(
                    f"Discord ({label}) returned {response.status_code} for {context} "
                    f"(attempt {attempt}/{self.MAX_WEBHOOK_ATTEMPTS}) — retrying in {delay}s"
                )
                time.sleep(delay)
                continue

            logger.error(
                f"Discord ({label}) returned {response.status_code} for "
                f"{context}: {response.text}"
            )
            return False

        return False

    @staticmethod
    def _extract_discord_retry_after(response):
        try:
            body = response.json()
            if isinstance(body, dict) and body.get("retry_after") is not None:
                return parse_retry_after(body["retry_after"])
        except Exception:
            pass
        return parse_retry_after(response.headers.get("Retry-After"))

    @staticmethod
    def _is_empty(diff):
        for source, buckets in diff.items():
            for bucket in buckets.values():
                if bucket:
                    return False
        return True
