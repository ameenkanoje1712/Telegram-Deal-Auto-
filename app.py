"""Flask web dashboard and API server for AK Pixel Deals Auto-Cloner & Affiliate Replacer."""

from __future__ import annotations

import json
import queue
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request, stream_with_context

from config_manager import ConfigManager
from database import DealDatabase
from link_engine import process_deal_message
from telegram_worker import EventBroadcaster, TelegramAutomationManager

BASE_DIR = Path(__file__).resolve().parent

app = Flask(__name__, template_folder=str(BASE_DIR / "templates"))

config_manager = ConfigManager()
database = DealDatabase()
broadcaster = EventBroadcaster()
bot_manager = TelegramAutomationManager(config_manager, database, broadcaster)


@app.route("/")
def index() -> str:
    return render_template("index.html")


@app.route("/api/status", methods=["GET"])
def api_status() -> Response:
    return jsonify(
        {
            "bot": bot_manager.check_auth(),
            "stats": database.get_stats(),
            "config": config_manager.get(),
        }
    )


@app.route("/api/config", methods=["GET"])
def api_get_config() -> Response:
    return jsonify(config_manager.get())


@app.route("/api/config", methods=["POST"])
def api_save_config() -> tuple[Response, int] | Response:
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "Invalid JSON payload"}), 400
    updated = config_manager.update(payload)
    auth_state = bot_manager.check_auth()
    broadcaster.publish("status", auth_state)
    return jsonify({"ok": True, "config": updated, "bot": auth_state})


@app.route("/api/auth/send_code", methods=["POST"])
def api_auth_send_code() -> tuple[Response, int] | Response:
    payload = request.get_json(silent=True) or {}
    cfg = config_manager.get()
    api_id = payload.get("api_id", cfg.get("api_id"))
    api_hash = payload.get("api_hash", cfg.get("api_hash"))
    phone = payload.get("phone_number", cfg.get("phone_number"))

    # Persist credentials immediately so restart remembers them
    config_manager.update({"api_id": api_id, "api_hash": api_hash, "phone_number": phone})

    try:
        res = bot_manager.send_login_code(api_id, api_hash, phone)
        return jsonify(res)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/auth/verify", methods=["POST"])
def api_auth_verify() -> tuple[Response, int] | Response:
    payload = request.get_json(silent=True) or {}
    code = str(payload.get("code") or "")
    password = str(payload.get("password") or "")
    try:
        res = bot_manager.verify_login_code(code=code, password=password)
        return jsonify(res)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout() -> tuple[Response, int] | Response:
    try:
        res = bot_manager.logout()
        return jsonify(res)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/bot/start", methods=["POST"])
def api_bot_start() -> tuple[Response, int] | Response:
    try:
        res = bot_manager.start()
        status_code = 200 if res.get("ok") else 400
        return jsonify(res), status_code
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/bot/stop", methods=["POST"])
def api_bot_stop() -> tuple[Response, int] | Response:
    try:
        res = bot_manager.stop()
        return jsonify(res)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/logs", methods=["GET"])
def api_get_logs() -> Response:
    limit = request.args.get("limit", default=120, type=int)
    status_filter = request.args.get("status", default="all", type=str)
    return jsonify(
        {
            "logs": database.get_logs(limit=limit, status_filter=status_filter),
            "stats": database.get_stats(),
        }
    )


@app.route("/api/logs", methods=["DELETE"])
def api_clear_logs() -> Response:
    deleted = database.clear_logs()
    stats = database.get_stats()
    broadcaster.publish("stats", stats)
    return jsonify({"ok": True, "deleted": deleted, "stats": stats})


@app.route("/api/deals", methods=["DELETE"])
def api_clear_deals() -> Response:
    deleted = database.clear_seen_deals()
    stats = database.get_stats()
    broadcaster.publish("stats", stats)
    return jsonify({"ok": True, "deleted": deleted, "stats": stats})


@app.route("/api/test_process", methods=["POST"])
def api_test_process() -> tuple[Response, int] | Response:
    """Dry-run the link expansion, affiliate replacement, and text cleanup pipeline."""
    payload = request.get_json(silent=True) or {}
    sample_text = str(payload.get("text") or "").strip()
    if not sample_text:
        return jsonify({"ok": False, "error": "Enter a sample deal message or URL to test."}), 400

    cfg = config_manager.get()
    result = process_deal_message(sample_text, cfg)
    dedupe_hours = int(cfg.get("dedupe_hours", 72))
    duplicate_matches = [
        key for key, _, _, _ in result.deal_keys if database.is_duplicate(key, dedupe_hours)
    ]

    return jsonify(
        {
            "ok": True,
            "should_post": result.should_post and not duplicate_matches,
            "skip_reason": (
                f"Duplicate deal ({duplicate_matches[0]})"
                if duplicate_matches
                else result.skip_reason
            ),
            "cleaned_text": result.cleaned_text,
            "title_preview": result.title_preview,
            "conversions": [
                {
                    "original_url": c.original_url,
                    "expanded_url": c.expanded_url,
                    "converted_url": c.converted_url,
                    "kind": c.kind,
                    "deal_key": c.deal_key,
                    "note": c.note,
                }
                for c in result.conversions
            ],
        }
    )


@app.route("/api/stream")
def api_stream() -> Response:
    """Server-Sent Events stream for real-time status, stats, and activity logs."""
    sub_queue = broadcaster.subscribe()

    def event_stream():
        try:
            yield f"event: status\ndata: {json.dumps(bot_manager.get_status_snapshot())}\n\n"
            yield f"event: stats\ndata: {json.dumps(database.get_stats())}\n\n"
            while True:
                try:
                    msg = sub_queue.get(timeout=20)
                    yield f"event: {msg['type']}\ndata: {json.dumps(msg['payload'])}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            broadcaster.unsubscribe(sub_queue)

    return Response(
        stream_with_context(event_stream()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# Render / Gunicorn par bot ko auto-start karne ke liye
try:
    bot_manager.start()
except Exception as e:
    print(f"Bot auto-start error: {e}")
if __name__ == "__main__":
    print("AK Pixel Deals Auto-Cloner & Affiliate Replacer running at http://localhost:5000")
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
