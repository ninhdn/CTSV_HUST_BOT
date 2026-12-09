"""Main orchestrator and CLI for the CTSV HUST Discord notification bot."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import time
from typing import Any

from ctsv_client import (
    CTSVAPIError,
    CTSVClient,
    RESP_CODE_AUTH_EXPIRED,
    RESP_CODE_BKNEXUS_UNAUTHORIZED,
)
from discord_notifier import (
    DiscordNotifier,
    build_activity_embed,
    build_auth_expired_embed,
    build_bknexus_auth_expired_embed,
    build_recruitment_embed,
    build_scholarship_embed,
    build_test_embed,
    build_ticket_event_embed,
)
from parsers import (
    activity_fingerprint,
    diff_activity,
    diff_ticket_event,
    format_criteria_list,
    format_datetime_vi,
    recruitment_fingerprint,
    sanitize_ticket_event,
    scholarship_fingerprint,
    ticket_event_fingerprint,
)
from storage import StateStore

logger = logging.getLogger("ctsv_bot")

BOT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BOT_DIR / "config.json"


def _configure_console_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _setup_logging(log_file_path: Path | None) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)

    if log_file_path:
        log_file_path.parent.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(
            str(log_file_path),
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)


def _set_windows_prevent_sleep(enabled: bool) -> None:
    if sys.platform != "win32":
        return
    try:
        es_continuous = 0x80000000
        es_system_required = 0x00000001
        flags = (es_continuous | es_system_required) if enabled else es_continuous
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def apply_env_overrides(config: dict[str, Any]) -> dict[str, Any]:
    """Overlay environment variables onto config for secure CI/cloud execution."""
    cfg = dict(config)
    discord = dict(cfg.get("discord") or {})
    auth = dict(cfg.get("ctsv_auth") or {})

    discord_env_map = {
        "DISCORD_WEBHOOK_URL": "webhook_url",
        "DISCORD_ACTIVITY_WEBHOOK_URL": "activity_webhook_url",
        "DISCORD_SCHOLARSHIP_WEBHOOK_URL": "scholarship_webhook_url",
        "DISCORD_RECRUITMENT_WEBHOOK_URL": "recruitment_webhook_url",
        "DISCORD_TICKET_EVENT_WEBHOOK_URL": "ticket_event_webhook_url",
        "DISCORD_MENTION": "mention",
    }
    for env_key, cfg_key in discord_env_map.items():
        val = os.environ.get(env_key)
        if val is not None and val.strip():
            discord[cfg_key] = val.strip()

    auth_enabled_raw = os.environ.get("CTSV_AUTH_ENABLED")
    if auth_enabled_raw is not None and auth_enabled_raw.strip():
        lower = auth_enabled_raw.strip().lower()
        if lower in ("1", "true", "yes"):
            auth["enabled"] = True
        elif lower in ("0", "false", "no"):
            auth["enabled"] = False

    auth_env_map = {
        "CTSV_USER_NAME": "user_name",
        "CTSV_TOKEN_CODE": "token_code",
        "CTSV_SSO_BEARER_TOKEN": "sso_bearer_token",
        "CTSV_BKNEXUS_TOKEN": "token_bknexus",
        "CTSV_SEMESTER": "semester",
    }
    for env_key, cfg_key in auth_env_map.items():
        val = os.environ.get(env_key)
        if val is not None and val.strip():
            auth[cfg_key] = val.strip()

    db_env = os.environ.get("CTSV_STATE_DB_PATH")
    if db_env is not None and db_env.strip():
        cfg["state_db_path"] = db_env.strip()

    cfg["discord"] = discord
    cfg["ctsv_auth"] = auth
    return cfg


def load_config(config_path: Path) -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("config.json phải là một JSON object.")
    return apply_env_overrides(data)


def _resolve_path(base_dir: Path, raw_path: str) -> Path:
    if raw_path == ":memory:":
        return Path(":memory:")
    p = Path(raw_path)
    return p if p.is_absolute() else (base_dir / p)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


class CTSVBot:
    """Zero-miss CTSV HUST monitor for Activities, Scholarships, and Recruitments."""

    def __init__(
        self,
        config: dict[str, Any],
        config_path: Path | None = None,
        client: CTSVClient | None = None,
        notifier: DiscordNotifier | None = None,
        store: StateStore | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self._config_mtime = (
            config_path.stat().st_mtime if config_path and config_path.exists() else 0.0
        )

        base_dir = config_path.parent if config_path else BOT_DIR
        polling = config.get("polling") or {}
        auth = config.get("ctsv_auth") or {}
        discord_cfg = config.get("discord") or {}

        self.client = client or CTSVClient(
            timeout=int(polling.get("http_timeout_seconds", 25)),
            max_retries=int(polling.get("max_retries", 3)),
            user_name=str(auth.get("user_name") or ""),
            token_code=str(auth.get("token_code") or ""),
            sso_bearer_token=str(auth.get("sso_bearer_token") or ""),
            token_bknexus=str(auth.get("token_bknexus") or ""),
        )
        self.notifier = notifier or DiscordNotifier(
            discord_cfg,
            timeout=int(polling.get("http_timeout_seconds", 25)),
        )
        db_path = _resolve_path(base_dir, str(config.get("state_db_path") or "state.db"))
        self.store = store or StateStore(db_path)

    def maybe_reload_config(self) -> None:
        """Hot-reload config.json if modified on disk (e.g. after refreshing TokenCode)."""
        if not self.config_path or not self.config_path.exists():
            return
        try:
            mtime = self.config_path.stat().st_mtime
            if mtime <= self._config_mtime:
                return
            new_cfg = load_config(self.config_path)
            self.config = new_cfg
            self._config_mtime = mtime
            auth = new_cfg.get("ctsv_auth") or {}
            self.client.update_auth(
                user_name=str(auth.get("user_name") or ""),
                token_code=str(auth.get("token_code") or ""),
                sso_bearer_token=str(auth.get("sso_bearer_token") or ""),
                token_bknexus=str(auth.get("token_bknexus") or ""),
            )
            self.notifier.update_config(new_cfg.get("discord") or {})
            logger.info("Đã tự động nạp lại cấu hình mới từ %s.", self.config_path.name)
        except Exception as exc:
            logger.warning("Không thể nạp lại config.json (giữ cấu hình cũ): %s", exc)

    def _scan_aid_range(
        self,
        already_discovered: dict[int, dict[str, Any]],
        auth_cfg: dict[str, Any],
    ) -> dict[int, dict[str, Any]]:
        """Probe sequential AIds beyond max_seen_aid and retry recent missing AIds."""
        found: dict[int, dict[str, Any]] = {}
        max_seen = self.store.get_max_seen_aid()
        if already_discovered:
            max_seen = max(max_seen, max(already_discovered.keys()))
        if max_seen <= 0:
            return found

        lookahead_gap = max(1, int(auth_cfg.get("aid_lookahead_gap", 15)))
        retry_window = max(0, int(auth_cfg.get("aid_retry_window", 30)))
        delay_sec = max(0.0, float(auth_cfg.get("aid_request_delay_seconds", 0.25)))

        existing_ids = self.store.get_all_ids("activity") | set(already_discovered.keys())
        missing_set = {
            aid
            for aid in self.store.get_missing_aids()
            if aid >= max_seen - retry_window and aid not in existing_ids
        }

        # 1. Retry previously missing AIds inside the sliding window
        still_missing: set[int] = set()
        for aid in sorted(missing_set):
            if delay_sec > 0:
                time.sleep(delay_sec)
            try:
                code, _, act = self.client.fetch_activity_detail(aid, use_auth=True)
            except CTSVAPIError as exc:
                logger.warning("Lỗi khi dò lại AId=%d: %s", aid, exc)
                still_missing.add(aid)
                continue
            if code == 0 and act is not None:
                found[aid] = act
                logger.info("Dò lại phát hiện hoạt động AId=%d: %s", aid, act.get("AName"))
            else:
                still_missing.add(aid)

        # 2. Probe forward sequentially from max_seen + 1 until lookahead_gap consecutive misses
        consecutive_misses = 0
        probe_aid = max_seen + 1
        probed_misses: list[int] = []
        highest_found = max_seen

        while consecutive_misses < lookahead_gap:
            if probe_aid in existing_ids:
                probe_aid += 1
                continue
            if delay_sec > 0:
                time.sleep(delay_sec)
            try:
                code, _, act = self.client.fetch_activity_detail(probe_aid, use_auth=True)
            except CTSVAPIError as exc:
                logger.warning("Lỗi khi dò tiến AId=%d: %s", probe_aid, exc)
                break

            if code == 0 and act is not None:
                found[probe_aid] = act
                highest_found = max(highest_found, probe_aid)
                # Any gaps before this found ID are real gaps worth retrying later
                still_missing.update(probed_misses)
                probed_misses.clear()
                consecutive_misses = 0
                logger.info("Dò tiến phát hiện hoạt động mới AId=%d: %s", probe_aid, act.get("AName"))
            else:
                probed_misses.append(probe_aid)
                consecutive_misses += 1

            probe_aid += 1

        # Trim missing_aids to the sliding window relative to highest_found
        pruned_missing = [
            aid
            for aid in still_missing
            if aid >= highest_found - retry_window and aid not in found and aid not in existing_ids
        ]
        self.store.set_missing_aids(pruned_missing)
        return found

    def _collect_activities(
        self,
        dry_run: bool,
    ) -> tuple[dict[int, dict[str, Any]], set[int], bool]:
        """Collect activities from public and (optionally) authenticated CTSV endpoints.

        Returns:
            (merged_by_aid, public_aids, auth_ok)
        """
        polling = self.config.get("polling") or {}
        auth_cfg = self.config.get("ctsv_auth") or {}
        page_size = int(polling.get("page_size", 1000))

        merged: dict[int, dict[str, Any]] = {}
        public_aids: set[int] = set()

        public_list = self.client.fetch_all_publish_activities(page_size=page_size)
        for act in public_list:
            aid = int(act["AId"])
            merged[aid] = act
            public_aids.add(aid)

        auth_ok = False
        if auth_cfg.get("enabled") and self.client.has_auth:
            is_valid, resp_code, resp_text = self.client.check_auth_valid()
            if not is_valid:
                logger.warning(
                    "Phiên đăng nhập CTSV không hợp lệ (RespCode=%d: %s). "
                    "Tiếp tục chạy chế độ công khai.",
                    resp_code,
                    resp_text,
                )
                if resp_code == RESP_CODE_AUTH_EXPIRED and not dry_run:
                    t_hash = _token_hash(self.client.token_code)
                    notified = self.store.get_meta("auth_expired_notified_token")
                    if notified != t_hash:
                        warn_embed = build_auth_expired_embed(self.client.user_name, resp_text)
                        if self.notifier.send_embed(
                            warn_embed,
                            category="activity",
                            include_mention=False,
                        ):
                            self.store.set_meta("auth_expired_notified_token", t_hash)
            else:
                auth_ok = True
                max_pages = int(auth_cfg.get("user_activity_max_pages", 5))
                code_u, user_acts = self.client.fetch_user_activities(max_pages=max_pages)
                if code_u == 0:
                    for act in user_acts:
                        aid = int(act["AId"])
                        merged.setdefault(aid, act)

                semester = str(auth_cfg.get("semester") or "").strip()
                if semester:
                    code_s, sem_acts = self.client.fetch_semester_activities(semester)
                    if code_s == 0:
                        for act in sem_acts:
                            aid = int(act["AId"])
                            merged.setdefault(aid, act)

                if auth_cfg.get("enable_aid_scanner", True):
                    scanned = self._scan_aid_range(merged, auth_cfg)
                    for aid, act in scanned.items():
                        # Prefer detail object from GetActivityById (has CriteriaLst!)
                        merged[aid] = act

        return merged, public_aids, auth_ok

    def _enrich_activity(self, act: dict[str, Any], auth_ok: bool) -> dict[str, Any]:
        """Fetch GetActivityById to populate CriteriaLst and CreateUser if missing."""
        if "CriteriaLst" in act and act.get("CreateUser"):
            return act
        aid = int(act["AId"])
        try:
            code, _, detail = self.client.fetch_activity_detail(aid, use_auth=auth_ok)
            if code == 0 and detail:
                # Preserve Publish flag from list if detail resets it to 0
                if act.get("Publish") == 1 and not detail.get("Publish"):
                    detail = dict(detail)
                    detail["Publish"] = 1
                return detail
        except CTSVAPIError as exc:
            logger.warning("Không thể lấy chi tiết AId=%d (dùng dữ liệu danh sách): %s", aid, exc)
        return act

    def run_cycle(self, dry_run: bool = False, seed_only: bool = False) -> dict[str, int]:
        """Execute one full poll cycle across enabled feeds."""
        self.maybe_reload_config()
        feeds = self.config.get("feeds") or {}
        polling = self.config.get("polling") or {}
        page_size = int(polling.get("page_size", 1000))

        is_initial_seed = seed_only or (not self.store.is_initialized())
        if is_initial_seed and not seed_only:
            logger.info(
                "Lần chạy đầu tiên: đang khởi tạo cơ sở dữ liệu ban đầu (không spam thông báo cũ)..."
            )

        summary = {
            "new_activities": 0,
            "updated_activities": 0,
            "new_scholarships": 0,
            "new_recruitments": 0,
            "new_ticket_events": 0,
            "updated_ticket_events": 0,
            "errors": 0,
        }

        # 1. Activities
        if feeds.get("activities", True):
            try:
                merged, public_aids, auth_ok = self._collect_activities(dry_run=dry_run)
                notify_updates = bool(feeds.get("notify_activity_updates", True))

                for aid in sorted(merged.keys()):
                    act = merged[aid]
                    is_internal = aid not in public_aids
                    fp = activity_fingerprint(act)
                    existing = self.store.get_item("activity", aid)

                    if is_initial_seed:
                        if not dry_run:
                            self.store.upsert_item("activity", aid, str(act.get("AName") or ""), fp, act)
                            self.store.update_max_seen_aid(aid)
                        continue

                    if existing is None:
                        enriched = self._enrich_activity(act, auth_ok=auth_ok)
                        embed = build_activity_embed(
                            enriched,
                            is_update=False,
                            is_internal=is_internal,
                            send_thumbnail=self.notifier.send_thumbnail,
                        )
                        if dry_run:
                            logger.info(
                                "[DRY-RUN] Sẽ ping HOẠT ĐỘNG MỚI #%d (%s): %s",
                                aid,
                                "Nội bộ" if is_internal else "Công khai",
                                enriched.get("AName"),
                            )
                            summary["new_activities"] += 1
                        else:
                            if self.notifier.send_embed(embed, category="activity"):
                                self.store.upsert_item(
                                    "activity",
                                    aid,
                                    str(enriched.get("AName") or ""),
                                    activity_fingerprint(enriched),
                                    enriched,
                                )
                                self.store.update_max_seen_aid(aid)
                                summary["new_activities"] += 1
                                logger.info("Đã ping hoạt động mới #%d: %s", aid, enriched.get("AName"))
                            else:
                                summary["errors"] += 1
                    elif notify_updates and existing["fingerprint"] != fp:
                        enriched = self._enrich_activity(act, auth_ok=auth_ok)
                        diffs = diff_activity(existing["data"], enriched)
                        if diffs:
                            embed = build_activity_embed(
                                enriched,
                                is_update=True,
                                diffs=diffs,
                                is_internal=is_internal,
                                send_thumbnail=self.notifier.send_thumbnail,
                            )
                            if dry_run:
                                logger.info(
                                    "[DRY-RUN] Sẽ ping CẬP NHẬT hoạt động #%d (%d thay đổi): %s",
                                    aid,
                                    len(diffs),
                                    enriched.get("AName"),
                                )
                                summary["updated_activities"] += 1
                            else:
                                if self.notifier.send_embed(embed, category="activity"):
                                    self.store.upsert_item(
                                        "activity",
                                        aid,
                                        str(enriched.get("AName") or ""),
                                        activity_fingerprint(enriched),
                                        enriched,
                                    )
                                    summary["updated_activities"] += 1
                                    logger.info("Đã ping cập nhật hoạt động #%d.", aid)
                                else:
                                    summary["errors"] += 1
                        elif not dry_run:
                            self.store.upsert_item(
                                "activity",
                                aid,
                                str(enriched.get("AName") or ""),
                                activity_fingerprint(enriched),
                                enriched,
                            )
            except Exception as exc:
                summary["errors"] += 1
                logger.exception("Lỗi khi quét Hoạt động: %s", exc)

        # 2. Scholarships
        if feeds.get("scholarships", True):
            try:
                scholarships = self.client.fetch_all_scholarships(page_size=page_size)
                for sch in sorted(scholarships, key=lambda x: int(x["DocumentId"])):
                    doc_id = int(sch["DocumentId"])
                    fp = scholarship_fingerprint(sch)
                    existing = self.store.get_item("scholarship", doc_id)

                    if is_initial_seed:
                        if not dry_run:
                            self.store.upsert_item("scholarship", doc_id, str(sch.get("Title") or ""), fp, sch)
                        continue

                    if existing is None:
                        detail = self.client.fetch_scholarship_detail(doc_id) or sch
                        embed = build_scholarship_embed(detail)
                        if dry_run:
                            logger.info("[DRY-RUN] Sẽ ping HỌC BỔNG MỚI #%d: %s", doc_id, detail.get("Title"))
                            summary["new_scholarships"] += 1
                        else:
                            if self.notifier.send_embed(embed, category="scholarship"):
                                self.store.upsert_item(
                                    "scholarship",
                                    doc_id,
                                    str(detail.get("Title") or ""),
                                    scholarship_fingerprint(detail),
                                    detail,
                                )
                                summary["new_scholarships"] += 1
                                logger.info("Đã ping học bổng mới #%d: %s", doc_id, detail.get("Title"))
                            else:
                                summary["errors"] += 1
            except Exception as exc:
                summary["errors"] += 1
                logger.exception("Lỗi khi quét Học bổng: %s", exc)

        # 3. Recruitments
        if feeds.get("recruitments", True):
            try:
                recruitments = self.client.fetch_all_recruitments(page_size=page_size)
                for rec in sorted(recruitments, key=lambda x: int(x["DocumentId"])):
                    doc_id = int(rec["DocumentId"])
                    fp = recruitment_fingerprint(rec)
                    existing = self.store.get_item("recruitment", doc_id)

                    if is_initial_seed:
                        if not dry_run:
                            self.store.upsert_item("recruitment", doc_id, str(rec.get("Title") or ""), fp, rec)
                        continue

                    if existing is None:
                        detail = self.client.fetch_recruitment_detail(doc_id) or rec
                        embed = build_recruitment_embed(detail)
                        if dry_run:
                            logger.info("[DRY-RUN] Sẽ ping TUYỂN DỤNG MỚI #%d: %s", doc_id, detail.get("Title"))
                            summary["new_recruitments"] += 1
                        else:
                            if self.notifier.send_embed(embed, category="recruitment"):
                                self.store.upsert_item(
                                    "recruitment",
                                    doc_id,
                                    str(detail.get("Title") or ""),
                                    recruitment_fingerprint(detail),
                                    detail,
                                )
                                summary["new_recruitments"] += 1
                                logger.info("Đã ping tuyển dụng mới #%d: %s", doc_id, detail.get("Title"))
                            else:
                                summary["errors"] += 1
            except Exception as exc:
                summary["errors"] += 1
                logger.exception("Lỗi khi quét Tuyển dụng: %s", exc)

        # 4. Ticket Events (/dat-ve via bknexus/Event/GetEvents)
        if feeds.get("ticket_events", True):
            if not self.client.has_bknexus_auth:
                logger.debug(
                    "Bỏ qua /dat-ve (chưa cấu hình token_bknexus + user_name hoặc sso_bearer_token)."
                )
            else:
                try:
                    code, resp_text, ticket_events = self.client.fetch_ticket_events()
                    if code == RESP_CODE_BKNEXUS_UNAUTHORIZED:
                        logger.warning(
                            "Phiên đăng nhập /dat-ve không hợp lệ (RespCode=%d: %s).",
                            code,
                            resp_text,
                        )
                        if not dry_run:
                            t_hash = _token_hash(
                                f"{self.client.token_bknexus}:{self.client.sso_bearer_token}"
                            )
                            notified = self.store.get_meta("bknexus_auth_expired_notified_token")
                            if notified != t_hash:
                                warn_embed = build_bknexus_auth_expired_embed(
                                    self.client.user_name,
                                    resp_text,
                                )
                                if self.notifier.send_embed(
                                    warn_embed,
                                    category="ticket_event",
                                    include_mention=False,
                                ):
                                    self.store.set_meta("bknexus_auth_expired_notified_token", t_hash)
                    elif code != 0:
                        summary["errors"] += 1
                        logger.warning("Lỗi API /dat-ve: RespCode=%d (%s)", code, resp_text)
                    else:
                        ticket_seed = (
                            is_initial_seed
                            or self.store.get_meta("ticket_events_initialized") != "1"
                        )
                        notify_ticket_updates = bool(feeds.get("notify_ticket_event_updates", True))
                        valid_events = [ev for ev in ticket_events if ev.get("Id") is not None]
                        for ev in sorted(valid_events, key=lambda x: int(x["Id"])):
                            eid = int(ev["Id"])
                            fp = ticket_event_fingerprint(ev)
                            existing = self.store.get_item("ticket_event", eid)

                            safe_ev = sanitize_ticket_event(ev)

                            if ticket_seed:
                                if not dry_run:
                                    self.store.upsert_item(
                                        "ticket_event",
                                        eid,
                                        str(safe_ev.get("Title") or ""),
                                        fp,
                                        safe_ev,
                                    )
                                continue

                            if existing is None:
                                embed = build_ticket_event_embed(safe_ev, is_update=False)
                                if dry_run:
                                    logger.info(
                                        "[DRY-RUN] Sẽ ping SỰ KIỆN ĐẶT VÉ MỚI #%d: %s",
                                        eid,
                                        safe_ev.get("Title"),
                                    )
                                    summary["new_ticket_events"] += 1
                                else:
                                    if self.notifier.send_embed(embed, category="ticket_event"):
                                        self.store.upsert_item(
                                            "ticket_event",
                                            eid,
                                            str(safe_ev.get("Title") or ""),
                                            fp,
                                            safe_ev,
                                        )
                                        summary["new_ticket_events"] += 1
                                        logger.info(
                                            "Đã ping sự kiện đặt vé mới #%d: %s",
                                            eid,
                                            safe_ev.get("Title"),
                                        )
                                    else:
                                        summary["errors"] += 1
                            elif notify_ticket_updates and existing["fingerprint"] != fp:
                                diffs = diff_ticket_event(existing["data"], safe_ev)
                                if diffs:
                                    embed = build_ticket_event_embed(safe_ev, is_update=True, diffs=diffs)
                                    if dry_run:
                                        logger.info(
                                            "[DRY-RUN] Sẽ ping CẬP NHẬT SỰ KIỆN ĐẶT VÉ #%d (%d thay đổi): %s",
                                            eid,
                                            len(diffs),
                                            safe_ev.get("Title"),
                                        )
                                        summary["updated_ticket_events"] += 1
                                    else:
                                        if self.notifier.send_embed(embed, category="ticket_event"):
                                            self.store.upsert_item(
                                                "ticket_event",
                                                eid,
                                                str(safe_ev.get("Title") or ""),
                                                fp,
                                                safe_ev,
                                            )
                                            summary["updated_ticket_events"] += 1
                                            logger.info("Đã ping cập nhật sự kiện đặt vé #%d.", eid)
                                        else:
                                            summary["errors"] += 1
                                elif not dry_run:
                                    self.store.upsert_item(
                                        "ticket_event",
                                        eid,
                                        str(safe_ev.get("Title") or ""),
                                        fp,
                                        safe_ev,
                                    )

                        if ticket_seed and not dry_run:
                            self.store.set_meta("ticket_events_initialized", "1")
                            logger.info(
                                "Khởi tạo mốc /dat-ve: đã lưu %d sự kiện đặt vé hiện có.",
                                len(valid_events),
                            )
                except Exception as exc:
                    summary["errors"] += 1
                    logger.exception("Lỗi khi quét sự kiện đặt vé (/dat-ve): %s", exc)

        if is_initial_seed and not dry_run and summary["errors"] == 0:
            self.store.mark_initialized()
            st = self.store.stats()
            logger.info(
                "Khởi tạo xong! Đã lưu %d hoạt động (max AId=%d), %d học bổng, %d tuyển dụng, %d sự kiện đặt vé.",
                st["activities"],
                st["max_seen_aid"],
                st["scholarships"],
                st["recruitments"],
                st["ticket_events"],
            )

        return summary

    def send_latest_preview(self, count: int = 1) -> int:
        """Send the N newest real items from enabled feeds to Discord to preview formatting."""
        feeds = self.config.get("feeds") or {}
        polling = self.config.get("polling") or {}
        page_size = int(polling.get("page_size", 1000))
        sent = 0

        if feeds.get("activities", True):
            acts = self.client.fetch_all_publish_activities(page_size=page_size)
            latest_acts = sorted(acts, key=lambda x: int(x.get("AId") or 0), reverse=True)[:count]
            for act in latest_acts:
                enriched = self._enrich_activity(act, auth_ok=False)
                embed = build_activity_embed(
                    enriched,
                    send_thumbnail=self.notifier.send_thumbnail,
                )
                if self.notifier.send_embed(embed, category="activity", include_mention=False):
                    sent += 1

        if feeds.get("scholarships", True):
            schs = self.client.fetch_all_scholarships(page_size=page_size)
            latest_schs = sorted(schs, key=lambda x: int(x.get("DocumentId") or 0), reverse=True)[:count]
            for sch in latest_schs:
                detail = self.client.fetch_scholarship_detail(int(sch["DocumentId"])) or sch
                if self.notifier.send_embed(
                    build_scholarship_embed(detail),
                    category="scholarship",
                    include_mention=False,
                ):
                    sent += 1

        if feeds.get("recruitments", True):
            recs = self.client.fetch_all_recruitments(page_size=page_size)
            latest_recs = sorted(recs, key=lambda x: int(x.get("DocumentId") or 0), reverse=True)[:count]
            for rec in latest_recs:
                detail = self.client.fetch_recruitment_detail(int(rec["DocumentId"])) or rec
                if self.notifier.send_embed(
                    build_recruitment_embed(detail),
                    category="recruitment",
                    include_mention=False,
                ):
                    sent += 1

        if feeds.get("ticket_events", True) and self.client.has_bknexus_auth:
            code, _, events = self.client.fetch_ticket_events()
            if code == 0:
                latest_ev = sorted(
                    [ev for ev in events if ev.get("Id") is not None],
                    key=lambda x: int(x["Id"]),
                    reverse=True,
                )[:count]
                for ev in latest_ev:
                    if self.notifier.send_embed(
                        build_ticket_event_embed(ev),
                        category="ticket_event",
                        include_mention=False,
                    ):
                        sent += 1

        return sent

    def run_check(self) -> int:
        """Read-only diagnostic check against live CTSV API and local DB."""
        polling = self.config.get("polling") or {}
        auth_cfg = self.config.get("ctsv_auth") or {}
        page_size = int(polling.get("page_size", 1000))

        print("=== KIỂM TRA KẾT NỐI CTSV HUST ===")
        acts = self.client.fetch_all_publish_activities(page_size=page_size)
        max_act = max(acts, key=lambda x: int(x.get("AId") or 0)) if acts else None
        print(f"- Hoạt động công khai (GetPublishActivity): {len(acts)} mục")
        if max_act:
            aid = int(max_act["AId"])
            code, _, detail = self.client.fetch_activity_detail(aid, use_auth=False)
            crit = format_criteria_list((detail or {}).get("CriteriaLst"))
            print(
                f"  Mới nhất: AId=#{aid} | {max_act.get('AName')} "
                f"| Hạn: {format_datetime_vi(max_act.get('Deadline')) or 'N/A'} "
                f"| GetActivityById={code} ({len(crit)} tiêu chí ĐRL)"
            )

        schs = self.client.fetch_all_scholarships(page_size=page_size)
        max_sch = max(schs, key=lambda x: int(x.get("DocumentId") or 0)) if schs else None
        print(f"- Học bổng (GetApprovedScholarship): {len(schs)} mục")
        if max_sch:
            print(f"  Mới nhất: #{max_sch['DocumentId']} | {max_sch.get('Title')}")

        recs = self.client.fetch_all_recruitments(page_size=page_size)
        max_rec = max(recs, key=lambda x: int(x.get("DocumentId") or 0)) if recs else None
        print(f"- Tuyển dụng (GetPublishRecruitment): {len(recs)} mục")
        if max_rec:
            print(f"  Mới nhất: #{max_rec['DocumentId']} | {max_rec.get('Title')} ({max_rec.get('CompanyName')})")

        if auth_cfg.get("enabled"):
            ok, code, text = self.client.check_auth_valid()
            status = "HỢP LỆ" if ok else f"KHÔNG HỢP LỆ (RespCode={code}: {text})"
            print(f"- Chế độ đăng nhập nội bộ (ctsv_auth): {status}")
        else:
            print("- Chế độ đăng nhập nội bộ (ctsv_auth): Đang tắt (chỉ quét Công khai)")

        if self.client.has_bknexus_auth:
            code_ev, text_ev, evs = self.client.fetch_ticket_events()
            if code_ev == 0:
                print(f"- Sự kiện đặt vé (/dat-ve): {len(evs)} mục (đăng nhập HỢP LỆ)")
                if evs:
                    newest = max(evs, key=lambda x: int(x.get("Id") or 0))
                    print(
                        f"  Mới nhất: #{newest.get('Id')} | {newest.get('Title')} "
                        f"| Trạng thái: {newest.get('StateText') or newest.get('State')}"
                    )
            else:
                print(f"- Sự kiện đặt vé (/dat-ve): LỖI đăng nhập (RespCode={code_ev}: {text_ev})")
        else:
            print(
                "- Sự kiện đặt vé (/dat-ve): Chưa cấu hình token_bknexus + user_name "
                "(hoặc sso_bearer_token) — trang /dat-ve bắt buộc đăng nhập Office 365"
            )

        st = self.store.stats()
        print(
            f"- Cơ sở dữ liệu ({self.store.db_path}): initialized={st['initialized']}, "
            f"activities={st['activities']}, scholarships={st['scholarships']}, "
            f"recruitments={st['recruitments']}, ticket_events={st['ticket_events']}, "
            f"max_seen_aid={st['max_seen_aid']}"
        )
        return 0

    def close(self) -> None:
        self.store.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bot theo dõi & ping mọi hoạt động mới trên ctsv.hust.edu.vn qua Discord Webhook."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Đường dẫn file config.json (mặc định: ctsv_bot/config.json)",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="Lưu toàn bộ dữ liệu hiện tại vào state.db mà không gửi thông báo Discord.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Quét đúng 1 vòng rồi thoát (phù hợp với Windows Task Scheduler / cron).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chạy thử 1 vòng, in ra những gì sẽ gửi nhưng không gửi Discord và không ghi state.db.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Kiểm tra kết nối API CTSV HUST, trạng thái token và thống kê state.db.",
    )
    parser.add_argument(
        "--test-webhook",
        action="store_true",
        help="Gửi 1 tin nhắn kiểm tra tới Discord Webhook.",
    )
    parser.add_argument(
        "--send-latest",
        type=int,
        default=0,
        metavar="N",
        help="Gửi N mục mới nhất của từng loại lên Discord để xem trước định dạng.",
    )
    parser.add_argument(
        "--run-minutes",
        type=float,
        default=0.0,
        metavar="M",
        help="Quét liên tục trong M phút rồi thoát gọn (dùng cho GitHub Actions 14 phút/lượt).",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=0,
        metavar="S",
        help="Ghi đè chu kỳ quét giữa các vòng (giây), tối thiểu 10 giây.",
    )
    return parser.parse_args(argv)


def run_polling_loop(
    bot: CTSVBot,
    interval_seconds: int,
    max_duration_seconds: float | None = None,
    sleep_fn=time.sleep,
    clock_fn=time.monotonic,
) -> dict[str, int]:
    """Run polling cycles continuously or for a fixed time window."""
    interval = max(10, int(interval_seconds))
    deadline = (
        clock_fn() + max_duration_seconds
        if max_duration_seconds is not None and max_duration_seconds > 0
        else None
    )
    totals: dict[str, int] = {
        "cycles": 0,
        "successful_cycles": 0,
        "errors": 0,
        "new_activities": 0,
        "updated_activities": 0,
        "new_scholarships": 0,
        "new_recruitments": 0,
        "new_ticket_events": 0,
        "updated_ticket_events": 0,
    }

    while True:
        totals["cycles"] += 1
        summary = bot.run_cycle(dry_run=False, seed_only=False)
        for key in (
            "errors",
            "new_activities",
            "updated_activities",
            "new_scholarships",
            "new_recruitments",
            "new_ticket_events",
            "updated_ticket_events",
        ):
            totals[key] += int(summary.get(key, 0))

        if int(summary.get("errors", 0)) == 0:
            totals["successful_cycles"] += 1

        if any(summary.values()):
            logger.info("Kết quả vòng quét #%d: %s", totals["cycles"], summary)
        else:
            logger.info("Vòng #%d: không có hoạt động mới.", totals["cycles"])

        if deadline is not None:
            remaining = deadline - clock_fn()
            if remaining < 10:
                logger.info(
                    "Kết thúc phiên quét (%d vòng, thành công %d/%d): %s",
                    totals["cycles"],
                    totals["successful_cycles"],
                    totals["cycles"],
                    totals,
                )
                return totals
            wait_sec = min(float(interval), remaining)
            logger.info("Quét lại sau %.0fs (còn %.0fs trong phiên)...", wait_sec, remaining)
            sleep_fn(wait_sec)
        else:
            logger.info("Quét lại sau %ds...", interval)
            sleep_fn(interval)


def main(argv: list[str] | None = None) -> int:
    _configure_console_utf8()
    args = parse_args(argv)

    config_path = args.config.resolve()
    if not config_path.exists():
        print(
            f"[LỖI] Không tìm thấy file cấu hình: {config_path}\n"
            f"Hãy copy file '{BOT_DIR / 'config.example.json'}' thành '{DEFAULT_CONFIG_PATH}' "
            f"và điền 'webhook_url' của Discord trước khi chạy.",
            file=sys.stderr,
        )
        return 1

    config = load_config(config_path)
    log_path = None
    if not args.check:
        raw_log = str(config.get("log_file_path") or "ctsv_bot.log").strip()
        if raw_log:
            log_path = _resolve_path(config_path.parent, raw_log)
    _setup_logging(log_path)

    bot = CTSVBot(config=config, config_path=config_path)
    try:
        if args.check:
            return bot.run_check()

        if args.test_webhook:
            ok = bot.notifier.send_embed(
                build_test_embed(bot.store.stats()),
                category="default",
                include_mention=False,
            )
            if ok:
                logger.info("Đã gửi tin nhắn kiểm tra tới Discord Webhook thành công!")
                return 0
            logger.error("Gửi tin nhắn kiểm tra thất bại. Hãy kiểm tra lại webhook_url.")
            return 1

        if args.send_latest > 0:
            sent = bot.send_latest_preview(args.send_latest)
            logger.info("Đã gửi %d thông báo xem trước lên Discord.", sent)
            return 0 if sent > 0 else 1

        if args.init:
            bot.run_cycle(dry_run=False, seed_only=True)
            return 0

        if args.dry_run:
            summary = bot.run_cycle(dry_run=True, seed_only=False)
            logger.info("Kết quả dry-run: %s", summary)
            return 0

        if args.once:
            summary = bot.run_cycle(dry_run=False, seed_only=False)
            logger.info("Hoàn tất 1 vòng quét: %s", summary)
            return 0 if summary["errors"] == 0 else 1

        polling = config.get("polling") or {}
        cfg_interval = int(polling.get("interval_seconds", 60))
        interval = max(10, args.interval_seconds if args.interval_seconds > 0 else cfg_interval)
        prevent_sleep = bool(polling.get("prevent_sleep", True))

        if args.run_minutes > 0:
            logger.info(
                "Bắt đầu phiên quét %.1f phút (chu kỳ: %ds)...",
                args.run_minutes,
                interval,
            )
            totals = run_polling_loop(
                bot,
                interval_seconds=interval,
                max_duration_seconds=args.run_minutes * 60.0,
            )
            return 0 if totals["successful_cycles"] > 0 else 1

        if prevent_sleep:
            _set_windows_prevent_sleep(True)

        logger.info("Bắt đầu chạy CTSV HUST Bot (chu kỳ quét: %ds). Nhấn Ctrl+C để dừng.", interval)
        try:
            run_polling_loop(bot, interval_seconds=interval, max_duration_seconds=None)
            return 0
        except KeyboardInterrupt:
            logger.info("Đã dừng bot theo yêu cầu người dùng (Ctrl+C).")
            return 0
        finally:
            if prevent_sleep:
                _set_windows_prevent_sleep(False)
    finally:
        bot.close()


if __name__ == "__main__":
    raise SystemExit(main())
