import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

import db
from blueprints.auth import auth_bp
from blueprints import dashboard
from caption_assistant import CaptionAssistantError, generate_caption
from config import Config


class DashboardFeatureTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        self.original_api_key = Config.OPENAI_API_KEY
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        db.init_db()
        db.save_account(
            ig_user_id="test-account",
            username="test",
            access_token="test-token",
            token_expires_at="2099-01-01T00:00:00+00:00",
        )
        self.app = Flask(
            __name__,
            template_folder=str(Path(__file__).resolve().parents[1] / "templates"),
        )
        self.app.secret_key = "test-secret"
        self.app.register_blueprint(auth_bp)
        self.app.register_blueprint(dashboard.dashboard_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        Config.OPENAI_API_KEY = self.original_api_key
        self.temp_dir.cleanup()

    def test_published_transition_records_analytics_timestamp(self):
        account = db.get_active_account()
        post_id = db.create_scheduled_post(
            account["id"],
            "Test caption",
            "https://example.com/image.jpg",
            "IMAGE",
            "2026-01-01T12:00:00+00:00",
        )

        self.assertTrue(db.update_post_status(post_id, "published"))
        post = db.get_post(post_id)
        analytics = db.get_publishing_analytics()

        self.assertEqual(post["status"], "published")
        self.assertIsNotNone(post["published_at"])
        self.assertEqual(analytics["published_total"], 1)
        self.assertEqual(analytics["published_last_30_days"], 1)
        self.assertEqual(analytics["published_history"], [post["published_at"]])

    def test_dashboard_renders_analytics_and_caption_assistant(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Publishing insights", response.data)
        self.assertIn(b"AI caption assistant", response.data)
        self.assertIn(b"Best-time estimate", response.data)

    def test_account_switch_changes_active_dashboard_scope(self):
        first_account = db.get_active_account()
        second_account_id = db.save_account(
            ig_user_id="second-account",
            username="second",
            access_token="second-token",
            token_expires_at="2099-01-01T00:00:00+00:00",
        )
        db.create_scheduled_post(
            first_account["id"],
            "First account post",
            "https://example.com/first.jpg",
            "IMAGE",
            "2026-01-01T12:00:00+00:00",
        )
        db.create_scheduled_post(
            second_account_id,
            "Second account post",
            "https://example.com/second.jpg",
            "IMAGE",
            "2026-01-02T12:00:00+00:00",
        )

        response = self.client.post(
            "/accounts/active", data={"account_id": str(first_account["id"])}
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.get_active_account()["id"], first_account["id"])
        posts, total = db.get_posts_page(account_id=first_account["id"])
        self.assertEqual(total, 1)
        self.assertEqual(posts[0]["caption"], "First account post")

    def test_account_switch_rejects_unknown_account(self):
        response = self.client.post("/accounts/active", data={"account_id": "999"})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.get_active_account()["username"], "test")

    def test_saving_draft_preserves_incomplete_composer_details(self):
        response = self.client.post(
            "/drafts/save",
            data={
                "caption": "A work in progress",
                "media_url": "",
                "media_type": "REELS",
                "scheduled_time": "2026-12-01T10:30",
                "recurrence_type": "daily_30",
            },
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Editing a saved draft in the composer.", response.data)
        self.assertIn(b"A work in progress", response.data)
        drafts = db.get_post_drafts(db.get_active_account()["id"])
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["media_url"], "")
        self.assertEqual(drafts[0]["media_type"], "REELS")
        self.assertEqual(drafts[0]["recurrence_type"], "daily_30")

    def test_draft_records_are_scoped_to_the_selected_account(self):
        first_account = db.get_active_account()
        draft_id = db.save_post_draft(
            first_account["id"], "Private draft", "", "IMAGE", "", "once"
        )
        second_account_id = db.save_account(
            "second-account",
            "second",
            "second-token",
            "2099-01-01T00:00:00+00:00",
        )

        self.assertIsNone(db.get_post_draft(draft_id, second_account_id))
        self.assertEqual(db.get_post_drafts(second_account_id), [])

    def test_saving_an_open_draft_updates_it_instead_of_duplicating(self):
        account_id = db.get_active_account()["id"]
        draft_id = db.save_post_draft(
            account_id, "Before edit", "", "IMAGE", "", "once"
        )

        response = self.client.post(
            "/drafts/save",
            data={
                "loaded_draft_id": str(draft_id),
                "caption": "After edit",
                "media_url": "https://example.com/image.jpg",
                "media_type": "IMAGE",
                "scheduled_time": "",
                "recurrence_type": "once",
            },
            follow_redirects=True,
        )

        drafts = db.get_post_drafts(account_id)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Draft updated.", response.data)
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["caption"], "After edit")

    def test_scheduling_an_open_draft_removes_it_from_drafts(self):
        account_id = db.get_active_account()["id"]
        draft_id = db.save_post_draft(
            account_id, "Ready to go", "https://example.com/image.jpg",
            "IMAGE", "2099-12-01T10:30", "once",
        )

        response = self.client.post(
            "/schedule",
            data={
                "loaded_draft_id": str(draft_id),
                "caption": "Ready to go",
                "media_url": "https://example.com/image.jpg",
                "media_type": "IMAGE",
                "scheduled_time": "2099-12-01T10:30",
                "recurrence_type": "once",
            },
            follow_redirects=True,
        )

        posts, total = db.get_posts_page(account_id=account_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(total, 1)
        self.assertEqual(posts[0]["caption"], "Ready to go")
        self.assertEqual(db.get_post_drafts(account_id), [])

    def test_caption_template_can_be_saved_and_loaded_into_composer(self):
        response = self.client.post(
            "/templates/save",
            data={
                "template_name": "Product launch",
                "caption": "A little something new ✨",
                "media_type": "REELS",
            },
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Caption template loaded.", response.data)
        self.assertIn(b"A little something new", response.data)
        self.assertIn(b"Product launch", response.data)
        templates = db.get_caption_templates(db.get_active_account()["id"])
        self.assertEqual(len(templates), 1)
        self.assertEqual(templates[0]["media_type"], "REELS")

    def test_duplicate_caption_template_name_is_rejected(self):
        account_id = db.get_active_account()["id"]
        db.save_caption_template(account_id, "Launch", "First caption", "IMAGE")

        response = self.client.post(
            "/templates/save",
            data={
                "template_name": "Launch",
                "caption": "Second caption",
                "media_type": "IMAGE",
            },
            follow_redirects=True,
        )

        self.assertIn(b"A template with that name already exists", response.data)
        self.assertEqual(len(db.get_caption_templates(account_id)), 1)

    def test_caption_templates_are_scoped_to_account(self):
        first_account_id = db.get_active_account()["id"]
        template_id = db.save_caption_template(
            first_account_id, "Welcome", "Hello there", "IMAGE"
        )
        second_account_id = db.save_account(
            "second-account",
            "second",
            "second-token",
            "2099-01-01T00:00:00+00:00",
        )

        self.assertIsNone(db.get_caption_template(template_id, second_account_id))
        self.assertEqual(db.get_caption_templates(second_account_id), [])

    def test_disconnect_preserves_history_and_removes_local_token(self):
        account = db.get_active_account()
        response = self.client.post(
            f"/accounts/{account['id']}/disconnect", follow_redirects=True
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(db.get_active_account())
        self.assertEqual(db.get_all_accounts(), [])
        conn = db.get_connection()
        row = conn.execute(
            "SELECT access_token, is_connected FROM accounts WHERE id=?",
            (account["id"],),
        ).fetchone()
        conn.close()
        self.assertEqual(row["access_token"], "")
        self.assertEqual(row["is_connected"], 0)

    def test_disconnect_is_blocked_while_posts_are_queued(self):
        account = db.get_active_account()
        db.create_scheduled_post(
            account["id"],
            "Queued post",
            "https://example.com/queued.jpg",
            "IMAGE",
            "2099-01-01T12:00:00+00:00",
        )

        response = self.client.post(
            f"/accounts/{account['id']}/disconnect", follow_redirects=True
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(db.get_active_account()["id"], account["id"])
        self.assertEqual(db.get_active_account()["access_token"], "test-token")
        self.assertIn(b"Cancel or remove the 1 queued or publishing post", response.data)

    def test_caption_endpoint_requires_configured_provider(self):
        Config.OPENAI_API_KEY = None

        response = self.client.post(
            "/caption-assist",
            json={"action": "generate", "brief": "A new collection"},
        )

        self.assertEqual(response.status_code, 503)
        self.assertIn("OPENAI_API_KEY", response.get_json()["error"])

    def test_caption_endpoint_validates_generation_brief(self):
        Config.OPENAI_API_KEY = "test-key"

        response = self.client.post(
            "/caption-assist",
            json={"action": "generate", "brief": "  "},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Describe what the post is about", response.get_json()["error"])

    @patch.object(dashboard, "generate_caption", return_value="A fresh caption ✨")
    def test_caption_endpoint_returns_generated_text(self, mock_generate):
        Config.OPENAI_API_KEY = "test-key"

        response = self.client.post(
            "/caption-assist",
            json={
                "action": "generate",
                "tone": "playful",
                "media_type": "IMAGE",
                "brief": "A new collection",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"caption": "A fresh caption ✨"})
        mock_generate.assert_called_once()

    @patch("caption_assistant.requests.post")
    def test_caption_service_parses_openai_response(self, mock_post):
        mock_post.return_value = Mock(
            status_code=200,
            json=lambda: {
                "choices": [{"message": {"content": "  A thoughtful caption.  "}}]
            },
        )

        caption = generate_caption(
            api_key="test-key",
            model="gpt-4.1-mini",
            action="generate",
            tone="warm",
            media_type="IMAGE",
            brief="An afternoon in the studio",
            existing_caption="",
        )

        self.assertEqual(caption, "A thoughtful caption.")
        self.assertEqual(
            mock_post.call_args.kwargs["headers"]["Authorization"],
            "Bearer test-key",
        )

    @patch("caption_assistant.requests.post")
    def test_caption_service_reports_provider_errors(self, mock_post):
        mock_post.return_value = Mock(status_code=401)

        with self.assertRaisesRegex(CaptionAssistantError, "HTTP 401"):
            generate_caption(
                api_key="bad-key",
                model="gpt-4.1-mini",
                action="generate",
                tone="warm",
                media_type="IMAGE",
                brief="An afternoon in the studio",
                existing_caption="",
            )


if __name__ == "__main__":
    unittest.main()
