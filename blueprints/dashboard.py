"""
Human-friendly UI: connect account, upload media, schedule posts, see status.
Everything here also has a JSON equivalent in blueprints/api.py for scripting.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from werkzeug.utils import secure_filename
from flask import Blueprint, jsonify, render_template, request, redirect, url_for, flash

import db
from config import Config
from instagram_api import InstagramAPI, InstagramAPIError
from caption_assistant import CaptionAssistantError, generate_caption

dashboard_bp = Blueprint("dashboard", __name__)
api = InstagramAPI()

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "mp4", "mov"}


def _allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def _add_schedule_labels(post):
    scheduled = datetime.fromisoformat(post["scheduled_time"].replace("Z", "+00:00"))
    scheduled = scheduled.astimezone()
    post["scheduled_date_label"] = scheduled.strftime("%b %-d, %Y")
    post["scheduled_time_label"] = scheduled.strftime("%-I:%M %p")
    post["scheduled_local_value"] = scheduled.strftime("%Y-%m-%dT%H:%M")
    return post


def _calendar_range():
    start = datetime.fromisoformat(request.args.get("start", "").replace("Z", "+00:00"))
    end = datetime.fromisoformat(request.args.get("end", "").replace("Z", "+00:00"))
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("Calendar range must include a timezone.")
    start_utc = start.astimezone(timezone.utc)
    end_utc = end.astimezone(timezone.utc)
    if end_utc <= start_utc or end_utc - start_utc > timedelta(days=45):
        raise ValueError("Calendar range must be a positive range of 45 days or less.")
    return start_utc.isoformat(), end_utc.isoformat()


@dashboard_bp.route("/calendar/posts")
def calendar_posts():
    try:
        start_time, end_time = _calendar_range()
    except (TypeError, ValueError):
        return jsonify({"error": "A valid calendar date range is required."}), 400
    account = db.get_active_account()
    if not account:
        return jsonify({"posts": []})
    posts = db.get_calendar_posts(start_time, end_time, account_id=account["id"])
    for post in posts:
        post["edit_url"] = url_for("dashboard.edit_post", post_id=post["id"])
    return jsonify({"posts": posts})


@dashboard_bp.route("/")
def index():
    account = db.get_active_account()
    draft = None
    template = None
    if account:
        draft_id = request.args.get("draft_id")
        template_id = request.args.get("template_id")
        requested_draft = bool(draft_id)
        requested_template = bool(template_id)
        try:
            draft = db.get_post_draft(int(draft_id), account["id"]) if draft_id else None
            template = (
                db.get_caption_template(int(template_id), account["id"])
                if template_id and not draft
                else None
            )
        except (TypeError, ValueError):
            flash("That saved item could not be loaded.", "error")
            requested_draft = False
            requested_template = False
        if requested_draft and not draft:
            flash("That draft is not available for the selected account.", "error")
        elif requested_template and not template and not draft:
            flash("That caption template is not available for the selected account.", "error")

    account_choices = [
        {"id": item["id"], "username": item["username"]}
        for item in db.get_all_accounts()
    ]
    try:
        page = max(1, int(request.args.get("page", 1)))
        per_page = min(50, max(1, int(request.args.get("per_page", 10))))
    except (TypeError, ValueError):
        page, per_page = 1, 10

    status_filter = request.args.get("status", "all")
    if status_filter not in ("all", "pending", "failed", "published", "processing", "canceled"):
        status_filter = "all"
    selected_status = None if status_filter == "all" else status_filter

    account_id = account["id"] if account else None
    posts, matching_posts = db.get_posts_page(
        page, per_page, selected_status, account_id=account_id
    )
    total_pages = max(1, (matching_posts + per_page - 1) // per_page)
    if page > total_pages:
        page = total_pages
        posts, matching_posts = db.get_posts_page(
            page, per_page, selected_status, account_id=account_id
        )

    status_counts = db.get_post_status_counts(account_id=account_id)
    posts = [_add_schedule_labels(post) for post in posts]
    upcoming_posts = [
        _add_schedule_labels(post)
        for post in db.get_upcoming_posts(limit=4, account_id=account_id)
    ]

    return render_template(
        "index.html",
        account=account,
        account_choices=account_choices,
        drafts=db.get_post_drafts(account["id"]) if account else [],
        caption_templates=db.get_caption_templates(account["id"]) if account else [],
        composer_values=draft or template or {},
        composer_source="draft" if draft else "template" if template else "",
        posts=posts,
        upcoming_posts=upcoming_posts,
        whatsapp_auto_poster_url=Config.WHATSAPP_AUTO_POSTER_URL,
        status_filter=status_filter,
        status_counts=status_counts,
        auto_delete_failed=db.get_setting("auto_delete_failed_posts", "true") == "true",
        page=page,
        per_page=per_page,
        total_posts=sum(status_counts.values()),
        matching_posts=matching_posts,
        total_pages=total_pages,
        analytics=db.get_publishing_analytics(account_id=account_id) if account else None,
        caption_ai_configured=bool(Config.OPENAI_API_KEY),
    )


@dashboard_bp.route("/accounts/active", methods=["POST"])
def switch_account():
    try:
        account_id = int(request.form.get("account_id", ""))
    except (TypeError, ValueError):
        flash("Choose a valid connected account.", "error")
        return redirect(url_for("dashboard.index"))
    if not db.set_active_account(account_id):
        flash("That Instagram account is no longer connected.", "error")
        return redirect(url_for("dashboard.index"))
    flash("Active Instagram account switched.", "success")
    return redirect(url_for("dashboard.index"))


@dashboard_bp.route("/accounts/<int:account_id>/disconnect", methods=["POST"])
def disconnect_account(account_id):
    account = db.get_active_account()
    if not account or account["id"] != account_id:
        flash("Only the currently selected account can be disconnected here.", "error")
        return redirect(url_for("dashboard.index"))

    result, pending_count = db.disconnect_account(account_id)
    if result == "pending_posts":
        flash(
            f"Cancel or remove the {pending_count} queued or publishing post"
            f"{'' if pending_count == 1 else 's'} before disconnecting this account.",
            "error",
        )
    elif result == "disconnected":
        flash(
            "Instagram account disconnected. Its post history is kept locally.",
            "success",
        )
    else:
        flash("That Instagram account is no longer connected.", "error")
    return redirect(url_for("dashboard.index"))


@dashboard_bp.route("/drafts/save", methods=["POST"])
def save_draft():
    account = db.get_active_account()
    if not account:
        flash("Connect an Instagram account before saving a draft.", "error")
        return redirect(url_for("dashboard.index"))

    caption = request.form.get("caption", "").strip()
    media_url = request.form.get("media_url", "").strip()
    media_type = request.form.get("media_type", "IMAGE").strip()
    scheduled_time = request.form.get("scheduled_time", "").strip()
    recurrence_type = request.form.get("recurrence_type", "once").strip()
    if len(caption) > 2200:
        flash("Caption must be 2,200 characters or fewer.", "error")
        return redirect(url_for("dashboard.index", _anchor="create-post"))
    if media_type not in {"IMAGE", "VIDEO", "REELS", "STORIES_IMAGE", "STORIES_VIDEO"}:
        flash("Choose a supported post format before saving the draft.", "error")
        return redirect(url_for("dashboard.index", _anchor="create-post"))
    if recurrence_type not in ("once", "daily_30", "daily_forever", "weekend_forever"):
        flash("Choose a supported repeat option before saving the draft.", "error")
        return redirect(url_for("dashboard.index", _anchor="create-post"))
    if media_url:
        try:
            parsed_media_url = urlsplit(media_url)
        except ValueError:
            parsed_media_url = None
        if (
            parsed_media_url is None
            or parsed_media_url.scheme not in ("http", "https")
            or not parsed_media_url.hostname
            or parsed_media_url.username
            or parsed_media_url.password
        ):
            flash("Media URL must be a public HTTP or HTTPS URL.", "error")
            return redirect(url_for("dashboard.index", _anchor="create-post"))
    if scheduled_time:
        try:
            datetime.fromisoformat(scheduled_time)
        except ValueError:
            flash("Choose a valid date and time before saving the draft.", "error")
            return redirect(url_for("dashboard.index", _anchor="create-post"))

    raw_draft_id = request.form.get("loaded_draft_id", "").strip()
    if raw_draft_id:
        try:
            draft_id = int(raw_draft_id)
        except ValueError:
            flash("That draft could not be updated. Reload it and try again.", "error")
            return redirect(url_for("dashboard.index", _anchor="create-post"))
        if not db.update_post_draft(
            draft_id,
            account["id"],
            caption,
            media_url,
            media_type,
            scheduled_time,
            recurrence_type,
        ):
            flash("That draft is no longer available for the selected account.", "error")
            return redirect(url_for("dashboard.index", _anchor="create-post"))
        flash("Draft updated.", "success")
    else:
        draft_id = db.save_post_draft(
            account["id"], caption, media_url, media_type, scheduled_time, recurrence_type
        )
        flash("Draft saved. Pick it up whenever you're ready.", "success")
    return redirect(url_for("dashboard.index", draft_id=draft_id, _anchor="create-post"))


@dashboard_bp.route("/drafts/<int:draft_id>/load", methods=["POST"])
def load_draft(draft_id):
    account = db.get_active_account()
    if not account or not db.get_post_draft(draft_id, account["id"]):
        flash("That draft is not available for the selected account.", "error")
        return redirect(url_for("dashboard.index", _anchor="create-post"))
    return redirect(url_for("dashboard.index", draft_id=draft_id, _anchor="create-post"))


@dashboard_bp.route("/drafts/<int:draft_id>/delete", methods=["POST"])
def delete_draft(draft_id):
    account = db.get_active_account()
    if account and db.delete_post_draft(draft_id, account["id"]):
        flash("Draft deleted.", "success")
    else:
        flash("That draft is not available for the selected account.", "error")
    return redirect(url_for("dashboard.index", _anchor="saved-content"))


@dashboard_bp.route("/templates/save", methods=["POST"])
def save_caption_template():
    account = db.get_active_account()
    if not account:
        flash("Connect an Instagram account before saving a template.", "error")
        return redirect(url_for("dashboard.index"))

    name = request.form.get("template_name", "").strip()
    caption = request.form.get("caption", "").strip()
    media_type = request.form.get("media_type", "IMAGE").strip()
    if not name or len(name) > 60:
        flash("Template names must be between 1 and 60 characters.", "error")
        return redirect(url_for("dashboard.index", _anchor="create-post"))
    if not caption or len(caption) > 2200:
        flash("Add a caption of up to 2,200 characters to save a template.", "error")
        return redirect(url_for("dashboard.index", _anchor="create-post"))
    if media_type not in {"IMAGE", "VIDEO", "REELS", "STORIES_IMAGE", "STORIES_VIDEO"}:
        flash("Choose a supported post format before saving the template.", "error")
        return redirect(url_for("dashboard.index", _anchor="create-post"))

    template_id = db.save_caption_template(account["id"], name, caption, media_type)
    if template_id is None:
        flash("A template with that name already exists for this account.", "error")
        return redirect(url_for("dashboard.index", _anchor="saved-content"))
    flash("Caption template saved.", "success")
    return redirect(
        url_for("dashboard.index", template_id=template_id, _anchor="create-post")
    )


@dashboard_bp.route("/templates/<int:template_id>/use", methods=["POST"])
def use_caption_template(template_id):
    account = db.get_active_account()
    if not account or not db.get_caption_template(template_id, account["id"]):
        flash("That caption template is not available for the selected account.", "error")
        return redirect(url_for("dashboard.index", _anchor="saved-content"))
    return redirect(
        url_for("dashboard.index", template_id=template_id, _anchor="create-post")
    )


@dashboard_bp.route("/templates/<int:template_id>/delete", methods=["POST"])
def delete_caption_template(template_id):
    account = db.get_active_account()
    if account and db.delete_caption_template(template_id, account["id"]):
        flash("Caption template deleted.", "success")
    else:
        flash("That caption template is not available for the selected account.", "error")
    return redirect(url_for("dashboard.index", _anchor="saved-content"))


@dashboard_bp.route("/caption-assist", methods=["POST"])
def caption_assist():
    if not db.get_active_account():
        return jsonify({"error": "Connect an Instagram account before drafting captions."}), 400
    if not Config.OPENAI_API_KEY:
        return jsonify({"error": "AI captions are not configured. Set OPENAI_API_KEY on the server."}), 503

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "A JSON request body is required."}), 400

    action = body.get("action", "generate")
    tone = body.get("tone", "warm")
    media_type = body.get("media_type", "IMAGE")
    brief = body.get("brief", "")
    existing_caption = body.get("caption", "")
    if not all(isinstance(value, str) for value in (action, tone, media_type)):
        return jsonify({"error": "Choose a supported action, tone, and post format."}), 400
    allowed_actions = {"generate", "improve"}
    allowed_tones = {"warm", "playful", "professional", "bold"}
    allowed_media_types = {"IMAGE", "VIDEO", "REELS", "STORIES_IMAGE", "STORIES_VIDEO"}
    if action not in allowed_actions or tone not in allowed_tones or media_type not in allowed_media_types:
        return jsonify({"error": "Choose a supported action, tone, and post format."}), 400
    if not isinstance(brief, str) or not isinstance(existing_caption, str):
        return jsonify({"error": "Caption details must be text."}), 400
    brief = brief.strip()
    existing_caption = existing_caption.strip()
    if len(brief) > 500 or len(existing_caption) > 2200:
        return jsonify({"error": "Keep the brief to 500 characters and caption to 2,200 characters."}), 400
    if action == "generate" and not brief:
        return jsonify({"error": "Describe what the post is about first."}), 400
    if action == "improve" and not existing_caption:
        return jsonify({"error": "Add a caption before asking AI to improve it."}), 400
    if media_type.startswith("STORIES"):
        return jsonify({"error": "Instagram Stories do not support captions through this publisher."}), 400

    try:
        caption_text = generate_caption(
            api_key=Config.OPENAI_API_KEY,
            model=Config.OPENAI_MODEL,
            action=action,
            tone=tone,
            media_type=media_type,
            brief=brief,
            existing_caption=existing_caption,
        )
    except CaptionAssistantError as error:
        return jsonify({"error": str(error)}), 502
    return jsonify({"caption": caption_text})


@dashboard_bp.route("/upload", methods=["POST"])
def upload():
    """Saves the uploaded file under static/uploads and redirects back with its public URL filled in."""
    file = request.files.get("media_file")
    if not file or file.filename == "":
        flash("No file selected.", "error")
        return redirect(url_for("dashboard.index"))

    if not _allowed_file(file.filename):
        flash("Unsupported file type. Use jpg/png for images or mp4/mov for video.", "error")
        return redirect(url_for("dashboard.index"))

    os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)
    ext = secure_filename(file.filename).rsplit(".", 1)[1].lower()
    unique_name = f"{uuid.uuid4().hex}.{ext}"
    save_path = os.path.join(Config.UPLOAD_FOLDER, unique_name)
    file.save(save_path)

    public_url = f"{Config.BASE_URL}/static/uploads/{unique_name}"
    flash(f"Uploaded. Public URL: {public_url}", "success")
    return redirect(url_for("dashboard.index", prefill_url=public_url))


@dashboard_bp.route("/schedule", methods=["POST"])
def schedule_post():
    account = db.get_active_account()
    if not account:
        flash("Connect an Instagram account first.", "error")
        return redirect(url_for("dashboard.index"))

    raw_draft_id = request.form.get("loaded_draft_id", "").strip()
    draft_id = None
    if raw_draft_id:
        try:
            draft_id = int(raw_draft_id)
        except ValueError:
            flash("That draft could not be scheduled. Reload it and try again.", "error")
            return redirect(url_for("dashboard.index", _anchor="create-post"))
        if not db.get_post_draft(draft_id, account["id"]):
            flash("That draft is no longer available for the selected account.", "error")
            return redirect(url_for("dashboard.index", _anchor="create-post"))

    media_url = request.form.get("media_url", "").strip()
    caption = request.form.get("caption", "").strip()
    media_type = request.form.get("media_type", "IMAGE")
    scheduled_time_local = request.form.get("scheduled_time", "").strip()
    recurrence_type = (request.form.get("recurrence_type") or "once").strip()
    if recurrence_type not in ("once", "daily_30", "daily_forever", "weekend_forever"):
        recurrence_type = "once"

    if not media_url:
        flash("Media URL is required (upload a file above, or paste a public URL).", "error")
        return redirect(url_for("dashboard.index"))

    if not scheduled_time_local:
        # No time given -> publish as soon as the scheduler next runs
        scheduled_dt = datetime.now(timezone.utc)
    else:
        try:
            # <input type="datetime-local"> gives "YYYY-MM-DDTHH:MM" in the
            # browser's local time. We treat it as the SERVER's local time
            # here for simplicity; for production, send timezone-aware data.
            scheduled_dt = datetime.fromisoformat(scheduled_time_local).astimezone(timezone.utc)
        except ValueError:
            flash("Invalid date/time format.", "error")
            return redirect(url_for("dashboard.index"))

    if recurrence_type == "weekend_forever":
        scheduled_dt = db.next_weekend_start(scheduled_dt)
        post_id = db.create_scheduled_post(
            account_id=account["id"],
            caption=caption,
            media_url=media_url,
            media_type=media_type,
            scheduled_time=scheduled_dt.isoformat(),
            recurrence_type="weekend_forever",
        )
        flash(f"Weekend recurrence started. First post id #{post_id} scheduled.", "success")
    elif recurrence_type == "daily_30":
        created_ids = db.create_daily_series(
            account_id=account["id"],
            caption=caption,
            media_url=media_url,
            media_type=media_type,
            scheduled_time=scheduled_dt.isoformat(),
            recurrence_type="daily_30",
        )
        flash(f"Scheduled {len(created_ids)} daily posts for the next 30 days.", "success")
    elif recurrence_type == "daily_forever":
        post_id = db.create_scheduled_post(
            account_id=account["id"],
            caption=caption,
            media_url=media_url,
            media_type=media_type,
            scheduled_time=scheduled_dt.isoformat(),
            recurrence_type="daily_forever",
        )
        flash(f"Daily recurrence started. First post id #{post_id} scheduled.", "success")
    else:
        db.create_scheduled_post(
            account_id=account["id"],
            caption=caption,
            media_url=media_url,
            media_type=media_type,
            scheduled_time=scheduled_dt.isoformat(),
            recurrence_type="once",
        )
        flash("Post scheduled.", "success")
    if draft_id is not None:
        db.delete_post_draft(draft_id, account["id"])
    return redirect(url_for("dashboard.index"))


@dashboard_bp.route("/posts/<int:post_id>/edit", methods=["POST"])
def edit_post(post_id):
    post = db.get_post(post_id)
    account = db.get_active_account()
    if not account or not post or post["account_id"] != account["id"]:
        flash("That post could not be found in the selected account.", "error")
        return redirect(url_for("dashboard.index", _anchor="posts"))
    if post["status"] != "pending":
        flash("Only pending posts can be edited or rescheduled.", "error")
        return redirect(url_for("dashboard.index", _anchor="posts"))

    caption = request.form.get("caption", "").strip()
    media_url = request.form.get("media_url", "").strip()
    media_type = request.form.get("media_type", "").strip()
    scheduled_time_local = request.form.get("scheduled_time", "").strip()
    allowed_media_types = {
        "IMAGE", "VIDEO", "REELS", "STORIES_IMAGE", "STORIES_VIDEO"
    }
    if not media_url or media_type not in allowed_media_types or not scheduled_time_local:
        flash("Provide a media URL, a supported post format, and a schedule time.", "error")
        return redirect(url_for("dashboard.index", _anchor="posts"))
    try:
        parsed_media_url = urlsplit(media_url)
    except ValueError:
        parsed_media_url = None
    if (
        parsed_media_url is None
        or parsed_media_url.scheme not in ("http", "https")
        or not parsed_media_url.hostname
        or parsed_media_url.username
        or parsed_media_url.password
    ):
        flash("Media URL must be a public HTTP or HTTPS URL.", "error")
        return redirect(url_for("dashboard.index", _anchor="posts"))
    if len(caption) > 2200:
        flash("Caption must be 2,200 characters or fewer.", "error")
        return redirect(url_for("dashboard.index", _anchor="posts"))
    try:
        scheduled_dt = datetime.fromisoformat(scheduled_time_local)
        if scheduled_dt.tzinfo is None:
            scheduled_dt = scheduled_dt.astimezone(timezone.utc)
        else:
            scheduled_dt = scheduled_dt.astimezone(timezone.utc)
    except ValueError:
        flash("Invalid date/time format. Please choose a valid schedule time.", "error")
        return redirect(url_for("dashboard.index", _anchor="posts"))

    if not db.update_pending_post(
        post_id,
        caption=caption,
        media_url=media_url,
        media_type=media_type,
        scheduled_time=scheduled_dt.isoformat(),
        account_id=account["id"],
    ):
        flash("That post is no longer pending, so it was not changed.", "error")
    else:
        flash(f"Post #{post_id} updated and rescheduled.", "success")
    return redirect(url_for("dashboard.index", _anchor="posts"))


@dashboard_bp.route("/posts/<int:post_id>/cancel", methods=["POST"])
def cancel(post_id):
    account = db.get_active_account()
    post = db.get_post(post_id)
    if account and post and post["account_id"] == account["id"]:
        db.cancel_post(post_id, account_id=account["id"])
        flash("Post canceled.", "success")
    else:
        flash("That post could not be found in the selected account.", "error")
    return redirect(url_for("dashboard.index"))


@dashboard_bp.route("/settings/failed-post-cleanup", methods=["POST"])
def update_failed_post_cleanup():
    enabled = request.form.get("auto_delete_failed") == "on"
    db.set_setting("auto_delete_failed_posts", "true" if enabled else "false")
    if enabled:
        account = db.get_active_account()
        deleted = db.delete_failed_posts(account_id=account["id"]) if account else 0
        flash(f"Automatic cleanup enabled. Removed {deleted} failed post(s).", "success")
    else:
        flash("Automatic cleanup disabled. Failed posts will remain available to review.", "success")

    status = request.form.get("status", "all")
    if status not in ("all", "pending", "failed", "published", "processing", "canceled"):
        status = "all"
    return redirect(url_for("dashboard.index", status=status))


@dashboard_bp.route("/posts/failed/delete", methods=["POST"])
def delete_all_failed():
    account = db.get_active_account()
    deleted = db.delete_failed_posts(account_id=account["id"]) if account else 0
    flash(f"Deleted {deleted} failed post(s).", "success")
    return redirect(url_for("dashboard.index", status="failed"))


@dashboard_bp.route("/posts/delete-selected", methods=["POST"])
def delete_selected_posts():
    raw_ids = request.form.getlist("post_ids")
    if not raw_ids:
        flash("Select at least one pending or failed post to delete.", "error")
        return redirect(url_for("dashboard.index", status=request.form.get("status", "all")))

    try:
        post_ids = [int(value) for value in raw_ids]
    except (TypeError, ValueError):
        flash("Invalid post selection. Please try again.", "error")
        return redirect(url_for("dashboard.index"))

    if any(post_id <= 0 for post_id in post_ids):
        flash("Invalid post selection. Please try again.", "error")
        return redirect(url_for("dashboard.index"))

    account = db.get_active_account()
    deleted = db.delete_posts(post_ids, account_id=account["id"]) if account else 0
    if deleted:
        flash(f"Deleted {deleted} selected post(s).", "success")
    else:
        flash("No selected posts were pending or failed.", "error")

    status = request.form.get("status", "all")
    if status not in ("all", "pending", "failed", "published", "processing", "canceled"):
        status = "all"
    return redirect(url_for("dashboard.index", status=status))


@dashboard_bp.route("/posts/<int:post_id>/delete", methods=["POST"])
def delete_failed(post_id):
    account = db.get_active_account()
    if account and db.delete_failed_post(post_id, account_id=account["id"]):
        flash(f"Failed post #{post_id} deleted.", "success")
    else:
        flash("That post is no longer available as a failed post.", "error")
    return redirect(url_for("dashboard.index", status="failed"))


@dashboard_bp.route("/posts/<int:post_id>/publish-now", methods=["POST"])
def publish_now(post_id):
    """Bypasses the schedule and publishes immediately — handy for testing."""
    post = db.get_post(post_id)
    account = db.get_active_account()
    if not post or not account or post["account_id"] != account["id"]:
        flash("Post or account not found.", "error")
        return redirect(url_for("dashboard.index"))

    db.update_post_status(post_id, "processing")
    try:
        media_id, permalink, container_id = api.publish_post(
            ig_user_id=account["ig_user_id"],
            access_token=account["access_token"],
            media_url=post["media_url"],
            caption=post["caption"],
            media_type=post["media_type"],
        )
        db.update_post_status(
            post_id, "published", container_id=container_id, ig_media_id=media_id, permalink=permalink
        )
        flash("Published!", "success")
    except InstagramAPIError as e:
        retained = db.update_post_status(post_id, "failed", error_message=str(e))
        message = f"Publish failed: {e}"
        if not retained:
            message += " The failed post was automatically removed."
        flash(message, "error")

    return redirect(url_for("dashboard.index"))
