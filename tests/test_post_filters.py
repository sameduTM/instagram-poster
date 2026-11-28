import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask

import db
from blueprints.auth import auth_bp
from blueprints.dashboard import dashboard_bp
from config import Config


class PostFilterTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        self.original_whatsapp_url = Config.WHATSAPP_AUTO_POSTER_URL
        Config.WHATSAPP_AUTO_POSTER_URL = None
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        db.init_db()
        db.save_account(
            ig_user_id="test-account",
            username="test",
            access_token="token",
            token_expires_at="2099-01-01T00:00:00+00:00",
        )
        self.account = db.get_active_account()
        self.app = Flask(
            __name__,
            template_folder=str(Path(__file__).resolve().parents[1] / "templates"),
        )
        self.app.secret_key = "test-secret"
        self.app.register_blueprint(auth_bp)
        self.app.register_blueprint(dashboard_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        Config.WHATSAPP_AUTO_POSTER_URL = self.original_whatsapp_url
        self.temp_dir.cleanup()

    def create_post(self, status="pending"):
        post_id = db.create_scheduled_post(
            account_id=self.account["id"],
            caption=f"{status} caption",
            media_url="https://example.com/image.jpg",
            media_type="IMAGE",
            scheduled_time="2099-01-01T00:00:00+00:00",
        )
        if status != "pending":
            db.update_post_status(post_id, status)
        return post_id

    def test_dashboard_filters_by_status_and_shows_counts(self):
        db.set_setting("auto_delete_failed_posts", "false")
        self.create_post("pending")
        failed_id = self.create_post("failed")

        response = self.client.get("/?status=failed")

        self.assertEqual(response.status_code, 200)
        self.assertIn(f"#{failed_id}".encode(), response.data)
        self.assertIn(b"Failed <span>", response.data)
        self.assertEqual(response.data.count(b'class="post-caption"'), 1)

    def test_dashboard_shows_upcoming_timeline_and_post_previews(self):
        self.create_post("pending")

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Coming up", response.data)
        self.assertIn(b"post-thumbnail", response.data)
        self.assertIn(b"Schedule post", response.data)

    def test_whatsapp_shortcut_is_inactive_until_destination_is_configured(self):
        response = self.client.get("/")

        self.assertIn(b'aria-disabled="true"', response.data)
        self.assertIn(b"WHATSAPP_AUTO_POSTER_URL", response.data)

    def test_whatsapp_shortcut_uses_configured_destination_safely(self):
        Config.WHATSAPP_AUTO_POSTER_URL = "https://wa.example.test/dashboard"

        response = self.client.get("/")

        self.assertIn(b'href="https://wa.example.test/dashboard"', response.data)
        self.assertIn(b'target="_blank" rel="noopener noreferrer"', response.data)

    def test_upcoming_posts_are_ordered_by_next_schedule(self):
        later_id = db.create_scheduled_post(
            account_id=self.account["id"],
            caption="Later post",
            media_url="https://example.com/later.jpg",
            media_type="IMAGE",
            scheduled_time="2099-01-03T00:00:00+00:00",
        )
        earlier_id = db.create_scheduled_post(
            account_id=self.account["id"],
            caption="Earlier post",
            media_url="https://example.com/earlier.jpg",
            media_type="IMAGE",
            scheduled_time="2099-01-02T00:00:00+00:00",
        )

        posts = db.get_upcoming_posts(limit=2)

        self.assertEqual([post["id"] for post in posts], [earlier_id, later_id])

    def test_calendar_api_returns_only_posts_in_requested_range(self):
        in_range_id = self.create_post("pending")
        outside_id = db.create_scheduled_post(
            account_id=self.account["id"],
            caption="Outside range",
            media_url="https://example.com/outside.jpg",
            media_type="IMAGE",
            scheduled_time="2099-02-01T00:00:00+00:00",
        )

        response = self.client.get(
            "/calendar/posts?start=2099-01-01T00:00:00Z&end=2099-01-02T00:00:00Z"
        )

        self.assertEqual(response.status_code, 200)
        posts = response.get_json()["posts"]
        self.assertEqual([post["id"] for post in posts], [in_range_id])
        self.assertIn("edit_url", posts[0])
        self.assertNotIn("access_token", posts[0])
        self.assertNotIn(outside_id, [post["id"] for post in posts])

    def test_calendar_api_rejects_invalid_ranges(self):
        response = self.client.get(
            "/calendar/posts?start=2099-01-01T00:00:00Z&end=2099-03-01T00:00:00Z"
        )

        self.assertEqual(response.status_code, 400)

    def test_pending_post_can_be_edited_and_rescheduled(self):
        post_id = db.create_scheduled_post(
            account_id=self.account["id"],
            caption="Original",
            media_url="https://example.com/original.jpg",
            media_type="IMAGE",
            scheduled_time="2099-01-01T00:00:00+00:00",
            recurrence_type="daily_30",
        )

        response = self.client.post(
            f"/posts/{post_id}/edit",
            data={
                "caption": "Updated caption",
                "media_url": "https://example.com/updated.jpg",
                "media_type": "REELS",
                "scheduled_time": "2099-01-02T12:30",
            },
        )

        post = db.get_post(post_id)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(post["caption"], "Updated caption")
        self.assertEqual(post["media_url"], "https://example.com/updated.jpg")
        self.assertEqual(post["media_type"], "REELS")
        expected_schedule = datetime.fromisoformat(
            "2099-01-02T12:30"
        ).astimezone(timezone.utc).isoformat()
        self.assertEqual(post["scheduled_time"], expected_schedule)
        self.assertEqual(post["recurrence_type"], "daily_30")

    def test_non_pending_post_cannot_be_edited(self):
        post_id = self.create_post("published")

        response = self.client.post(
            f"/posts/{post_id}/edit",
            data={
                "caption": "Changed",
                "media_url": "https://example.com/new.jpg",
                "media_type": "IMAGE",
                "scheduled_time": "2099-01-02T12:30",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.get_post(post_id)["caption"], "published caption")

    def test_failed_posts_are_deleted_immediately_by_default(self):
        post_id = self.create_post()

        db.update_post_status(post_id, "failed", error_message="publish failed")

        self.assertIsNone(db.get_post(post_id))
        self.assertEqual(db.get_setting("auto_delete_failed_posts"), "true")

    def test_failed_posts_can_be_kept_and_manually_deleted(self):
        db.set_setting("auto_delete_failed_posts", "false")
        post_id = self.create_post()
        db.update_post_status(post_id, "failed", error_message="publish failed")

        response = self.client.get("/?status=failed")
        self.assertIn(f"#{post_id}".encode(), response.data)

        delete_response = self.client.post(f"/posts/{post_id}/delete")
        self.assertEqual(delete_response.status_code, 302)
        self.assertIsNone(db.get_post(post_id))

    def test_enabling_cleanup_removes_retained_failures(self):
        db.set_setting("auto_delete_failed_posts", "false")
        post_id = self.create_post()
        db.update_post_status(post_id, "failed", error_message="publish failed")

        response = self.client.post(
            "/settings/failed-post-cleanup",
            data={"auto_delete_failed": "on", "status": "failed"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.get_post(post_id))
        self.assertEqual(db.get_setting("auto_delete_failed_posts"), "true")

    def test_bulk_delete_removes_only_failed_posts(self):
        db.set_setting("auto_delete_failed_posts", "false")
        failed_id = self.create_post()
        pending_id = self.create_post()
        db.update_post_status(failed_id, "failed", error_message="publish failed")

        response = self.client.post("/posts/failed/delete")

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.get_post(failed_id))
        self.assertIsNotNone(db.get_post(pending_id))

    def test_selected_delete_removes_pending_and_failed_only(self):
        db.set_setting("auto_delete_failed_posts", "false")
        pending_id = self.create_post("pending")
        failed_id = self.create_post("failed")
        published_id = self.create_post("published")
        processing_id = self.create_post("processing")
        canceled_id = self.create_post("canceled")

        response = self.client.post(
            "/posts/delete-selected",
            data={
                "status": "all",
                "post_ids": [
                    str(pending_id),
                    str(failed_id),
                    str(published_id),
                    str(processing_id),
                    str(canceled_id),
                ],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.get_post(pending_id))
        self.assertIsNone(db.get_post(failed_id))
        self.assertIsNotNone(db.get_post(published_id))
        self.assertIsNotNone(db.get_post(processing_id))
        self.assertIsNotNone(db.get_post(canceled_id))

    def test_selected_delete_requires_valid_ids(self):
        response = self.client.post(
            "/posts/delete-selected",
            data={"status": "pending", "post_ids": ["not-an-id"]},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.get_post_status_counts()["pending"], 0)


if __name__ == "__main__":
    unittest.main()
