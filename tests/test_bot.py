"""Unit tests for the CTSV HUST Discord notification bot."""

from __future__ import annotations

from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

BOT_DIR = Path(__file__).resolve().parents[1]
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))

from bot import CTSVBot, apply_env_overrides, run_polling_loop
from ctsv_client import CTSVClient, RESP_CODE_AUTH_EXPIRED, RESP_CODE_BKNEXUS_UNAUTHORIZED
from refresh_token import (
    encrypt_github_secret,
    submit_adfs_login_if_present,
    update_github_secrets,
    update_local_config_tokens,
)
from discord_notifier import (
    DiscordNotifier,
    MAX_FIELD_VALUE,
    MAX_FIELDS,
    MAX_TITLE,
    build_activity_embed,
    build_recruitment_embed,
    build_scholarship_embed,
    build_ticket_event_embed,
    embed_char_count,
)
from parsers import (
    activity_fingerprint,
    build_activity_image_url,
    build_activity_url,
    build_recruitment_url,
    build_scholarship_url,
    diff_activity,
    diff_ticket_event,
    format_datetime_vi,
    html_to_text_and_links,
    slugify_vi,
    ticket_event_fingerprint,
)
from storage import StateStore


class TestParsers(unittest.TestCase):
    def test_slugify_vi_and_urls(self) -> None:
        self.assertEqual(
            slugify_vi("Bài thi tìm hiểu Pháp luật & Quy chế ĐH Bách khoa!"),
            "bai-thi-tim-hieu-phap-luat-quy-che-dh-bach-khoa",
        )
        self.assertEqual(slugify_vi(""), "chi-tiet")
        self.assertEqual(
            build_activity_url(16063, "Ngày hội ĐRL"),
            "https://ctsv.hust.edu.vn/hoat-dong/16063/ngay-hoi-drl",
        )
        self.assertEqual(
            build_scholarship_url(270),
            "https://ctsv.hust.edu.vn/hoc-bong/270/chi-tiet",
        )
        self.assertEqual(
            build_recruitment_url(4281),
            "https://ctsv.hust.edu.vn/doanh-nghiep/chi-tiet-bai-dang/4281",
        )
        self.assertEqual(
            build_activity_image_url("UploadFile/CTSV/DownloadImageAcitivity?AId=16063"),
            "https://ctsv.hust.edu.vn/api-t/UploadFile/CTSV/DownloadImageAcitivity?AId=16063",
        )

    def test_format_datetime_vi(self) -> None:
        self.assertEqual(format_datetime_vi("2026-12-31 16:00:00"), "16:00 31/12/2026")
        self.assertEqual(format_datetime_vi("2026-12-07T08:30:00Z"), "08:30 07/12/2026")
        self.assertEqual(format_datetime_vi("0001-01-01 00:00:00"), "")
        self.assertEqual(format_datetime_vi(None), "")

    def test_html_to_text_and_links(self) -> None:
        raw_html = (
            '<p>Tham gia t&aacute;i t&#7841;o t&#7841;i '
            '<a href="https://forms.office.com/r/abc123">Link MSForm</a></p>'
            '<ul><li>Mục 1: https://hust.edu.vn/info.</li>'
            '<li><a href="mailto:test@hust.edu.vn">Email</a></li></ul>'
            '<p>Link lặp: https://forms.office.com/r/abc123</p>'
        )
        text, links = html_to_text_and_links(raw_html)
        self.assertIn("Link MSForm", text)
        self.assertIn("• Mục 1:", text)
        self.assertEqual(
            links,
            ["https://forms.office.com/r/abc123", "https://hust.edu.vn/info"],
        )

    def test_diff_activity(self) -> None:
        old = {
            "AId": 100,
            "AName": "Sự kiện A",
            "StartTime": "2026-12-10 08:00:00",
            "FinishTime": "2026-12-10 11:00:00",
            "Deadline": "2026-12-09 17:00:00",
            "APlace": "C2",
            "AStatus": 1,
        }
        new = dict(old, Deadline="2026-12-10 07:00:00", APlace="Hội trường C2")
        self.assertNotEqual(activity_fingerprint(old), activity_fingerprint(new))
        diffs = diff_activity(old, new)
        labels = [d[0] for d in diffs]
        self.assertIn("Hạn đăng ký", labels)
        self.assertIn("Địa điểm", labels)


class TestStateStore(unittest.TestCase):
    def test_store_lifecycle(self) -> None:
        store = StateStore(":memory:")
        self.addCleanup(store.close)

        self.assertFalse(store.is_initialized())
        store.upsert_item("activity", 16063, "Act 1", "fp1", {"AId": 16063})
        store.update_max_seen_aid(16063)
        store.set_missing_aids([16061, 16062, 16061])
        store.mark_initialized()

        self.assertTrue(store.is_initialized())
        self.assertEqual(store.get_max_seen_aid(), 16063)
        self.assertEqual(store.get_missing_aids(), [16061, 16062])
        item = store.get_item("activity", 16063)
        self.assertIsNotNone(item)
        self.assertEqual(item["fingerprint"], "fp1")
        self.assertEqual(store.stats()["activities"], 1)

    def test_single_file_db_mode_no_wal_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "state.db"
            with patch.dict(os.environ, {"CTSV_SINGLE_FILE_DB": "1"}):
                store = StateStore(db_path)
                store.upsert_item("activity", 16063, "Act", "fp1", {"AId": 16063})
                store.mark_initialized()
                store.close()

            self.assertTrue(db_path.exists())
            self.assertFalse(Path(str(db_path) + "-wal").exists())
            self.assertFalse(Path(str(db_path) + "-shm").exists())

            reopened = StateStore(db_path)
            try:
                self.assertTrue(reopened.is_initialized())
                self.assertIsNotNone(reopened.get_item("activity", 16063))
            finally:
                reopened.close()


class TestEnvOverrides(unittest.TestCase):
    def test_apply_env_overrides(self) -> None:
        base = {
            "discord": {"webhook_url": "old", "mention": ""},
            "ctsv_auth": {"enabled": False, "user_name": "", "token_code": ""},
            "state_db_path": "state.db",
        }
        env = {
            "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/999/secret",
            "DISCORD_MENTION": "@everyone",
            "CTSV_AUTH_ENABLED": "true",
            "CTSV_USER_NAME": "20231234",
            "CTSV_TOKEN_CODE": "tok123",
            "CTSV_STATE_DB_PATH": ":memory:",
        }
        with patch.dict(os.environ, env, clear=False):
            cfg = apply_env_overrides(base)
        self.assertEqual(cfg["discord"]["webhook_url"], "https://discord.com/api/webhooks/999/secret")
        self.assertEqual(cfg["discord"]["mention"], "@everyone")
        self.assertTrue(cfg["ctsv_auth"]["enabled"])
        self.assertEqual(cfg["ctsv_auth"]["user_name"], "20231234")
        self.assertEqual(cfg["ctsv_auth"]["token_code"], "tok123")
        self.assertEqual(cfg["state_db_path"], ":memory:")


class TestDiscordNotifier(unittest.TestCase):
    def test_giant_activity_embed_respects_discord_limits(self) -> None:
        huge_criteria = [
            {
                "CId": i,
                "CName": f"Tiêu chí điểm rèn luyện số {i} với nội dung rất dài " + ("abc " * 25),
                "CMaxPoint": 5.0,
            }
            for i in range(1, 26)
        ]
        act = {
            "AId": 16099,
            "AName": "Hoạt động siêu dài " + ("X" * 300),
            "AType": "Hoạt động cộng đồng",
            "AGDesc": "Hoạt động cộng đồng",
            "GName": "Ban CTSV",
            "APlace": "Hội trường C2",
            "StartTime": "2026-12-15 08:00:00",
            "FinishTime": "2026-12-15 17:00:00",
            "Deadline": "2026-12-14 23:59:00",
            "CreateUser": "admin@hust.edu.vn",
            "CreateDate": "2026-12-08 10:00:00",
            "AStatus": 1,
            "Avatar": "UploadFile/CTSV/DownloadImageAcitivity?AId=16099",
            "ADesc": "<p>" + ("Nội dung rất dài. " * 600) + "</p>",
            "CriteriaLst": huge_criteria,
        }
        embed = build_activity_embed(act, send_thumbnail=True)
        self.assertLessEqual(len(embed["title"]), MAX_TITLE)
        self.assertLessEqual(len(embed["fields"]), MAX_FIELDS)
        for field in embed["fields"]:
            self.assertLessEqual(len(field["value"]), MAX_FIELD_VALUE)
        self.assertLessEqual(embed_char_count(embed), 5600)
        self.assertIn("thumbnail", embed)

    def test_scholarship_and_recruitment_embeds(self) -> None:
        sch_embed = build_scholarship_embed({
            "DocumentId": 270,
            "Title": "Học bổng ABC",
            "TotalPrice": "5.000.000đ",
            "Quantity": 10,
            "Deadline": "2027-01-15 16:00:00",
            "Content": "<p>Đăng ký tại https://hust.edu.vn/hb</p>",
        })
        self.assertIn("270", sch_embed["title"])
        self.assertLessEqual(embed_char_count(sch_embed), 5600)

        rec_embed = build_recruitment_embed({
            "DocumentId": 4281,
            "CompanyName": "Pepsico",
            "Title": "Kỹ sư tự động hóa",
            "AmountType": "12-15 Triệu",
            "Deadline": "2027-01-20 17:00:00",
            "WorkDescription": "<ul><li>Vận hành dây chuyền</li></ul>",
        })
        self.assertIn("4281", rec_embed["title"])
        self.assertLessEqual(embed_char_count(rec_embed), 5600)

    def test_rate_limit_429_retry(self) -> None:
        mock_session = MagicMock()
        resp_429 = MagicMock()
        resp_429.status_code = 429
        resp_429.json.return_value = {"retry_after": 0.01}
        resp_429.headers = {}

        resp_204 = MagicMock()
        resp_204.status_code = 204
        resp_204.text = ""

        mock_session.post.side_effect = [resp_429, resp_204]
        notifier = DiscordNotifier(
            {
                "webhook_url": "https://discord.com/api/webhooks/12345/abcdef",
                "request_delay_seconds": 0.0,
            },
            session=mock_session,
        )
        ok = notifier.send_embed({"title": "Test", "description": "Hello"})
        self.assertTrue(ok)
        self.assertEqual(mock_session.post.call_count, 2)


class TestCTSVBotWorkflow(unittest.TestCase):
    def _make_config(self, auth_enabled: bool = False) -> dict:
        return {
            "discord": {
                "webhook_url": "https://discord.com/api/webhooks/12345/token",
                "send_thumbnail": True,
                "request_delay_seconds": 0.0,
            },
            "ctsv_auth": {
                "enabled": auth_enabled,
                "user_name": "20231234",
                "token_code": "secret_token_1",
                "sso_bearer_token": "",
                "enable_aid_scanner": True,
                "aid_lookahead_gap": 3,
                "aid_retry_window": 10,
                "aid_request_delay_seconds": 0.0,
                "user_activity_max_pages": 2,
                "semester": "",
            },
            "feeds": {
                "activities": True,
                "scholarships": True,
                "recruitments": True,
                "notify_activity_updates": True,
            },
            "polling": {"page_size": 1000},
        }

    def test_seed_then_new_update_and_retry_on_webhook_failure(self) -> None:
        store = StateStore(":memory:")
        self.addCleanup(store.close)

        act1 = {
            "AId": 100,
            "AName": "Hoạt động cũ",
            "StartTime": "2026-12-01 08:00:00",
            "FinishTime": "2026-12-01 10:00:00",
            "Deadline": "2026-11-30 23:59:00",
            "APlace": "C1",
            "AStatus": 1,
            "Publish": 1,
        }
        client = MagicMock()
        client.has_auth = False
        client.has_bknexus_auth = False
        client.fetch_all_publish_activities.return_value = [act1]
        client.fetch_all_scholarships.return_value = [{"DocumentId": 10, "Title": "HB cũ"}]
        client.fetch_all_recruitments.return_value = [{"DocumentId": 20, "Title": "TD cũ"}]

        notifier = MagicMock()
        notifier.send_thumbnail = True
        notifier.send_embed.return_value = True

        bot = CTSVBot(self._make_config(False), client=client, notifier=notifier, store=store)

        # Cycle 1: initial seed -> 0 Discord notifications
        s1 = bot.run_cycle()
        self.assertEqual(s1["new_activities"], 0)
        self.assertEqual(notifier.send_embed.call_count, 0)
        self.assertTrue(store.is_initialized())
        self.assertEqual(store.get_max_seen_aid(), 100)

        # Cycle 2: new activity #101 arrives, but webhook FAILS -> must NOT be saved in DB
        act2 = dict(act1, AId=101, AName="Hoạt động mới")
        act2_detail = dict(
            act2,
            CreateUser="ctsv@hust.edu.vn",
            CriteriaLst=[{"CName": "Ý thức học tập", "CMaxPoint": 5.0}],
        )
        client.fetch_all_publish_activities.return_value = [act1, act2]
        client.fetch_activity_detail.return_value = (0, "OK", act2_detail)
        notifier.send_embed.return_value = False

        s2 = bot.run_cycle()
        self.assertEqual(s2["new_activities"], 0)
        self.assertEqual(s2["errors"], 1)
        self.assertIsNone(store.get_item("activity", 101))

        # Cycle 3: webhook recovers -> activity #101 is retried, enriched, sent, and saved!
        notifier.send_embed.return_value = True
        s3 = bot.run_cycle()
        self.assertEqual(s3["new_activities"], 1)
        self.assertIsNotNone(store.get_item("activity", 101))
        sent_embed = notifier.send_embed.call_args_list[-1].args[0]
        field_names = [f["name"] for f in sent_embed["fields"]]
        self.assertIn("⭐ Tiêu chí Điểm rèn luyện", field_names)

        # Cycle 4: activity #101 changes Deadline & APlace -> triggers update embed!
        act2_updated = dict(act2_detail, Deadline="2026-12-05 23:59:00", APlace="Hội trường C2")
        client.fetch_all_publish_activities.return_value = [act1, act2_updated]
        client.fetch_activity_detail.return_value = (0, "OK", act2_updated)
        s4 = bot.run_cycle()
        self.assertEqual(s4["updated_activities"], 1)

    def test_aid_scanner_catches_internal_and_retries_missing_gap(self) -> None:
        store = StateStore(":memory:")
        self.addCleanup(store.close)
        store.upsert_item("activity", 200, "Old", "fp", {"AId": 200})
        store.update_max_seen_aid(200)
        store.mark_initialized()

        internal_202 = {
            "AId": 202,
            "AName": "Hoạt động nội bộ CLB",
            "Publish": 0,
            "AStatus": 1,
            "CreateUser": "clb@hust.edu.vn",
            "CriteriaLst": [{"CName": "Tham gia CLB", "CMaxPoint": 3.0}],
        }
        delayed_201 = {
            "AId": 201,
            "AName": "Hoạt động duyệt trễ",
            "Publish": 0,
            "AStatus": 1,
            "CreateUser": "khoa@hust.edu.vn",
            "CriteriaLst": [],
        }

        client = MagicMock()
        client.has_auth = True
        client.has_bknexus_auth = False
        client.user_name = "20231234"
        client.token_code = "secret_token_1"
        client.check_auth_valid.return_value = (True, 0, "OK")
        client.fetch_all_publish_activities.return_value = []
        client.fetch_user_activities.return_value = (0, [])
        client.fetch_all_scholarships.return_value = []
        client.fetch_all_recruitments.return_value = []

        # First scan: 201 missing, 202 exists, 203/204/205 missing -> finds 202 and records 201 as missing
        def detail_round1(aid: int, use_auth: bool = False):
            if aid == 202:
                return (0, "OK", internal_202)
            return (0, "OK", None)

        client.fetch_activity_detail.side_effect = detail_round1
        notifier = MagicMock()
        notifier.send_thumbnail = False
        notifier.send_embed.return_value = True

        bot = CTSVBot(self._make_config(True), client=client, notifier=notifier, store=store)
        s1 = bot.run_cycle()
        self.assertEqual(s1["new_activities"], 1)
        self.assertIsNotNone(store.get_item("activity", 202))
        self.assertIn(201, store.get_missing_aids())

        # Second scan: 201 now appears -> retry window catches it!
        def detail_round2(aid: int, use_auth: bool = False):
            if aid == 201:
                return (0, "OK", delayed_201)
            return (0, "OK", None)

        client.fetch_activity_detail.side_effect = detail_round2
        s2 = bot.run_cycle()
        self.assertEqual(s2["new_activities"], 1)
        self.assertIsNotNone(store.get_item("activity", 201))
        self.assertNotIn(201, store.get_missing_aids())

    def test_auth_expired_notifies_once_and_keeps_public_running(self) -> None:
        store = StateStore(":memory:")
        self.addCleanup(store.close)
        store.mark_initialized()

        pub_act = {"AId": 300, "AName": "Sự kiện công khai", "Publish": 1, "AStatus": 1}

        client = MagicMock()
        client.has_auth = True
        client.has_bknexus_auth = False
        client.user_name = "20231234"
        client.token_code = "expired_token"
        client.check_auth_valid.return_value = (False, RESP_CODE_AUTH_EXPIRED, "Phiên đăng nhập đã hết hạn")
        client.fetch_all_publish_activities.return_value = [pub_act]
        client.fetch_activity_detail.return_value = (0, "OK", pub_act)
        client.fetch_all_scholarships.return_value = []
        client.fetch_all_recruitments.return_value = []

        notifier = MagicMock()
        notifier.send_thumbnail = False
        notifier.send_embed.return_value = True

        bot = CTSVBot(self._make_config(True), client=client, notifier=notifier, store=store)

        # Cycle 1: sends 1 auth-expired warning (without mention) + 1 public activity = 2 embeds
        s1 = bot.run_cycle()
        self.assertEqual(s1["new_activities"], 1)
        self.assertEqual(notifier.send_embed.call_count, 2)
        self.assertIs(notifier.send_embed.call_args_list[0].kwargs.get("include_mention"), False)

        # Cycle 2 with same expired token: does NOT spam auth-expired warning again!
        s2 = bot.run_cycle()
        self.assertEqual(s2["new_activities"], 0)
        self.assertEqual(notifier.send_embed.call_count, 2)


class TestTicketEvents(unittest.TestCase):
    def test_fingerprint_ignores_seat_churn_and_catches_open_state(self) -> None:
        ev_old = {
            "Id": 55,
            "Title": "Đêm nhạc Bách Khoa",
            "State": "UPCOMING",
            "StateText": "Sắp mở",
            "StartTime": "2026-12-20 19:00:00",
            "EndTime": "2026-12-20 22:00:00",
            "CloseTime": "2026-12-19 23:59:00",
            "Location": "Hội trường C2",
            "Capacity": 500,
            "Registered": 10,
            "Remaining": 490,
            "GroupName": "Văn nghệ",
        }
        ev_seats_only = dict(ev_old, Registered=120, Remaining=380)
        self.assertEqual(ticket_event_fingerprint(ev_old), ticket_event_fingerprint(ev_seats_only))

        ev_opened = dict(ev_old, State="OPEN", StateText="Đang mở")
        self.assertNotEqual(ticket_event_fingerprint(ev_old), ticket_event_fingerprint(ev_opened))
        diffs = diff_ticket_event(ev_old, ev_opened)
        self.assertEqual(diffs[0][0], "Trạng thái đặt vé")

    def test_build_ticket_event_embed(self) -> None:
        ev = {
            "Id": 77,
            "Title": "Hội thảo AI 2026",
            "Content": "<p>Chi tiết tại https://hust.edu.vn/ai</p>",
            "State": "OPEN",
            "StateText": "Đang mở",
            "StartTime": "2026-12-22 08:00:00",
            "EndTime": "2026-12-22 11:30:00",
            "CloseTime": "2026-12-21 17:00:00",
            "Location": "C2",
            "Capacity": 0,
            "Registered": 42,
            "Remaining": 0,
            "AllowCancel": True,
        }
        embed = build_ticket_event_embed(ev)
        self.assertIn("77", embed["title"])
        self.assertEqual(embed["url"], "https://ctsv.hust.edu.vn/dat-ve")
        self.assertLessEqual(embed_char_count(embed), 5600)
        seat_fields = [f["value"] for f in embed["fields"] if f["name"] == "💺 Số chỗ"]
        self.assertIn("không giới hạn", seat_fields[0])

    def test_client_auto_refreshes_bknexus_token_on_401(self) -> None:
        mock_session = MagicMock()
        r_401 = MagicMock(status_code=200)
        r_401.json.return_value = {"RespCode": 401, "RespText": "Phiên đăng nhập không hợp lệ"}

        r_refresh = MagicMock(status_code=200)
        r_refresh.json.return_value = {"RespCode": 0, "Token": "fresh_bknexus_tok"}

        r_ok = MagicMock(status_code=200)
        r_ok.json.return_value = {"RespCode": 0, "RespText": "OK", "Events": [{"Id": 1, "Title": "SK 1"}]}

        mock_session.post.side_effect = [r_401, r_refresh, r_ok]
        client = CTSVClient(
            user_name="20231234",
            token_bknexus="expired_tok",
            sso_bearer_token="sso_id_tok",
            session=mock_session,
        )
        code, _, events = client.fetch_ticket_events()
        self.assertEqual(code, 0)
        self.assertEqual(len(events), 1)
        self.assertEqual(client.token_bknexus, "fresh_bknexus_tok")
        self.assertEqual(mock_session.post.call_count, 3)

    def test_bot_ticket_events_seed_new_update_and_single_401_warning(self) -> None:
        store = StateStore(":memory:")
        self.addCleanup(store.close)
        store.mark_initialized()  # Simulate existing DB from before /dat-ve was added

        cfg = {
            "discord": {"webhook_url": "https://discord.com/api/webhooks/1/2", "request_delay_seconds": 0.0},
            "ctsv_auth": {"enabled": False, "user_name": "20231234", "token_bknexus": "tok_bk"},
            "feeds": {
                "activities": False,
                "scholarships": False,
                "recruitments": False,
                "ticket_events": True,
                "notify_ticket_event_updates": True,
            },
            "polling": {"page_size": 1000},
        }
        client = MagicMock()
        client.has_auth = False
        client.has_bknexus_auth = True
        client.user_name = "20231234"
        client.token_bknexus = "tok_bk"
        client.sso_bearer_token = ""

        notifier = MagicMock()
        notifier.send_thumbnail = False
        notifier.send_embed.return_value = True

        bot = CTSVBot(cfg, client=client, notifier=notifier, store=store)

        ev1 = {
            "Id": 10,
            "Title": "SK cũ",
            "State": "UPCOMING",
            "StateText": "Sắp mở",
            "Capacity": 100,
            "Registered": 0,
            "Remaining": 100,
            "MyTicket": {"TicketCode": "SECRET-QR-001", "Phone": "0912345678", "SeatNo": 5},
            "BlockedBy": 9,
            "BlockedText": "Đã chọn buổi khác",
        }
        client.fetch_ticket_events.return_value = (0, "OK", [ev1])

        # First /dat-ve run seeds silently and MUST strip personal MyTicket / BlockedBy fields
        s1 = bot.run_cycle()
        self.assertEqual(s1["new_ticket_events"], 0)
        self.assertEqual(notifier.send_embed.call_count, 0)
        self.assertEqual(store.get_meta("ticket_events_initialized"), "1")
        saved_ev1 = store.get_item("ticket_event", 10)["data"]
        self.assertNotIn("MyTicket", saved_ev1)
        self.assertNotIn("BlockedBy", saved_ev1)
        self.assertNotIn("BlockedText", saved_ev1)

        # Second run: new event #11 + event #10 transitions UPCOMING -> OPEN
        ev1_open = dict(ev1, State="OPEN", StateText="Đang mở")
        ev2 = {"Id": 11, "Title": "SK mới", "State": "OPEN", "StateText": "Đang mở", "Capacity": 200, "Registered": 5, "Remaining": 195}
        client.fetch_ticket_events.return_value = (0, "OK", [ev1_open, ev2])

        s2 = bot.run_cycle()
        self.assertEqual(s2["new_ticket_events"], 1)
        self.assertEqual(s2["updated_ticket_events"], 1)
        self.assertEqual(notifier.send_embed.call_count, 2)

        # Third & fourth run: 401 unauthorized -> notifies warning ONCE only (without @everyone)
        client.fetch_ticket_events.return_value = (RESP_CODE_BKNEXUS_UNAUTHORIZED, "Hết hạn", [])
        bot.run_cycle()
        self.assertEqual(notifier.send_embed.call_count, 3)
        self.assertIs(notifier.send_embed.call_args_list[-1].kwargs.get("include_mention"), False)
        bot.run_cycle()
        self.assertEqual(notifier.send_embed.call_count, 3)


class TestPollingLoop(unittest.TestCase):
    def test_timed_polling_window_runs_multiple_cycles_and_survives_transient_error(self) -> None:
        now = [0.0]

        def fake_clock() -> float:
            return now[0]

        def fake_sleep(sec: float) -> None:
            now[0] += sec

        fake_bot = MagicMock()
        fake_bot.run_cycle.side_effect = [
            {"new_activities": 1, "errors": 0},
            {"new_activities": 0, "errors": 1},  # transient blip
            {"new_ticket_events": 1, "errors": 0},
        ]

        # 150s window, 60s interval -> runs at t=0, t=60, t=120, then remaining=30s -> wait?
        # Let each cycle consume 5s via side_effect wrapper so remaining drops below 10 after cycle 3
        call_idx = [0]
        results = [
            {"new_activities": 1, "errors": 0},
            {"new_activities": 0, "errors": 1},
            {"new_ticket_events": 1, "errors": 0},
        ]

        def cycle_side_effect(dry_run: bool = False, seed_only: bool = False):
            now[0] += 10.0
            res = results[call_idx[0]]
            call_idx[0] += 1
            return res

        fake_bot.run_cycle.side_effect = cycle_side_effect

        totals = run_polling_loop(
            fake_bot,
            interval_seconds=60,
            max_duration_seconds=155.0,
            sleep_fn=fake_sleep,
            clock_fn=fake_clock,
        )
        # t=0->10 (sleep 60->70), t=70->80 (sleep 60->140), t=140->150 (remaining=5 < 10 -> exit!)
        self.assertEqual(totals["cycles"], 3)
        self.assertEqual(totals["successful_cycles"], 2)
        self.assertEqual(totals["errors"], 1)
        self.assertEqual(totals["new_activities"], 1)
        self.assertEqual(totals["new_ticket_events"], 1)


class TestTokenRefresher(unittest.TestCase):
    def test_encrypt_github_secret_round_trip(self) -> None:
        import base64
        from nacl import encoding, public

        priv = public.PrivateKey.generate()
        pub_b64 = priv.public_key.encode(encoding.Base64Encoder()).decode("utf-8")
        cipher_b64 = encrypt_github_secret(pub_b64, "my_bknexus_secret_123")
        decrypted = public.SealedBox(priv).decrypt(base64.b64decode(cipher_b64)).decode("utf-8")
        self.assertEqual(decrypted, "my_bknexus_secret_123")

    def test_update_github_secrets_skips_empty_and_puts_encrypted(self) -> None:
        from nacl import encoding, public

        priv = public.PrivateKey.generate()
        pub_b64 = priv.public_key.encode(encoding.Base64Encoder()).decode("utf-8")

        mock_session = MagicMock()
        r_key = MagicMock(status_code=200)
        r_key.json.return_value = {"key_id": "key_42", "key": pub_b64}
        r_put = MagicMock(status_code=204)
        mock_session.get.return_value = r_key
        mock_session.put.return_value = r_put

        updated = update_github_secrets(
            "owner/repo",
            "pat_123",
            {
                "CTSV_USER_NAME": "20230001",
                "CTSV_BKNEXUS_TOKEN": "tok_abc",
                "CTSV_TOKEN_CODE": "",
            },
            session=mock_session,
        )
        self.assertEqual(updated, ["CTSV_USER_NAME", "CTSV_BKNEXUS_TOKEN"])
        self.assertEqual(mock_session.put.call_count, 2)

    def test_update_local_config_tokens_preserves_webhook(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.json"
            cfg_file.write_text(
                json.dumps({
                    "discord": {"webhook_url": "https://discord.com/api/webhooks/1/keep"},
                    "ctsv_auth": {"enabled": False, "user_name": "", "token_bknexus": "old"},
                }),
                encoding="utf-8",
            )
            changed = update_local_config_tokens(
                cfg_file,
                {"user_name": "20230001", "token_bknexus": "fresh_tok", "sso_bearer_token": "sso_1"},
            )
            self.assertTrue(changed)
            saved = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["discord"]["webhook_url"], "https://discord.com/api/webhooks/1/keep")
            self.assertEqual(saved["ctsv_auth"]["user_name"], "20230001")
            self.assertEqual(saved["ctsv_auth"]["token_bknexus"], "fresh_tok")
            self.assertEqual(saved["ctsv_auth"]["sso_bearer_token"], "sso_1")

    def test_submit_adfs_login_if_present(self) -> None:
        fake_user = MagicMock()
        fake_user.is_visible.return_value = True
        fake_pass = MagicMock()
        # Two-step ADFS: password hidden before #nextButton click, visible after!
        fake_pass.is_visible.side_effect = [False, True]
        fake_next = MagicMock()
        fake_next.is_visible.return_value = True
        fake_btn = MagicMock()

        def locator_side_effect(sel: str):
            m = MagicMock()
            if sel == "#userNameInput":
                m.first = fake_user
            elif sel == "#passwordInput":
                m.first = fake_pass
            elif sel == "#nextButton":
                m.first = fake_next
            else:
                m.first = fake_btn
            return m

        fake_page = MagicMock()
        fake_page.url = "https://asso.hust.edu.vn/adfs/oauth2/authorize?client_id=test"
        fake_page.locator.side_effect = locator_side_effect

        # Empty password -> does nothing
        self.assertFalse(submit_adfs_login_if_present(fake_page, "sv@sis.hust.edu.vn", ""))
        # Non-ADFS URL -> does nothing
        fake_page.url = "https://ctsv.hust.edu.vn/dat-ve"
        self.assertFalse(submit_adfs_login_if_present(fake_page, "sv@sis.hust.edu.vn", "pw"))
        # ADFS URL + valid credentials -> fills email, clicks #nextButton, waits, fills password, clicks #submitButton
        fake_page.url = "https://asso.hust.edu.vn/adfs/oauth2/authorize?client_id=test"
        self.assertTrue(submit_adfs_login_if_present(fake_page, "sv@sis.hust.edu.vn", "secret_pw"))
        fake_user.fill.assert_called_once_with("sv@sis.hust.edu.vn", timeout=3000)
        fake_next.click.assert_called_once_with(timeout=3000)
        fake_pass.wait_for.assert_called_once_with(state="visible", timeout=5000)
        fake_pass.fill.assert_called_once_with("secret_pw", timeout=3000)
        fake_btn.click.assert_called_once_with(timeout=3000)


if __name__ == "__main__":
    unittest.main()
