"""Discord Webhook notifier and rich embed builders for CTSV HUST bot."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import time
from typing import Any

import requests

from parsers import (
    CTSV_TICKET_EVENTS_URL,
    build_activity_image_url,
    build_activity_url,
    build_recruitment_url,
    build_scholarship_url,
    format_criteria_list,
    format_datetime_vi,
    html_to_text_and_links,
)

logger = logging.getLogger(__name__)

COLOR_ACTIVITY_PUBLIC = 0x2ECC71
COLOR_ACTIVITY_INTERNAL = 0x9B59B6
COLOR_ACTIVITY_UPDATE = 0xF39C12
COLOR_SCHOLARSHIP = 0xF1C40F
COLOR_RECRUITMENT = 0x3498DB
COLOR_TICKET_EVENT = 0xE91E63
COLOR_TICKET_EVENT_UPDATE = 0xF39C12
COLOR_WARNING = 0xE74C3C
COLOR_INFO = 0x1ABC9C

MAX_TITLE = 256
MAX_DESCRIPTION = 4096
MAX_FIELD_NAME = 256
MAX_FIELD_VALUE = 1024
MAX_FIELDS = 25
MAX_TOTAL_EMBED = 5600
MAX_CONTENT = 2000


def truncate(text: str | None, limit: int, suffix: str = "...") -> str:
    if not text:
        return ""
    s = str(text).strip()
    if len(s) <= limit:
        return s
    cut = max(0, limit - len(suffix))
    return s[:cut].rstrip() + suffix


def embed_char_count(embed: dict[str, Any]) -> int:
    total = 0
    total += len(str(embed.get("title") or ""))
    total += len(str(embed.get("description") or ""))
    footer = embed.get("footer") or {}
    total += len(str(footer.get("text") or ""))
    author = embed.get("author") or {}
    total += len(str(author.get("name") or ""))
    for field in embed.get("fields") or []:
        total += len(str(field.get("name") or ""))
        total += len(str(field.get("value") or ""))
    return total


def _chunk_lines_into_fields(
    base_name: str,
    lines: list[str],
    max_chunks: int = 4,
    inline: bool = False,
) -> list[dict[str, Any]]:
    """Pack lines into one or more Discord embed fields, each <= 1024 chars."""
    if not lines:
        return []

    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    for raw_line in lines:
        line = truncate(raw_line, MAX_FIELD_VALUE - 10)
        added = len(line) + (1 if current_lines else 0)
        if current_lines and current_len + added > MAX_FIELD_VALUE:
            chunks.append("\n".join(current_lines))
            current_lines = [line]
            current_len = len(line)
        else:
            current_lines.append(line)
            current_len += added

    if current_lines:
        chunks.append("\n".join(current_lines))

    if len(chunks) > max_chunks:
        remaining = len(chunks) - max_chunks
        chunks = chunks[:max_chunks]
        chunks[-1] = truncate(
            chunks[-1],
            MAX_FIELD_VALUE - 45,
            suffix=f"\n... (+{remaining} phần nữa, xem tại link)",
        )

    fields: list[dict[str, Any]] = []
    for idx, val in enumerate(chunks, start=1):
        name = base_name if idx == 1 else f"{base_name} (tiếp {idx})"
        fields.append({
            "name": truncate(name, MAX_FIELD_NAME),
            "value": truncate(val, MAX_FIELD_VALUE),
            "inline": inline,
        })
    return fields


def enforce_embed_budget(embed: dict[str, Any], max_total: int = MAX_TOTAL_EMBED) -> dict[str, Any]:
    """Ensure every field and total embed character count stays safely within Discord limits."""
    if "title" in embed and embed["title"]:
        embed["title"] = truncate(embed["title"], MAX_TITLE)
    if "description" in embed and embed["description"]:
        embed["description"] = truncate(embed["description"], MAX_DESCRIPTION)

    fields = list(embed.get("fields") or [])[:MAX_FIELDS]
    for f in fields:
        f["name"] = truncate(f.get("name") or "-", MAX_FIELD_NAME) or "-"
        f["value"] = truncate(f.get("value") or "-", MAX_FIELD_VALUE) or "-"
    embed["fields"] = fields

    over = embed_char_count(embed) - max_total
    if over > 0 and embed.get("description"):
        desc = str(embed["description"])
        suffix = "\n... (xem đầy đủ tại link bài viết)"
        keep = max(0, len(desc) - over - len(suffix))
        if keep >= 80:
            embed["description"] = desc[:keep].rstrip() + suffix
        else:
            embed["description"] = ""

    over = embed_char_count(embed) - max_total
    if over > 0 and embed.get("fields"):
        for f in reversed(embed["fields"]):
            if over <= 0:
                break
            val = str(f.get("value") or "")
            if len(val) > 120:
                new_len = max(120, len(val) - over)
                f["value"] = truncate(val, new_len)
                over = embed_char_count(embed) - max_total

    while embed_char_count(embed) > max_total and embed.get("fields"):
        embed["fields"].pop()

    return embed


def _status_label(status: Any) -> str:
    mapping = {
        0: "Chờ duyệt (0)",
        1: "Đang mở / Đã duyệt (1)",
        2: "Đang diễn ra (2)",
        3: "Đã kết thúc (3)",
        -1: "Đã hủy (-1)",
    }
    try:
        key = int(status)
        return mapping.get(key, str(status))
    except (TypeError, ValueError):
        return str(status or "")


def build_activity_embed(
    activity: dict[str, Any],
    is_update: bool = False,
    diffs: list[tuple[str, str, str]] | None = None,
    is_internal: bool = False,
    send_thumbnail: bool = True,
) -> dict[str, Any]:
    """Build a detailed Discord embed for a CTSV HUST activity."""
    aid = activity.get("AId")
    name = str(activity.get("AName") or f"Hoạt động #{aid}").strip()
    url = build_activity_url(aid, name)

    if is_update:
        author_text = "🔄 CẬP NHẬT HOẠT ĐỘNG CTSV HUST"
        color = COLOR_ACTIVITY_UPDATE
    elif is_internal:
        author_text = "🔒 HOẠT ĐỘNG MỚI (NỘI BỘ / ĐĂNG NHẬP)"
        color = COLOR_ACTIVITY_INTERNAL
    else:
        author_text = "🆕 HOẠT ĐỘNG MỚI (CÔNG KHAI)"
        color = COLOR_ACTIVITY_PUBLIC

    desc_text, extracted_links = html_to_text_and_links(activity.get("ADesc"))
    description = truncate(desc_text, 1900, suffix="\n... (xem đầy đủ tại link bài viết)")

    fields: list[dict[str, Any]] = []

    def _add_field(field_name: str, value: str | None, inline: bool = True) -> None:
        val = str(value or "").strip()
        if val:
            fields.append({
                "name": field_name,
                "value": truncate(val, MAX_FIELD_VALUE),
                "inline": inline,
            })

    if is_update and diffs:
        diff_lines = [f"• **{lbl}**: `{old}` → `{new}`" for lbl, old, new in diffs]
        fields.extend(_chunk_lines_into_fields("📝 Thay đổi phát hiện", diff_lines, max_chunks=2))

    _add_field("🏛️ Đơn vị tổ chức", activity.get("GName"), inline=True)

    atype = str(activity.get("AType") or "").strip()
    agdesc = str(activity.get("AGDesc") or "").strip()
    cat_str = atype if (atype and atype == agdesc) else " / ".join(x for x in (atype, agdesc) if x)
    _add_field("🏷️ Phân loại", cat_str, inline=True)

    _add_field("📍 Địa điểm", activity.get("APlace"), inline=True)

    start_fmt = format_datetime_vi(activity.get("StartTime"))
    finish_fmt = format_datetime_vi(activity.get("FinishTime"))
    if start_fmt and finish_fmt:
        time_str = f"{start_fmt} → {finish_fmt}"
    else:
        time_str = start_fmt or finish_fmt
    _add_field("📅 Thời gian diễn ra", time_str, inline=True)

    _add_field("⏰ Hạn đăng ký", format_datetime_vi(activity.get("Deadline")), inline=True)

    scope_str = "Nội bộ (cần đăng nhập)" if is_internal else "Công khai"
    status_str = _status_label(activity.get("AStatus"))
    _add_field(
        "📊 Phạm vi / Trạng thái",
        f"{scope_str} | {status_str}" if status_str else scope_str,
        inline=True,
    )

    criteria_lines = format_criteria_list(activity.get("CriteriaLst"))
    if criteria_lines:
        fields.extend(
            _chunk_lines_into_fields("⭐ Tiêu chí Điểm rèn luyện", criteria_lines, max_chunks=4)
        )

    if extracted_links:
        link_lines = [f"• {lnk}" for lnk in extracted_links[:10]]
        fields.extend(_chunk_lines_into_fields("🔗 Liên kết trong mô tả", link_lines, max_chunks=2))

    creator = str(activity.get("CreateUser") or "").strip()
    created_at = format_datetime_vi(activity.get("CreateDate"))
    meta_parts = [p for p in (creator, created_at) if p]
    if meta_parts:
        _add_field("👤 Người tạo / Ngày tạo", " • ".join(meta_parts), inline=False)

    embed: dict[str, Any] = {
        "author": {"name": author_text},
        "title": truncate(f"[#{aid}] {name}", MAX_TITLE),
        "url": url,
        "description": description or "(Không có mô tả chi tiết)",
        "color": color,
        "fields": fields,
        "footer": {"text": f"CTSV HUST • Hoạt động #{aid}"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    if send_thumbnail:
        img_url = build_activity_image_url(activity.get("Avatar"))
        if img_url:
            embed["thumbnail"] = {"url": img_url}

    return enforce_embed_budget(embed)


def build_scholarship_embed(sch: dict[str, Any]) -> dict[str, Any]:
    """Build a detailed Discord embed for a CTSV HUST scholarship."""
    doc_id = sch.get("DocumentId")
    title = str(sch.get("Title") or f"Học bổng #{doc_id}").strip()
    url = build_scholarship_url(doc_id)

    content_text, links = html_to_text_and_links(sch.get("Content"))
    description = truncate(content_text, 1900, suffix="\n... (xem đầy đủ tại link học bổng)")

    fields: list[dict[str, Any]] = []

    def _add(name: str, val: Any, inline: bool = True) -> None:
        s = str(val or "").strip()
        if s:
            fields.append({"name": name, "value": truncate(s, MAX_FIELD_VALUE), "inline": inline})

    _add("💰 Giá trị học bổng", sch.get("TotalPrice"), inline=True)
    _add("👥 Số lượng", sch.get("Quantity"), inline=True)
    _add("⏰ Hạn nộp hồ sơ", format_datetime_vi(sch.get("Deadline")), inline=True)

    type_parts = [
        str(x).strip()
        for x in (sch.get("TypeInfo"), sch.get("Description"))
        if str(x or "").strip()
    ]
    if type_parts:
        _add("🏷️ Phân loại", " / ".join(dict.fromkeys(type_parts)), inline=True)

    contact_parts = [
        str(x).strip()
        for x in (sch.get("ContactName"), sch.get("ContactPhone"), sch.get("ContactEmail"))
        if str(x or "").strip()
    ]
    if contact_parts:
        _add("📞 Liên hệ", " • ".join(contact_parts), inline=False)

    if links:
        fields.extend(
            _chunk_lines_into_fields("🔗 Liên kết trong bài viết", [f"• {l}" for l in links[:10]], max_chunks=2)
        )

    _add("🕒 Ngày đăng", format_datetime_vi(sch.get("CreateTime")), inline=True)

    embed: dict[str, Any] = {
        "author": {"name": "🎓 HỌC BỔNG MỚI — CTSV HUST"},
        "title": truncate(f"[Học bổng #{doc_id}] {title}", MAX_TITLE),
        "url": url,
        "description": description or "(Xem chi tiết tại trang CTSV HUST)",
        "color": COLOR_SCHOLARSHIP,
        "fields": fields,
        "footer": {"text": f"CTSV HUST • Học bổng #{doc_id}"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return enforce_embed_budget(embed)


def build_recruitment_embed(rec: dict[str, Any]) -> dict[str, Any]:
    """Build a detailed Discord embed for a CTSV HUST recruitment posting."""
    doc_id = rec.get("DocumentId")
    title = str(rec.get("Title") or f"Tuyển dụng #{doc_id}").strip()
    url = build_recruitment_url(doc_id)

    sections: list[str] = []
    all_links: list[str] = []
    seen_links: set[str] = set()

    for label, key in (
        ("Mô tả công việc", "WorkDescription"),
        ("Yêu cầu công việc", "WorkRequire"),
        ("Quyền lợi", "Benefit"),
        ("Yêu cầu hồ sơ", "ResumeRequire"),
    ):
        txt, links = html_to_text_and_links(rec.get(key))
        if txt:
            sections.append(f"**{label}:**\n{txt}")
        for lnk in links:
            if lnk not in seen_links:
                seen_links.add(lnk)
                all_links.append(lnk)

    description = truncate(
        "\n\n".join(sections),
        1900,
        suffix="\n... (xem đầy đủ tại link tuyển dụng)",
    )

    fields: list[dict[str, Any]] = []

    def _add(name: str, val: Any, inline: bool = True) -> None:
        s = str(val or "").strip()
        if s:
            fields.append({"name": name, "value": truncate(s, MAX_FIELD_VALUE), "inline": inline})

    _add("🏢 Doanh nghiệp", rec.get("CompanyName"), inline=True)

    pos_parts = [
        str(x).strip()
        for x in (rec.get("WorkPosition"), rec.get("WorkType"))
        if str(x or "").strip()
    ]
    if pos_parts:
        _add("👔 Vị trí / Hình thức", " • ".join(pos_parts), inline=True)

    _add("💵 Mức lương", rec.get("AmountType"), inline=True)
    _add("📍 Địa điểm làm việc", rec.get("WorkAddress"), inline=True)
    _add("⏰ Hạn ứng tuyển", format_datetime_vi(rec.get("Deadline")), inline=True)
    _add("👥 Số lượng tuyển", rec.get("QuantityCandidate"), inline=True)
    _add("🎯 Ngành yêu cầu", rec.get("CareerRequire"), inline=False)

    req_parts = [
        str(x).strip()
        for x in (rec.get("DegreeRequire"), rec.get("WorkExperience"))
        if str(x or "").strip()
    ]
    if req_parts:
        _add("📘 Trình độ / Kinh nghiệm", " • ".join(req_parts), inline=True)

    _add("🛠️ Kỹ năng bắt buộc", rec.get("SkillCompulsory"), inline=False)

    contact_parts = [
        str(x).strip()
        for x in (rec.get("ContactName"), rec.get("ContactEmail"))
        if str(x or "").strip()
    ]
    if contact_parts:
        _add("📞 Liên hệ", " • ".join(contact_parts), inline=False)

    if all_links:
        fields.extend(
            _chunk_lines_into_fields("🔗 Liên kết trong bài đăng", [f"• {l}" for l in all_links[:10]], max_chunks=2)
        )

    _add("🕒 Ngày đăng", format_datetime_vi(rec.get("CreateTime")), inline=True)

    embed: dict[str, Any] = {
        "author": {"name": "💼 TUYỂN DỤNG MỚI — CTSV HUST"},
        "title": truncate(f"[Tuyển dụng #{doc_id}] {title}", MAX_TITLE),
        "url": url,
        "description": description or "(Xem chi tiết tại trang CTSV HUST)",
        "color": COLOR_RECRUITMENT,
        "fields": fields,
        "footer": {"text": f"CTSV HUST • Tuyển dụng #{doc_id}"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return enforce_embed_budget(embed)


def build_ticket_event_embed(
    ev: dict[str, Any],
    is_update: bool = False,
    diffs: list[tuple[str, str, str]] | None = None,
) -> dict[str, Any]:
    """Build a detailed Discord embed for a /dat-ve ticketed event."""
    eid = ev.get("Id")
    title = str(ev.get("Title") or f"Sự kiện đặt vé #{eid}").strip()

    if is_update:
        author_text = "🎟️ MỞ ĐẶT VÉ / CẬP NHẬT SỰ KIỆN — CTSV HUST"
        color = COLOR_TICKET_EVENT_UPDATE
    else:
        author_text = "🎟️ SỰ KIỆN ĐẶT VÉ MỚI — CTSV HUST"
        color = COLOR_TICKET_EVENT

    content_text, links = html_to_text_and_links(ev.get("Content"))
    description = truncate(content_text, 1900, suffix="\n... (xem đầy đủ tại trang Đặt vé)")

    fields: list[dict[str, Any]] = []

    def _add(name: str, val: Any, inline: bool = True) -> None:
        s = str(val or "").strip()
        if s:
            fields.append({"name": name, "value": truncate(s, MAX_FIELD_VALUE), "inline": inline})

    if is_update and diffs:
        diff_lines = [f"• **{lbl}**: `{old}` → `{new}`" for lbl, old, new in diffs]
        fields.extend(_chunk_lines_into_fields("📝 Thay đổi phát hiện", diff_lines, max_chunks=2))

    st_text = str(ev.get("StateText") or "").strip()
    st_code = str(ev.get("State") or "").strip()
    state_display = f"{st_text} ({st_code})" if (st_text and st_code and st_text != st_code) else (st_text or st_code)
    _add("📌 Trạng thái", state_display, inline=True)
    _add("🗂️ Nhóm sự kiện", ev.get("GroupName"), inline=True)

    start_fmt = format_datetime_vi(ev.get("StartTime"))
    end_fmt = format_datetime_vi(ev.get("EndTime"))
    time_str = f"{start_fmt} → {end_fmt}" if (start_fmt and end_fmt) else (start_fmt or end_fmt)
    _add("📅 Thời gian diễn ra", time_str, inline=True)
    _add("⏰ Hạn đặt vé", format_datetime_vi(ev.get("CloseTime")), inline=True)
    _add("📍 Địa điểm", ev.get("Location"), inline=True)

    capacity = ev.get("Capacity")
    registered = ev.get("Registered")
    remaining = ev.get("Remaining")
    if capacity is not None:
        try:
            cap_int = int(capacity)
            reg_int = int(registered or 0)
            if cap_int > 0:
                rem_int = int(remaining) if remaining is not None else max(0, cap_int - reg_int)
                rem_str = f"còn {rem_int} chỗ" if rem_int > 0 else "hết chỗ"
                seat_str = f"{reg_int}/{cap_int} ({rem_str})"
            else:
                seat_str = f"{reg_int} lượt (không giới hạn chỗ)"
            _add("💺 Số chỗ", seat_str, inline=True)
        except (TypeError, ValueError):
            pass

    if ev.get("AllowCancel") is not None:
        _add("↩️ Hủy vé", "Cho phép hủy vé" if ev.get("AllowCancel") else "Không cho hủy", inline=True)

    if links:
        fields.extend(
            _chunk_lines_into_fields("🔗 Liên kết trong mô tả", [f"• {l}" for l in links[:10]], max_chunks=2)
        )

    embed: dict[str, Any] = {
        "author": {"name": author_text},
        "title": truncate(f"[Đặt vé #{eid}] {title}", MAX_TITLE),
        "url": CTSV_TICKET_EVENTS_URL,
        "description": description or "(Xem chi tiết và đặt vé tại https://ctsv.hust.edu.vn/dat-ve)",
        "color": color,
        "fields": fields,
        "footer": {"text": f"CTSV HUST • Đặt vé #{eid}"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return enforce_embed_budget(embed)


def build_bknexus_auth_expired_embed(user_name: str, resp_text: str) -> dict[str, Any]:
    embed: dict[str, Any] = {
        "author": {"name": "⚠️ CẢNH BÁO PHIÊN ĐẶT VÉ (/dat-ve) CTSV HUST"},
        "title": "TokenBKNexus đã hết hạn — Cần cập nhật lại để quét /dat-ve",
        "url": CTSV_TICKET_EVENTS_URL,
        "description": (
            f"Trang **Đặt vé sự kiện** (`/dat-ve`) cho tài khoản `{user_name or '(chưa rõ)'}` "
            f"nhận phản hồi hết hạn phiên (`RespCode=401`: {resp_text or 'Phiên đăng nhập không hợp lệ'}).\n\n"
            "**Bot vẫn đang tiếp tục quét đầy đủ các mục Công khai** (Hoạt động công khai, Học bổng, Tuyển dụng). "
            "Để tiếp tục nhận thông báo sự kiện mới trên `/dat-ve`, hãy cập nhật `CTSV_BKNEXUS_TOKEN` "
            "(cookie `TokenBKNexus`) hoặc `CTSV_SSO_BEARER_TOKEN` (`adal.idtoken`) trong GitHub Secrets / `config.json`."
        ),
        "color": COLOR_WARNING,
        "footer": {"text": "CTSV HUST Bot • Cảnh báo tự động (chỉ gửi 1 lần cho mỗi token)"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return enforce_embed_budget(embed)


def build_auth_expired_embed(user_name: str, resp_text: str) -> dict[str, Any]:
    embed: dict[str, Any] = {
        "author": {"name": "⚠️ CẢNH BÁO PHIÊN ĐĂNG NHẬP CTSV HUST"},
        "title": "TokenCode CTSV đã hết hạn — Cần cập nhật lại",
        "description": (
            f"Tài khoản `{user_name or '(chưa rõ)'}` nhận phản hồi hết hạn phiên (`RespCode=104`: "
            f"{resp_text or 'Phiên đăng nhập đã hết hạn'}).\n\n"
            "**Bot vẫn đang tiếp tục quét đầy đủ các mục Công khai** (Sự kiện công khai, Học bổng, "
            "Tuyển dụng). Để tiếp tục quét các hoạt động nội bộ / quét `AId` liên tục, hãy cập nhật "
            "`token_code` mới trong `ctsv_bot/config.json` (bot sẽ tự nạp lại không cần khởi động lại)."
        ),
        "color": COLOR_WARNING,
        "footer": {"text": "CTSV HUST Bot • Cảnh báo tự động (chỉ gửi 1 lần cho mỗi token)"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return enforce_embed_budget(embed)


def build_test_embed(stats: dict[str, Any]) -> dict[str, Any]:
    embed: dict[str, Any] = {
        "author": {"name": "✅ KIỂM TRA KẾT NỐI DISCORD WEBHOOK"},
        "title": "CTSV HUST Bot đã kết nối thành công!",
        "description": (
            "Webhook hoạt động bình thường. Bot sẽ gửi thông báo chi tiết ngay khi có "
            "Hoạt động & Sự kiện ĐRL, Học bổng hoặc Tuyển dụng mới trên `ctsv.hust.edu.vn`."
        ),
        "color": COLOR_INFO,
        "fields": [
            {"name": "📌 Hoạt động đã lưu", "value": str(stats.get("activities", 0)), "inline": True},
            {"name": "🎓 Học bổng đã lưu", "value": str(stats.get("scholarships", 0)), "inline": True},
            {"name": "💼 Tuyển dụng đã lưu", "value": str(stats.get("recruitments", 0)), "inline": True},
            {"name": "🎟️ Đặt vé đã lưu", "value": str(stats.get("ticket_events", 0)), "inline": True},
            {"name": "🔢 AId lớn nhất", "value": str(stats.get("max_seen_aid", 0)), "inline": True},
        ],
        "footer": {"text": "CTSV HUST Bot"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return enforce_embed_budget(embed)


class DiscordNotifier:
    """Rate-limit-aware Discord Webhook sender."""

    def __init__(
        self,
        discord_config: dict[str, Any],
        timeout: int = 20,
        max_retries: int = 4,
        session: requests.Session | None = None,
    ) -> None:
        self.update_config(discord_config)
        self.timeout = timeout
        self.max_retries = max(1, max_retries)
        self.session = session or requests.Session()
        self._last_sent_ts = 0.0

    def update_config(self, discord_config: dict[str, Any]) -> None:
        self.webhook_url = str(discord_config.get("webhook_url") or "").strip()
        self.activity_webhook_url = str(discord_config.get("activity_webhook_url") or "").strip()
        self.scholarship_webhook_url = str(discord_config.get("scholarship_webhook_url") or "").strip()
        self.recruitment_webhook_url = str(discord_config.get("recruitment_webhook_url") or "").strip()
        self.ticket_event_webhook_url = str(discord_config.get("ticket_event_webhook_url") or "").strip()
        self.mention = str(discord_config.get("mention") or "").strip()
        self.username = str(discord_config.get("username") or "CTSV HUST Bot").strip()
        self.avatar_url = str(discord_config.get("avatar_url") or "").strip()
        self.send_thumbnail = bool(discord_config.get("send_thumbnail", True))
        self.request_delay_seconds = float(discord_config.get("request_delay_seconds", 1.2))

    def get_webhook_url(self, category: str = "default") -> str:
        mapping = {
            "activity": self.activity_webhook_url,
            "scholarship": self.scholarship_webhook_url,
            "recruitment": self.recruitment_webhook_url,
            "ticket_event": self.ticket_event_webhook_url,
        }
        return mapping.get(category) or self.webhook_url

    def send_embed(
        self,
        embed: dict[str, Any],
        category: str = "default",
        webhook_url: str | None = None,
        content: str | None = None,
        include_mention: bool = True,
    ) -> bool:
        target_url = (webhook_url or self.get_webhook_url(category)).strip()
        if not target_url or "YOUR_WEBHOOK_ID" in target_url:
            logger.error("Discord webhook_url chưa được cấu hình hợp lệ (category=%s).", category)
            return False

        msg_content = content if content is not None else (self.mention if include_mention else "")
        payload: dict[str, Any] = {
            "username": self.username,
            "embeds": [enforce_embed_budget(dict(embed))],
        }
        if self.avatar_url:
            payload["avatar_url"] = self.avatar_url
        if msg_content:
            payload["content"] = truncate(msg_content, MAX_CONTENT)

        elapsed = time.monotonic() - self._last_sent_ts
        if self._last_sent_ts > 0 and elapsed < self.request_delay_seconds:
            time.sleep(self.request_delay_seconds - elapsed)

        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.post(target_url, json=payload, timeout=self.timeout)
                self._last_sent_ts = time.monotonic()

                if 200 <= resp.status_code < 300:
                    return True

                if resp.status_code == 429:
                    retry_after = 2.0
                    try:
                        body = resp.json()
                        retry_after = float(body.get("retry_after", retry_after))
                    except ValueError:
                        header_val = resp.headers.get("Retry-After")
                        if header_val:
                            try:
                                retry_after = float(header_val)
                            except ValueError:
                                pass
                    wait_sec = min(max(retry_after, 0.5) + 0.3, 30.0)
                    logger.warning(
                        "Discord rate limit (429), chờ %.2fs rồi thử lại (%d/%d)...",
                        wait_sec,
                        attempt,
                        self.max_retries,
                    )
                    time.sleep(wait_sec)
                    continue

                if resp.status_code >= 500 and attempt < self.max_retries:
                    wait_sec = min(2.0 ** attempt, 10.0)
                    logger.warning(
                        "Discord HTTP %d, thử lại sau %.1fs (%d/%d)...",
                        resp.status_code,
                        wait_sec,
                        attempt,
                        self.max_retries,
                    )
                    time.sleep(wait_sec)
                    continue

                logger.error(
                    "Discord webhook thất bại HTTP %d: %s",
                    resp.status_code,
                    resp.text[:500],
                )
                return False
            except requests.RequestException as exc:
                logger.warning(
                    "Lỗi mạng khi gửi Discord (lần %d/%d): %s",
                    attempt,
                    self.max_retries,
                    exc,
                )
                if attempt < self.max_retries:
                    time.sleep(min(2.0 ** attempt, 10.0))

        return False
