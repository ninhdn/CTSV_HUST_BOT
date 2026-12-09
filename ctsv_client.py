"""HTTP API client for ctsv.hust.edu.vn."""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

from parsers import CTSV_API_BASE, CTSV_BKNEXUS_BASE

logger = logging.getLogger(__name__)

DEFAULT_SIGNATURE = "sample string 4"
RESP_CODE_AUTH_EXPIRED = 104
RESP_CODE_BKNEXUS_UNAUTHORIZED = 401


class CTSVAPIError(RuntimeError):
    """Raised when CTSV API fails after retries."""


class CTSVClient:
    """Client for public and authenticated CTSV HUST REST endpoints."""

    def __init__(
        self,
        timeout: int = 25,
        max_retries: int = 3,
        user_name: str = "",
        token_code: str = "",
        sso_bearer_token: str = "",
        token_bknexus: str = "",
        base_url: str = CTSV_API_BASE,
        bknexus_base_url: str = CTSV_BKNEXUS_BASE,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.bknexus_base_url = bknexus_base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max(1, max_retries)
        self.user_name = user_name.strip()
        self.token_code = token_code.strip()
        self.sso_bearer_token = sso_bearer_token.strip()
        self.token_bknexus = token_bknexus.strip()
        self.session = session or requests.Session()
        self.session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        })

    @property
    def has_auth(self) -> bool:
        return bool(self.user_name and self.token_code)

    @property
    def has_bknexus_auth(self) -> bool:
        return bool((self.token_bknexus and self.user_name) or self.sso_bearer_token)

    def update_auth(
        self,
        user_name: str = "",
        token_code: str = "",
        sso_bearer_token: str = "",
        token_bknexus: str = "",
    ) -> None:
        self.user_name = user_name.strip()
        self.token_code = token_code.strip()
        self.sso_bearer_token = sso_bearer_token.strip()
        self.token_bknexus = token_bknexus.strip()

    def post(
        self,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        use_auth: bool = False,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        body = dict(payload or {})
        headers: dict[str, str] = {}

        if use_auth and self.has_auth:
            body["TokenCode"] = self.token_code
            body["UserName"] = self.user_name
            if self.sso_bearer_token:
                headers["Authorization"] = f"Bearer {self.sso_bearer_token}"

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.post(
                    url,
                    json=body,
                    headers=headers or None,
                    timeout=self.timeout,
                )
                if resp.status_code >= 500:
                    raise requests.HTTPError(
                        f"HTTP {resp.status_code} from {endpoint}",
                        response=resp,
                    )
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict):
                    raise CTSVAPIError(f"Unexpected JSON type from {endpoint}: {type(data)}")
                return data
            except (requests.RequestException, ValueError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    backoff = min(2.0 ** (attempt - 1), 8.0)
                    logger.warning(
                        "CTSV request %s failed (attempt %d/%d): %s — retrying in %.1fs",
                        endpoint,
                        attempt,
                        self.max_retries,
                        exc,
                        backoff,
                    )
                    time.sleep(backoff)

        raise CTSVAPIError(f"CTSV request {endpoint} failed after {self.max_retries} attempts: {last_err}")

    def fetch_all_publish_activities(self, page_size: int = 1000) -> list[dict[str, Any]]:
        """Fetch all pages from Activity/GetPublishActivity and deduplicate by AId."""
        by_id: dict[int, dict[str, Any]] = {}
        page = 1
        while True:
            data = self.post(
                "Activity/GetPublishActivity",
                {
                    "Signature": DEFAULT_SIGNATURE,
                    "NumberRow": page_size,
                    "PageNumber": page,
                },
                use_auth=False,
            )
            if data.get("RespCode") != 0:
                raise CTSVAPIError(
                    f"GetPublishActivity error: RespCode={data.get('RespCode')} "
                    f"RespText={data.get('RespText')}"
                )
            items = data.get("Activities") or []
            for act in items:
                aid = act.get("AId")
                if aid is not None:
                    by_id[int(aid)] = act

            num_pages = int(data.get("NumberPage") or 1)
            if page >= num_pages or not items:
                break
            page += 1
        return list(by_id.values())

    def fetch_activity_detail(
        self,
        aid: int,
        use_auth: bool = False,
    ) -> tuple[int, str, dict[str, Any] | None]:
        """Fetch full activity detail (including CriteriaLst and CreateUser)."""
        data = self.post(
            "Activity/GetActivityById",
            {"AId": int(aid), "Signature": DEFAULT_SIGNATURE},
            use_auth=use_auth,
        )
        resp_code = int(data.get("RespCode", -1))
        resp_text = str(data.get("RespText") or "")
        activities = data.get("Activities") or []
        if resp_code == 0 and isinstance(activities, list) and activities:
            return resp_code, resp_text, activities[0]
        return resp_code, resp_text, None

    def check_auth_valid(self) -> tuple[bool, int, str]:
        """Lightweight session check against /Activity/GetActivityByUser."""
        if not self.has_auth:
            return False, -1, "Chưa cấu hình UserName hoặc TokenCode"
        data = self.post(
            "Activity/GetActivityByUser",
            {
                "UserCode": self.user_name,
                "Search": "",
                "NumberRow": 1,
                "PageNumber": 1,
            },
            use_auth=True,
        )
        resp_code = int(data.get("RespCode", -1))
        resp_text = str(data.get("RespText") or "")
        return resp_code == 0, resp_code, resp_text

    def fetch_user_activities(
        self,
        max_pages: int = 5,
        page_size: int = 100,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Fetch activities visible to the logged-in student via /Activity/GetActivityByUser."""
        by_id: dict[int, dict[str, Any]] = {}
        last_code = 0
        for page in range(1, max(1, max_pages) + 1):
            data = self.post(
                "Activity/GetActivityByUser",
                {
                    "UserCode": self.user_name,
                    "Search": "",
                    "NumberRow": page_size,
                    "PageNumber": page,
                },
                use_auth=True,
            )
            last_code = int(data.get("RespCode", -1))
            if last_code != 0:
                return last_code, list(by_id.values())
            items = data.get("Activities") or []
            for act in items:
                aid = act.get("AId")
                if aid is not None:
                    by_id[int(aid)] = act
            num_pages = int(data.get("NumberPage") or 1)
            if page >= num_pages or not items:
                break
        return last_code, list(by_id.values())

    def fetch_semester_activities(self, semester: str) -> tuple[int, list[dict[str, Any]]]:
        """Fetch activities by semester via Activitie/GetActivityBySemester (exact HUST endpoint)."""
        if not semester.strip():
            return 0, []
        data = self.post(
            "Activitie/GetActivityBySemester",
            {"Semester": semester.strip(), "Signature": DEFAULT_SIGNATURE},
            use_auth=True,
        )
        resp_code = int(data.get("RespCode", -1))
        items = data.get("Activities") or []
        return resp_code, items if isinstance(items, list) else []

    def fetch_all_scholarships(self, page_size: int = 1000) -> list[dict[str, Any]]:
        """Fetch all pages from HWScholarship/GetApprovedScholarship."""
        by_id: dict[int, dict[str, Any]] = {}
        page = 1
        while True:
            data = self.post(
                "HWScholarship/GetApprovedScholarship",
                {
                    "Signature": DEFAULT_SIGNATURE,
                    "NumberRow": page_size,
                    "PageNumber": page,
                },
                use_auth=False,
            )
            if data.get("RespCode") != 0:
                raise CTSVAPIError(
                    f"GetApprovedScholarship error: RespCode={data.get('RespCode')} "
                    f"RespText={data.get('RespText')}"
                )
            items = data.get("ScholarshipLst") or []
            for sch in items:
                doc_id = sch.get("DocumentId")
                if doc_id is not None:
                    by_id[int(doc_id)] = sch
            num_pages = int(data.get("NumberPage") or 1)
            if page >= num_pages or not items:
                break
            page += 1
        return list(by_id.values())

    def fetch_scholarship_detail(self, doc_id: int) -> dict[str, Any] | None:
        data = self.post(
            "HWScholarship/GetScholarshipById",
            {"DocumentId": int(doc_id), "Signature": DEFAULT_SIGNATURE},
            use_auth=False,
        )
        if data.get("RespCode") == 0 and isinstance(data.get("ScholarshipInfo"), dict):
            return data["ScholarshipInfo"]
        return None

    def fetch_all_recruitments(self, page_size: int = 1000) -> list[dict[str, Any]]:
        """Fetch all pages from HWRecruitment/GetPublishRecruitment."""
        by_id: dict[int, dict[str, Any]] = {}
        page = 1
        while True:
            data = self.post(
                "HWRecruitment/GetPublishRecruitment",
                {
                    "Signature": DEFAULT_SIGNATURE,
                    "NumberRow": page_size,
                    "PageNumber": page,
                },
                use_auth=False,
            )
            if data.get("RespCode") != 0:
                raise CTSVAPIError(
                    f"GetPublishRecruitment error: RespCode={data.get('RespCode')} "
                    f"RespText={data.get('RespText')}"
                )
            items = data.get("RecruitmentLst") or []
            for rec in items:
                doc_id = rec.get("DocumentId")
                if doc_id is not None:
                    by_id[int(doc_id)] = rec
            num_pages = int(data.get("NumberPage") or 1)
            if page >= num_pages or not items:
                break
            page += 1
        return list(by_id.values())

    def fetch_recruitment_detail(self, doc_id: int) -> dict[str, Any] | None:
        data = self.post(
            "HWRecruitment/GetRecruitmentById",
            {"DocumentId": int(doc_id), "Signature": DEFAULT_SIGNATURE},
            use_auth=False,
        )
        if data.get("RespCode") == 0 and isinstance(data.get("RecruitmentInfo"), dict):
            return data["RecruitmentInfo"]
        return None

    def post_bknexus(
        self,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        use_auth: bool = True,
    ) -> dict[str, Any]:
        """POST to https://ctsv.hust.edu.vn/bknexus/<endpoint> with TokenBKNexus auth."""
        url = f"{self.bknexus_base_url}/{endpoint.lstrip('/')}"
        body = dict(payload or {})
        if use_auth:
            if self.token_bknexus:
                body["Token"] = self.token_bknexus
            if self.user_name:
                body["UserName"] = self.user_name

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.post(url, json=body, timeout=self.timeout)
                if resp.status_code >= 500:
                    raise requests.HTTPError(
                        f"HTTP {resp.status_code} from bknexus/{endpoint}",
                        response=resp,
                    )
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict):
                    raise CTSVAPIError(
                        f"Unexpected JSON type from bknexus/{endpoint}: {type(data)}"
                    )
                return data
            except (requests.RequestException, ValueError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    backoff = min(2.0 ** (attempt - 1), 8.0)
                    logger.warning(
                        "BKNexus request %s failed (attempt %d/%d): %s — retrying in %.1fs",
                        endpoint,
                        attempt,
                        self.max_retries,
                        exc,
                        backoff,
                    )
                    time.sleep(backoff)

        raise CTSVAPIError(
            f"BKNexus request {endpoint} failed after {self.max_retries} attempts: {last_err}"
        )

    def refresh_bknexus_token(self) -> bool:
        """Exchange Office 365 AccessToken (adal.idtoken) for a fresh TokenBKNexus."""
        if not self.sso_bearer_token:
            return False
        try:
            data = self.post_bknexus(
                "Lab/LoginByAccessToken",
                {"AccessToken": self.sso_bearer_token},
                use_auth=False,
            )
        except CTSVAPIError as exc:
            logger.warning("Không thể đổi AccessToken sang TokenBKNexus: %s", exc)
            return False
        if data.get("RespCode") == 0 and data.get("Token"):
            self.token_bknexus = str(data["Token"]).strip()
            logger.info("Đã tự động làm mới TokenBKNexus từ SSO AccessToken.")
            return True
        return False

    def fetch_ticket_events(self) -> tuple[int, str, list[dict[str, Any]]]:
        """Fetch ticketed events from https://ctsv.hust.edu.vn/dat-ve (bknexus/Event/GetEvents)."""
        if not self.token_bknexus and self.sso_bearer_token:
            self.refresh_bknexus_token()

        data = self.post_bknexus("Event/GetEvents", {}, use_auth=True)
        resp_code = int(data.get("RespCode", -1))

        if (
            resp_code == RESP_CODE_BKNEXUS_UNAUTHORIZED
            and self.sso_bearer_token
            and self.refresh_bknexus_token()
        ):
            data = self.post_bknexus("Event/GetEvents", {}, use_auth=True)
            resp_code = int(data.get("RespCode", -1))

        resp_text = str(data.get("RespText") or "")
        events = data.get("Events") or []
        return resp_code, resp_text, events if isinstance(events, list) else []
