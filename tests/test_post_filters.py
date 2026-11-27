import os
import tempfile
import unittest
from pathlib import Path

from flask import Flask

import db
from blueprints.dashboard import dashboard_bp


class PostFilterTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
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
        self.app.register_blueprint(dashboard_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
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
        self.assertNotIn(b"pending caption", response.data)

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


if __name__ == "__main__":
    unittest.main()
