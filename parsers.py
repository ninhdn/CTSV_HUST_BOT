"""Pure parsing, formatting, URL building, and diff helpers for CTSV HUST."""

from __future__ import annotations

from datetime import datetime
import hashlib
import html
import json
import re
import unicodedata
from typing import Any

from bs4 import BeautifulSoup

CTSV_WEB_BASE = "https://ctsv.hust.edu.vn"
CTSV_API_BASE = "https://ctsv.hust.edu.vn/api-t"
CTSV_BKNEXUS_BASE = "https://ctsv.hust.edu.vn/bknexus"
CTSV_TICKET_EVENTS_URL = f"{CTSV_WEB_BASE}/dat-ve"

_URL_RE = re.compile(r"https?://[^\s<>\"'{}|\\^`\[\]]+", re.IGNORECASE)
_TRAILING_PUNCT = ".,;:!?)]}\"'"


def slugify_vi(text: str | None) -> str:
    """Convert Vietnamese title into a CTSV-compatible kebab-case URL slug."""
    if not text:
        return "chi-tiet"
    normalized = text.replace("đ", "d").replace("Đ", "d")
    normalized = unicodedata.normalize("NFKD", normalized)
    normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    normalized = normalized.lower()
    normalized = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    return normalized or "chi-tiet"


def build_activity_url(aid: int | str, name: str | None = None) -> str:
    slug = slugify_vi(name)
    return f"{CTSV_WEB_BASE}/hoat-dong/{aid}/{slug}"


def build_scholarship_url(doc_id: int | str) -> str:
    return f"{CTSV_WEB_BASE}/hoc-bong/{doc_id}/chi-tiet"


def build_recruitment_url(doc_id: int | str) -> str:
    return f"{CTSV_WEB_BASE}/doanh-nghiep/chi-tiet-bai-dang/{doc_id}"


def build_activity_image_url(avatar: str | None) -> str:
    if not avatar:
        return ""
    raw = str(avatar).strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    return f"{CTSV_API_BASE}/{raw.lstrip('/')}"


def format_datetime_vi(value: str | None) -> str:
    """Format CTSV timestamps like '2026-12-31 16:00:00' into '16:00 31/12/2026'."""
    if not value:
        return ""
    raw = str(value).strip()
    if not raw or raw.startswith("0001-01-01"):
        return ""

    cleaned = raw.replace("T", " ").rstrip("Z")
    if "." in cleaned:
        cleaned = cleaned.split(".", 1)[0]

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            if fmt == "%Y-%m-%d":
                return dt.strftime("%d/%m/%Y")
            return dt.strftime("%H:%M %d/%m/%Y")
        except ValueError:
            continue
    return raw


def _clean_url(url: str) -> str:
    return url.strip().rstrip(_TRAILING_PUNCT)


def html_to_text_and_links(html_str: str | None) -> tuple[str, list[str]]:
    """Convert CTSV HTML content into clean multi-line text and deduplicated URLs."""
    if not html_str:
        return "", []

    raw = str(html_str)
    soup = BeautifulSoup(raw, "html.parser")

    for tag in soup(["script", "style"]):
        tag.decompose()

    links: list[str] = []
    seen_links: set[str] = set()

    def _add_link(candidate: str) -> None:
        cleaned = _clean_url(candidate)
        if not cleaned:
            return
        lower = cleaned.lower()
        if not (lower.startswith("http://") or lower.startswith("https://")):
            return
        if cleaned not in seen_links:
            seen_links.add(cleaned)
            links.append(cleaned)

    for a_tag in soup.find_all("a", href=True):
        href = str(a_tag.get("href") or "").strip()
        if href and not href.lower().startswith(("mailto:", "javascript:", "#")):
            _add_link(href)

    for br in soup.find_all("br"):
        br.replace_with("\n")

    for li in soup.find_all("li"):
        li_text = li.get_text(" ", strip=True)
        li.clear()
        li.append(f"\n• {li_text}")

    for block in soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr"]):
        block.insert_before("\n")
        block.insert_after("\n")

    text = soup.get_text()
    text = html.unescape(text).replace("\xa0", " ")

    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    collapsed: list[str] = []
    prev_blank = False
    for line in lines:
        if not line:
            if not prev_blank and collapsed:
                collapsed.append("")
            prev_blank = True
        else:
            collapsed.append(line)
            prev_blank = False

    clean_text = "\n".join(collapsed).strip()

    for match in _URL_RE.findall(clean_text):
        _add_link(match)

    return clean_text, links


def format_criteria_list(criteria_lst: Any) -> list[str]:
    """Format CriteriaLst into human-readable lines."""
    if not isinstance(criteria_lst, list):
        return []
    result: list[str] = []
    for item in criteria_lst:
        if not isinstance(item, dict):
            continue
        cname = str(item.get("CName") or "").strip()
        if not cname:
            continue
        max_pt = item.get("CMaxPoint")
        if max_pt is not None and max_pt != "":
            try:
                pt_val = float(max_pt)
                pt_str = f"{pt_val:g}"
            except (TypeError, ValueError):
                pt_str = str(max_pt)
            result.append(f"• {cname} (Tối đa +{pt_str}đ)")
        else:
            result.append(f"• {cname}")
    return result


def _stable_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def activity_fingerprint(act: dict[str, Any]) -> str:
    """Compute a stable fingerprint of key mutable fields present on both list & detail responses."""
    key_fields = {
        "AName": str(act.get("AName") or "").strip(),
        "StartTime": str(act.get("StartTime") or "").strip(),
        "FinishTime": str(act.get("FinishTime") or "").strip(),
        "Deadline": str(act.get("Deadline") or "").strip(),
        "APlace": str(act.get("APlace") or "").strip(),
        "AStatus": act.get("AStatus"),
    }
    return _stable_hash(key_fields)


def diff_activity(old: dict[str, Any], new: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Return a list of (field_label, old_display, new_display) for meaningful changes."""
    diffs: list[tuple[str, str, str]] = []

    checks = [
        ("AName", "Tên hoạt động", lambda v: str(v or "").strip()),
        ("StartTime", "Thời gian bắt đầu", format_datetime_vi),
        ("FinishTime", "Thời gian kết thúc", format_datetime_vi),
        ("Deadline", "Hạn đăng ký", format_datetime_vi),
        ("APlace", "Địa điểm", lambda v: str(v or "").strip()),
        ("AStatus", "Trạng thái", lambda v: str(v) if v is not None else ""),
    ]

    for key, label, formatter in checks:
        old_val = formatter(old.get(key))
        new_val = formatter(new.get(key))
        if old_val != new_val:
            diffs.append((label, old_val or "(trống)", new_val or "(trống)"))

    if "CriteriaLst" in old and "CriteriaLst" in new:
        old_crit = format_criteria_list(old.get("CriteriaLst"))
        new_crit = format_criteria_list(new.get("CriteriaLst"))
        if old_crit != new_crit:
            diffs.append((
                "Tiêu chí ĐRL",
                f"{len(old_crit)} tiêu chí",
                f"{len(new_crit)} tiêu chí",
            ))

    return diffs


def scholarship_fingerprint(sch: dict[str, Any]) -> str:
    key_fields = {
        "Title": str(sch.get("Title") or "").strip(),
        "Deadline": str(sch.get("Deadline") or "").strip(),
        "TotalPrice": str(sch.get("TotalPrice") or "").strip(),
        "Quantity": sch.get("Quantity"),
        "Status": sch.get("Status"),
    }
    return _stable_hash(key_fields)


def recruitment_fingerprint(rec: dict[str, Any]) -> str:
    key_fields = {
        "Title": str(rec.get("Title") or "").strip(),
        "CompanyName": str(rec.get("CompanyName") or "").strip(),
        "Deadline": str(rec.get("Deadline") or "").strip(),
        "AmountType": str(rec.get("AmountType") or "").strip(),
        "Status": rec.get("Status"),
    }
    return _stable_hash(key_fields)


_PERSONAL_TICKET_KEYS = {"MyTicket", "BlockedBy", "BlockedText"}


def sanitize_ticket_event(ev: dict[str, Any]) -> dict[str, Any]:
    """Strip user-specific booking fields (Phone, TicketCode, SeatNo, Note) before saving to DB."""
    return {k: v for k, v in ev.items() if k not in _PERSONAL_TICKET_KEYS}


def ticket_event_fingerprint(ev: dict[str, Any]) -> str:
    """Stable fingerprint for /dat-ve events (excludes Registered/Remaining to avoid seat-count spam)."""
    key_fields = {
        "Title": str(ev.get("Title") or "").strip(),
        "State": str(ev.get("State") or "").strip(),
        "StateText": str(ev.get("StateText") or "").strip(),
        "StartTime": str(ev.get("StartTime") or "").strip(),
        "EndTime": str(ev.get("EndTime") or "").strip(),
        "CloseTime": str(ev.get("CloseTime") or "").strip(),
        "Location": str(ev.get("Location") or "").strip(),
        "Capacity": ev.get("Capacity"),
        "GroupName": str(ev.get("GroupName") or "").strip(),
    }
    return _stable_hash(key_fields)


def diff_ticket_event(old: dict[str, Any], new: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Return meaningful changes on a /dat-ve ticketed event (e.g. UPCOMING -> OPEN)."""
    diffs: list[tuple[str, str, str]] = []

    def _fmt_state(ev: dict[str, Any]) -> str:
        st_text = str(ev.get("StateText") or "").strip()
        st_code = str(ev.get("State") or "").strip()
        if st_text and st_code and st_text != st_code:
            return f"{st_text} ({st_code})"
        return st_text or st_code

    old_state = _fmt_state(old)
    new_state = _fmt_state(new)
    if old_state != new_state:
        diffs.append(("Trạng thái đặt vé", old_state or "(trống)", new_state or "(trống)"))

    checks = [
        ("Title", "Tên sự kiện", lambda v: str(v or "").strip()),
        ("StartTime", "Thời gian bắt đầu", format_datetime_vi),
        ("EndTime", "Thời gian kết thúc", format_datetime_vi),
        ("CloseTime", "Hạn đặt vé", format_datetime_vi),
        ("Location", "Địa điểm", lambda v: str(v or "").strip()),
        ("Capacity", "Tổng số chỗ", lambda v: "Không giới hạn" if v == 0 else str(v if v is not None else "")),
        ("GroupName", "Nhóm sự kiện", lambda v: str(v or "").strip()),
    ]
    for key, label, formatter in checks:
        old_val = formatter(old.get(key))
        new_val = formatter(new.get(key))
        if old_val != new_val:
            diffs.append((label, old_val or "(trống)", new_val or "(trống)"))

    return diffs
