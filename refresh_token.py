"""Auto-refresh CTSV HUST Office 365 / TokenBKNexus session using a persistent Chrome profile
and sync the fresh tokens to GitHub Actions Secrets and local config.json.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import time
from typing import Any
from urllib.parse import unquote

import requests

from ctsv_client import CTSVClient
from discord_notifier import COLOR_WARNING, DiscordNotifier, enforce_embed_budget

logger = logging.getLogger("refresh_token")

BOT_DIR = Path(__file__).resolve().parent
DEFAULT_REFRESH_CONFIG = BOT_DIR / "refresh_config.json"
DEFAULT_BOT_CONFIG = BOT_DIR / "config.json"
CTSV_HOME_URL = "https://ctsv.hust.edu.vn/"
CTSV_TICKET_URL = "https://ctsv.hust.edu.vn/dat-ve"


def _configure_console_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _setup_logging(log_path: Path) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)

    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = RotatingFileHandler(str(log_path), maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)


def encrypt_github_secret(public_key_b64: str, secret_value: str) -> str:
    """Encrypt a secret value using libsodium SealedBox for GitHub Actions Secrets API."""
    from nacl import encoding, public

    pub_key = public.PublicKey(public_key_b64.encode("utf-8"), encoding.Base64Encoder())
    sealed_box = public.SealedBox(pub_key)
    encrypted = sealed_box.encrypt(secret_value.encode("utf-8"))
    return base64.b64encode(encrypted).decode("utf-8")


def _github_headers(pat: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {pat.strip()}",
        "Content-Type": "application/json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ctsv-hust-token-refresher",
    }


def fetch_github_public_key(
    repo: str,
    pat: str,
    session: requests.Session | None = None,
    timeout: int = 20,
) -> tuple[str, str]:
    """Return (key_id, public_key_b64) for encrypting GitHub Actions repository secrets."""
    sess = session or requests.Session()
    url = f"https://api.github.com/repos/{repo.strip()}/actions/secrets/public-key"
    resp = sess.get(url, headers=_github_headers(pat), timeout=timeout)
    if resp.status_code in (401, 403):
        raise PermissionError(
            f"GitHub từ chối quyền (HTTP {resp.status_code}). "
            "Hãy kiểm tra Fine-grained PAT đã chọn đúng repo và bật quyền "
            "'Repository permissions -> Secrets: Read and write'."
        )
    resp.raise_for_status()
    data = resp.json()
    return str(data["key_id"]), str(data["key"])


def update_github_secrets(
    repo: str,
    pat: str,
    secrets: dict[str, str],
    session: requests.Session | None = None,
    timeout: int = 20,
) -> list[str]:
    """Encrypt and upload all non-empty secrets to GitHub Actions Repository Secrets."""
    sess = session or requests.Session()
    key_id, pub_key_b64 = fetch_github_public_key(repo, pat, session=sess, timeout=timeout)
    updated: list[str] = []

    for name, value in secrets.items():
        clean_val = str(value or "").strip()
        if not clean_val:
            continue
        encrypted_value = encrypt_github_secret(pub_key_b64, clean_val)
        url = f"https://api.github.com/repos/{repo.strip()}/actions/secrets/{name}"
        resp = sess.put(
            url,
            headers=_github_headers(pat),
            json={"encrypted_value": encrypted_value, "key_id": key_id},
            timeout=timeout,
        )
        if resp.status_code in (401, 403):
            raise PermissionError(
                f"Không có quyền ghi secret '{name}' (HTTP {resp.status_code}). "
                "Cần quyền 'Secrets: Read and write' trên Fine-grained PAT."
            )
        if resp.status_code not in (201, 204):
            resp.raise_for_status()
        updated.append(name)

    return updated


def update_local_config_tokens(config_path: Path, tokens: dict[str, str]) -> bool:
    """Update ctsv_auth tokens in local config.json while preserving all other fields."""
    if not config_path.exists():
        return False
    with config_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        return False

    auth = dict(data.get("ctsv_auth") or {})
    mapping = {
        "user_name": "user_name",
        "token_code": "token_code",
        "token_bknexus": "token_bknexus",
        "sso_bearer_token": "sso_bearer_token",
    }
    changed = False
    for src_key, dst_key in mapping.items():
        val = str(tokens.get(src_key) or "").strip()
        if val and auth.get(dst_key) != val:
            auth[dst_key] = val
            changed = True

    if changed:
        data["ctsv_auth"] = auth
        with config_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
    return changed


def extract_tokens_from_browser(context: Any, page: Any) -> dict[str, str]:
    """Read CTSV cookies and adal.idtoken from the Playwright browser context."""
    cookies = context.cookies([CTSV_HOME_URL])
    cookie_map = {str(c.get("name")): unquote(str(c.get("value") or "")) for c in cookies}

    sso_token = ""
    try:
        if page.url.startswith(CTSV_HOME_URL):
            sso_token = str(page.evaluate("() => localStorage.getItem('adal.idtoken') || ''") or "")
    except Exception:
        pass

    return {
        "user_name": cookie_map.get("UserName", "").strip(),
        "token_code": cookie_map.get("TokenCode", "").strip(),
        "token_bknexus": cookie_map.get("TokenBKNexus", "").strip(),
        "sso_bearer_token": sso_token.strip(),
    }


def clear_ctsv_session_only(context: Any, page: Any) -> None:
    """Clear only CTSV app cookies & ADAL localStorage while preserving Microsoft/ADFS SSO cookies."""
    try:
        page.goto(CTSV_HOME_URL, wait_until="domcontentloaded", timeout=20000)
        page.evaluate(
            """() => {
                for (const key of Object.keys(localStorage)) {
                    if (key.startsWith('adal.')) {
                        localStorage.removeItem(key);
                    }
                }
                for (const name of ['TokenBKNexus', 'TokenCode']) {
                    document.cookie = name + '=; Max-Age=0; path=/';
                }
            }"""
        )
    except Exception as exc:
        logger.debug("Bỏ qua bước xóa cache CTSV cũ: %s", exc)


def click_o365_login_if_present(page: Any) -> bool:
    """Click the Office 365 login button on ctsv.hust.edu.vn if the login prompt is visible."""
    selectors = [
        "button:has-text('Office 365')",
        "button:has-text('Đăng nhập Office 365')",
        "button:has-text('Đăng nhập với Office 365')",
        ".btn-sso",
        ".st-o365-box button.el-button--primary",
    ]
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=500):
                loc.click(timeout=3000)
                logger.info("Đã bấm nút đăng nhập Office 365 (%s).", sel)
                return True
        except Exception:
            continue
    return False


def submit_adfs_login_if_present(page: Any, hust_email: str, hust_password: str) -> bool:
    """Fill HUST ADFS (asso.hust.edu.vn) login form once when local credentials are provided."""
    email = str(hust_email or "").strip()
    password = str(hust_password or "")
    if (
        not email
        or not password
        or "YOUR_HUST" in email
        or "DÁN_" in email
        or "DÁN_" in password
    ):
        return False

    current_url = str(getattr(page, "url", "") or "")
    if not current_url.startswith("https://asso.hust.edu.vn/"):
        return False

    try:
        user_input = page.locator("#userNameInput").first
        pass_input = page.locator("#passwordInput").first
        next_btn = page.locator("#nextButton").first
        submit_btn = page.locator("#submitButton").first

        if user_input.is_visible(timeout=1000):
            user_input.fill(email, timeout=3000)
            if not pass_input.is_visible(timeout=400) and next_btn.is_visible(timeout=1000):
                next_btn.click(timeout=3000)
                pass_input.wait_for(state="visible", timeout=5000)

        if not pass_input.is_visible(timeout=1000):
            return False

        pass_input.fill(password, timeout=3000)
        submit_btn.click(timeout=3000)
        logger.info("Đã tự động điền form đăng nhập ADFS (asso.hust.edu.vn).")
        return True
    except Exception as exc:
        logger.warning("Không thể điền form ADFS tự động: %s", exc)
        return False


def _read_adfs_error_text(page: Any) -> str:
    current_url = str(getattr(page, "url", "") or "")
    if not current_url.startswith("https://asso.hust.edu.vn/"):
        return ""
    try:
        err_loc = page.locator("#errorText").first
        if err_loc.is_visible(timeout=400):
            return str(err_loc.inner_text(timeout=1000) or "").strip()
    except Exception:
        pass
    return ""


def verify_bknexus_token(user_name: str, token_bknexus: str, sso_token: str = "") -> tuple[bool, int, str]:
    """Verify the extracted TokenBKNexus live against bknexus/Event/GetEvents."""
    client = CTSVClient(
        user_name=user_name,
        token_bknexus=token_bknexus,
        sso_bearer_token=sso_token,
        timeout=20,
        max_retries=2,
    )
    code, text, events = client.fetch_ticket_events()
    return code == 0, code, f"{text} ({len(events)} sự kiện)"


def refresh_tokens_with_browser(
    cfg: dict[str, Any],
    base_dir: Path,
    interactive_login: bool = False,
) -> dict[str, str]:
    """Launch persistent Chrome profile, renew CTSV /dat-ve session, and return verified tokens."""
    from playwright.sync_api import sync_playwright

    raw_profile = str(cfg.get("profile_dir") or ".browser_profile")
    profile_path = Path(raw_profile)
    if not profile_path.is_absolute():
        profile_path = base_dir / profile_path
    profile_path.mkdir(parents=True, exist_ok=True)

    channel = str(cfg.get("browser_channel") or "chrome").strip() or "chrome"
    timeout_sec = int(
        cfg.get("login_timeout_seconds", 300)
        if interactive_login
        else cfg.get("headless_timeout_seconds", 45)
    )

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_path),
            channel=channel,
            headless=not interactive_login,
            viewport={"width": 1280, "height": 800},
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()

            if not interactive_login:
                clear_ctsv_session_only(context, page)

            logger.info("Đang mở %s (headless=%s)...", CTSV_TICKET_URL, not interactive_login)
            page.goto(CTSV_TICKET_URL, wait_until="domcontentloaded", timeout=30000)

            if interactive_login:
                print(
                    "\n=== ĐĂNG NHẬP OFFICE 365 LẦN ĐẦU ===\n"
                    "1. Trong cửa sổ Chrome vừa mở, đăng nhập tài khoản @sis.hust.edu.vn.\n"
                    "2. NHỚ CHỌN 'Yes / Có (Duy trì đăng nhập / Stay signed in)'!\n"
                    "3. Chờ trang /dat-ve tải xong — cửa sổ sẽ tự động đóng sau khi lấy được token.\n"
                )

            deadline = time.monotonic() + timeout_sec
            clicked_login = False
            submitted_adfs = False
            revisited_dat_ve = False
            hust_email = str(cfg.get("hust_email") or "").strip()
            hust_password = str(cfg.get("hust_password") or "")
            last_tokens: dict[str, str] = {}

            while time.monotonic() < deadline:
                tokens = extract_tokens_from_browser(context, page)
                last_tokens = tokens

                # After ADFS redirects to ctsv.hust.edu.vn/#id_token=..., mint TokenBKNexus if needed
                if (
                    tokens.get("sso_bearer_token")
                    and not tokens.get("token_bknexus")
                    and page.url.startswith(CTSV_HOME_URL)
                ):
                    tmp_client = CTSVClient(
                        user_name=tokens.get("user_name", ""),
                        sso_bearer_token=tokens["sso_bearer_token"],
                        timeout=15,
                        max_retries=1,
                    )
                    if tmp_client.refresh_bknexus_token() and tmp_client.token_bknexus:
                        tokens["token_bknexus"] = tmp_client.token_bknexus
                    elif not revisited_dat_ve and "/dat-ve" not in page.url:
                        revisited_dat_ve = True
                        try:
                            page.goto(CTSV_TICKET_URL, wait_until="domcontentloaded", timeout=20000)
                        except Exception:
                            pass

                if tokens.get("token_bknexus") and tokens.get("user_name"):
                    ok, code, info = verify_bknexus_token(
                        tokens["user_name"],
                        tokens["token_bknexus"],
                        tokens.get("sso_bearer_token", ""),
                    )
                    if ok:
                        logger.info(
                            "Lấy và xác thực TokenBKNexus thành công cho %s: %s",
                            tokens["user_name"],
                            info,
                        )
                        return tokens
                    logger.debug("Token chưa hợp lệ (RespCode=%d: %s), chờ thêm...", code, info)

                if not interactive_login:
                    if page.url.startswith("https://asso.hust.edu.vn/"):
                        if not submitted_adfs:
                            submitted_adfs = submit_adfs_login_if_present(
                                page,
                                hust_email,
                                hust_password,
                            )
                        else:
                            adfs_err = _read_adfs_error_text(page)
                            if adfs_err:
                                raise RuntimeError(
                                    f"Đăng nhập ADFS thất bại: {adfs_err} — "
                                    "kiểm tra lại hust_email / hust_password trong refresh_config.json."
                                )
                    elif not clicked_login and page.url.startswith(CTSV_HOME_URL):
                        clicked_login = click_o365_login_if_present(page)

                time.sleep(2.0)

            raise TimeoutError(
                f"Hết thời gian chờ ({timeout_sec}s) mà chưa lấy được TokenBKNexus hợp lệ "
                f"(URL hiện tại: {page.url}, có UserName={bool(last_tokens.get('user_name'))}). "
                "Phiên Microsoft Office 365 có thể đã yêu cầu đăng nhập/MFA lại — "
                "hãy chạy: python refresh_token.py --login"
            )
        finally:
            context.close()


def _notify_discord_relogin_needed(bot_config_path: Path, error_msg: str) -> None:
    if not bot_config_path.exists():
        return
    try:
        with bot_config_path.open("r", encoding="utf-8") as f:
            bot_cfg = json.load(f)
        notifier = DiscordNotifier(bot_cfg.get("discord") or {})
        embed = enforce_embed_budget({
            "author": {"name": "🔑 CẦN ĐĂNG NHẬP LẠI OFFICE 365 TRÊN MÁY"},
            "title": "Tự động gia hạn TokenBKNexus không thành công",
            "description": (
                f"Script tự động gia hạn phiên `/dat-ve` không thể lấy token mới ngầm:\n"
                f"`{error_msg[:500]}`\n\n"
                "Hãy chạy lại lệnh sau trên máy Windows để đăng nhập Office 365 1 lần:\n"
                "```powershell\n"
                ".\\.venv\\Scripts\\python.exe ctsv_bot\\refresh_token.py --login\n"
                "```"
            ),
            "color": COLOR_WARNING,
            "footer": {"text": "CTSV HUST Token Refresher"},
        })
        notifier.send_embed(embed, category="ticket_event", include_mention=False)
    except Exception as exc:
        logger.warning("Không gửi được thông báo Discord: %s", exc)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Tự động gia hạn TokenBKNexus (/dat-ve) và đồng bộ lên GitHub Secrets."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_REFRESH_CONFIG,
        help="Đường dẫn refresh_config.json (mặc định: refresh_config.json)",
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="Mở cửa sổ Chrome để đăng nhập Office 365 lần đầu (nhớ tick Duy trì đăng nhập).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chỉ lấy và xác thực token, không ghi config.json và không đẩy lên GitHub Secrets.",
    )
    parser.add_argument(
        "--test-github",
        action="store_true",
        help="Kiểm tra GitHub PAT có quyền đọc/ghi Actions Secrets trên repo hay không.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _configure_console_utf8()
    args = parse_args(argv)

    cfg_path = args.config.resolve()
    if not cfg_path.exists():
        print(
            f"[LỖI] Không tìm thấy {cfg_path}.\n"
            f"Hãy copy '{BOT_DIR / 'refresh_config.example.json'}' thành '{DEFAULT_REFRESH_CONFIG}' "
            "và điền 'github_repo' + 'github_pat' (có quyền Secrets: Read and write).",
            file=sys.stderr,
        )
        return 1

    _setup_logging(cfg_path.parent / "refresh_token.log")

    with cfg_path.open("r", encoding="utf-8") as f:
        cfg = json.load(f)

    repo = str(cfg.get("github_repo") or "").strip()
    pat = str(cfg.get("github_pat") or "").strip()

    if args.test_github:
        try:
            key_id, _ = fetch_github_public_key(repo, pat)
            logger.info("Kết nối GitHub Secrets API thành công cho '%s' (key_id=%s)!", repo, key_id)
            return 0
        except Exception as exc:
            logger.error("Kiểm tra GitHub PAT thất bại: %s", exc)
            return 1

    try:
        tokens = refresh_tokens_with_browser(cfg, cfg_path.parent, interactive_login=args.login)
    except Exception as exc:
        logger.error("Gia hạn token thất bại: %s", exc)
        if not args.login and not args.dry_run and cfg.get("notify_discord_on_relogin_needed", True):
            _notify_discord_relogin_needed(cfg_path.parent / "config.json", str(exc))
        return 1

    if args.dry_run:
        logger.info(
            "[DRY-RUN] Đã lấy token hợp lệ: user_name=%s, has_bknexus=%s, has_sso=%s, has_token_code=%s",
            tokens.get("user_name"),
            bool(tokens.get("token_bknexus")),
            bool(tokens.get("sso_bearer_token")),
            bool(tokens.get("token_code")),
        )
        return 0

    if cfg.get("update_local_config", True):
        if update_local_config_tokens(cfg_path.parent / "config.json", tokens):
            logger.info("Đã cập nhật token mới vào config.json local.")

    if cfg.get("update_github_secrets", True):
        if not repo or not pat or "DÁN_GITHUB_PAT" in pat or "WITH_SECRETS_READ_WRITE" in pat:
            logger.error(
                "Chưa điền github_pat hợp lệ trong %s — bỏ qua cập nhật GitHub Secrets.",
                cfg_path.name,
            )
            return 1
        secret_payload = {
            "CTSV_USER_NAME": tokens.get("user_name", ""),
            "CTSV_BKNEXUS_TOKEN": tokens.get("token_bknexus", ""),
            "CTSV_SSO_BEARER_TOKEN": tokens.get("sso_bearer_token", ""),
            "CTSV_TOKEN_CODE": tokens.get("token_code", ""),
        }
        try:
            updated = update_github_secrets(repo, pat, secret_payload)
            logger.info("Đã đồng bộ %d secret lên GitHub (%s): %s", len(updated), repo, ", ".join(updated))
        except Exception as exc:
            logger.error("Đồng bộ GitHub Secrets thất bại: %s", exc)
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
