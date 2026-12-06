import json
import time

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog, Channel, Storage, Video, now
from app.workers import manual_video_worker


@pytest.fixture
def client(monkeypatch, fake_youtube):
    from fastapi.testclient import TestClient
    from app.config import settings
    from app.main import app
    monkeypatch.setattr(settings, "scheduler_enabled", False)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def state(fake_youtube, vid, live_status, **extra):
    channel_id = "UC" + "m" * 22
    fake_youtube.set_state({"channels": {"UC" + "m" * 22: {"channel": "Manual Channel", "channel_id": channel_id}},
                            "videos": {vid: {"id": vid, "channel_id": channel_id, "channel": "Manual Channel",
                                             "title": f"Title {vid}", "live_status": live_status,
                                             "release_timestamp": int(time.time()) + 7200, "duration": 125,
                                             "thumbnail": "https://img.test/thumb.jpg", **extra}}})
    return channel_id


@pytest.mark.integration
@pytest.mark.parametrize(("vid", "live_status", "expected"), [
    ("manual12345", "is_live", "DISCOVERED"), ("manual1234a", "is_upcoming", "WAITING_LIVE"),
    ("manual1234b", "was_live", "DISCOVERED"), ("manual1234c", "not_live", "DISCOVERED")])
def test_manual_add_creates_channel_video_and_audit(client, fake_youtube, vid, live_status, expected):
    channel_id = state(fake_youtube, vid, live_status)
    response = client.post("/api/videos/manual", json={"url": f"https://youtu.be/{vid}"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["action"] == ("wait_live" if expected == "WAITING_LIVE" else "record_live" if live_status == "is_live" else "download_archive")
    assert body["created"] and body["channel_created"]
    assert body["video"]["status"] == expected
    assert body["video"]["manual"] is True
    if expected == "DISCOVERED":
        archive_rows = client.get("/api/videos?scope=archive").json()
        upcoming_rows = client.get("/api/videos?scope=upcoming").json()
        assert any(row["youtube_video_id"] == vid for row in archive_rows)
        assert not any(row["youtube_video_id"] == vid for row in upcoming_rows)
    assert any(call["argv"][-1] == f"https://www.youtube.com/watch?v={vid}" for call in fake_youtube.calls())
    with SessionLocal() as db:
        channel = db.scalar(select(Channel).where(Channel.youtube_channel_id == channel_id))
        row = db.scalar(select(Video).where(Video.youtube_video_id == vid))
        audit = db.scalar(select(AuditLog).where(AuditLog.video_id == row.id, AuditLog.action == "MANUAL_ADD"))
        assert channel.enabled is False
        assert row.raw_metadata["manual"] is True
        assert row.raw_metadata["schedule_enabled"] is True
        assert audit is not None

@pytest.mark.integration
def test_manual_preview_invalid_duplicate_and_storage_protection(client, fake_youtube):
    vid = "p12345678ab"
    state(fake_youtube, vid, "was_live")
    bad = client.post("/api/videos/manual/preview", json={"url": "https://example.com/nope"})
    assert bad.status_code == 422 and "url" in bad.json()["fields"]
    preview = client.post("/api/videos/manual/preview", json={"url": vid})
    assert preview.status_code == 200 and preview.json()["action"] == "download_archive"
    with SessionLocal() as db:
        storage = Storage(name="manual-store", root_path="/tmp/manual-store")
        db.add(storage)
        db.flush()
        storage_id = storage.id
        db.commit()
    added = client.post("/api/videos/manual", json={"url": vid, "storage_id": storage_id, "protected": True})
    assert added.status_code == 200 and added.json()["video"]["protected"]
    duplicate = client.post("/api/videos/manual", json={"url": vid})
    assert duplicate.status_code == 409 and duplicate.json()["video_id"] == vid
    missing = client.post("/api/videos/manual", json={"url": "abcdefghijk", "storage_id": 999999})
    assert missing.status_code == 422 and "storage_id" in missing.json()["fields"]


@pytest.mark.integration
def test_manual_preview_thumbnail_proxy_and_live_title_cleanup(client, fake_youtube, monkeypatch, tmp_path):
    from app.config import settings
    vid = "liveclean01"
    state(fake_youtube, vid, "is_live", title="Live title 2026-10-04 22:46")
    response = client.post("/api/videos/manual/preview", json={"url": vid})
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["title"] == "Live title"
    assert preview["thumbnail"] == f"/api/videos/manual/thumbnail/{vid}"
    assert client.get("/api/videos/manual/thumbnail/invalid").status_code == 404
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "remote_image_fetch_enabled", False)
    assert client.get(f"/api/videos/manual/thumbnail/{vid}").status_code == 404


@pytest.mark.integration
@pytest.mark.parametrize(("kind", "message"), [("private", "非公開"), ("deleted", "削除済み"),
                                                   ("members_only", "メンバー限定"), ("rate_limited", "アクセス制限中")])
def test_manual_inspect_classifies_errors(client, fake_youtube, kind, message):
    vid = "err" + str((len(kind) * 1_111_111) % 100_000_000).zfill(8)
    state(fake_youtube, vid, "was_live", status=kind)
    response = client.post("/api/videos/manual/preview", json={"url": vid})
    assert response.status_code == 422 and message in response.json()["fields"]["url"]


@pytest.mark.integration
def test_manual_worker_advances_live_and_cancels_private(client, fake_youtube):
    import logging

    records = []
    handler = logging.Handler()
    handler.emit = lambda record: records.append(record)
    logger = logging.getLogger("app.workers")
    previous_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    channel_id = "UC" + "w" * 22
    ids = ("workerlive1", "workerpriv1")
    fake_youtube.set_state({"channels": {}, "videos": {
        ids[0]: {"id": ids[0], "channel_id": channel_id, "live_status": "is_live"},
        ids[1]: {"id": ids[1], "channel_id": channel_id, "status": "private"},
    }})
    with SessionLocal() as db:
        channel = Channel(youtube_channel_id=channel_id, url="https://www.youtube.com/channel/" + channel_id,
                          name="Worker", enabled=False)
        db.add(channel)
        db.flush()
        for vid in ids:
            db.add(Video(youtube_video_id=vid, channel_id=channel.id, title=vid, status="WAITING_LIVE",
                         raw_metadata={"manual": True, "schedule_enabled": True, "live_status": "is_upcoming"}))
        db.commit()
    from app.main import _job_stats, _tracked_job
    _job_stats.pop("test-manual-video", None)
    _tracked_job("test-manual-video", manual_video_worker)()
    with SessionLocal() as db:
        rows = {row.youtube_video_id: row for row in db.scalars(select(Video)).all()}
        assert rows[ids[0]].status == "DISCOVERED"
        assert rows[ids[0]].raw_metadata["live_status"] == "is_live"
        assert rows[ids[1]].status == "CANCELLED"
        assert rows[ids[1]].raw_metadata["cancel_reason"] == "PRIVATE"
    assert _job_stats["test-manual-video"]["error_count"] == 0
    logger.removeHandler(handler)
    logger.setLevel(previous_level)
    assert any("manual video is live; queued recording" in record.getMessage() for record in records)


@pytest.mark.parametrize("aware", [False, True])
def test_manual_worker_handles_next_check_and_upcoming_release(client, fake_youtube, aware):
    from datetime import datetime, timedelta, timezone
    import logging

    video_id = "upcomchk001"
    channel_id = "UC" + "x" * 22
    fake_youtube.set_state({"channels": {}, "videos": {
        video_id: {"id": video_id, "channel_id": channel_id, "live_status": "is_upcoming",
                   "release_timestamp": int(time.time()) + 7200},
    }})
    response = client.post("/api/videos/manual", json={"url": f"https://youtu.be/{video_id}"})
    assert response.status_code == 200, response.text
    assert response.json()["video"]["status"] == "WAITING_LIVE"
    next_check = datetime.now(timezone.utc) - timedelta(minutes=1)
    if not aware:
        next_check = next_check.replace(tzinfo=None)
    with SessionLocal() as db:
        video = db.scalar(select(Video).where(Video.youtube_video_id == video_id))
        video.raw_metadata = {**video.raw_metadata, "manual_next_check_at": next_check.isoformat()}
        db.commit()
    from app.main import _job_stats, _tracked_job
    _job_stats.pop("test-manual-upcoming", None)
    records = []
    handler = logging.Handler()
    handler.emit = lambda record: records.append(record)
    logger = logging.getLogger("app.workers")
    previous_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        _tracked_job("test-manual-upcoming", manual_video_worker)()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
    with SessionLocal() as db:
        video = db.scalar(select(Video).where(Video.youtube_video_id == video_id))
        assert video.status == "WAITING_LIVE"
        assert video.scheduled_start_at is not None
        assert video.scheduled_start_at.year > 2020
    assert _job_stats["test-manual-upcoming"]["error_count"] == 0
    assert any(record.levelno == logging.DEBUG and "manual video remains scheduled" in record.getMessage()
               for record in records)


@pytest.mark.integration
def test_upcoming_watch_sticks_to_overdue_channel_schedules(client, fake_youtube):
    from datetime import datetime, timedelta, timezone
    from app.workers import upcoming_watch_worker

    channel_id = "UC" + "s" * 22
    overdue, overdue_waiting, future, disabled = "stickover1", "stickwait01", "stickfutr01", "stickoff001"
    fake_youtube.set_state({"channels": {}, "videos": {
        overdue: {"id": overdue, "channel_id": channel_id, "live_status": "is_live"},
        overdue_waiting: {"id": overdue_waiting, "channel_id": channel_id, "live_status": "is_upcoming"},
        future: {"id": future, "channel_id": channel_id, "live_status": "is_live"},
        disabled: {"id": disabled, "channel_id": channel_id, "live_status": "is_live"},
    }})
    at = datetime.now(timezone.utc)
    with SessionLocal() as db:
        channel = Channel(youtube_channel_id=channel_id, url="https://www.youtube.com/channel/" + channel_id,
                          name="Sticky", enabled=True)
        db.add(channel)
        db.flush()
        for vid, scheduled, extra in ((overdue, at - timedelta(minutes=30), {}),
                                      (overdue_waiting, at - timedelta(minutes=5), {}),
                                      (future, at + timedelta(minutes=20), {}),
                                      (disabled, at - timedelta(minutes=5), {"schedule_enabled": False})):
            db.add(Video(youtube_video_id=vid, channel_id=channel.id, title=vid, status="WAITING_LIVE",
                         scheduled_start_at=scheduled, raw_metadata={"live_status": "is_upcoming", **extra}))
        db.commit()

    upcoming_watch_worker()

    with SessionLocal() as db:
        rows = {row.youtube_video_id: row for row in db.scalars(select(Video)).all()}
        assert rows[overdue].status == "DISCOVERED"
        assert rows[overdue].raw_metadata["live_status"] == "is_live"
        assert rows[overdue_waiting].status == "WAITING_LIVE"
        next_check = datetime.fromisoformat(rows[overdue_waiting].raw_metadata["watch_next_check_at"])
        assert next_check - at <= timedelta(seconds=70)
        # Future channel schedules stay with the channel scan; disabled ones are never inspected.
        assert rows[future].status == "WAITING_LIVE"
        assert "watch_next_check_at" not in rows[future].raw_metadata
        assert rows[disabled].status == "WAITING_LIVE"
    calls = json.dumps(fake_youtube.calls())
    assert future not in calls and disabled not in calls


@pytest.mark.integration
@pytest.mark.parametrize("deleted", ["DELETED_MANUALLY", "DELETED_BY_RETENTION"])
def test_manual_add_restores_deleted_video(client, fake_youtube, deleted):
    vid = "r12345678" + ("ab" if deleted == "DELETED_MANUALLY" else "cd")
    state(fake_youtube, vid, "was_live")
    first = client.post("/api/videos/manual", json={"url": vid})
    assert first.status_code == 200
    with SessionLocal() as db:
        row = db.scalar(select(Video).where(Video.youtube_video_id == vid))
        row.status, row.deleted_at, row.file_size = deleted, now(), 0
        row_id = row.id
        db.commit()
    again = client.post("/api/videos/manual", json={"url": vid})
    assert again.status_code == 200
    assert again.json()["created"] is False and again.json()["restored"] is True
    with SessionLocal() as db:
        row = db.get(Video, row_id)
        assert row.status == "DISCOVERED" and row.deleted_at is None
        assert db.scalar(select(AuditLog).where(AuditLog.video_id == row_id, AuditLog.action == "MANUAL_RESTORE"))


@pytest.mark.integration
def test_manual_members_only_prefers_channel_cookie(client, monkeypatch):
    import app.api.videos as videos
    vid, channel_id = "mem12345678", "UC" + "k" * 22
    with SessionLocal() as db:
        db.add(Channel(youtube_channel_id=channel_id, url="https://www.youtube.com/channel/" + channel_id,
                       name="Members", enabled=False, cookie_profile="/tmp/members-cookies.txt"))
        db.commit()
    def anonymous(url, profile=None):
        raise RuntimeError("ERROR: Join this channel to get access to members-only content")
    tried = []
    def with_cookies(url, profile=None):
        tried.append(profile)
        return {"id": vid, "channel_id": channel_id, "channel": "Members", "title": "メン限", "live_status": "was_live",
                "availability": "subscriber_only" if profile is None else "public", "duration": 10}
    monkeypatch.setattr(videos, "inspect_youtube", anonymous)
    monkeypatch.setattr(videos, "inspect_with_cookies", with_cookies)
    preview = client.post("/api/videos/manual/preview", json={"url": vid})
    assert preview.status_code == 200 and preview.json()["title"] == "メン限"
    assert tried == ["/tmp/members-cookies.txt"]
    added = client.post("/api/videos/manual", json={"url": vid})
    assert added.status_code == 200 and added.json()["video"]["status"] == "DISCOVERED"
    # Cookie を使っても取れなければ、従来どおりメンバー限定として拒否する
    monkeypatch.setattr(videos, "inspect_with_cookies", lambda url, profile=None: None)
    denied = client.post("/api/videos/manual/preview", json={"url": "mem12345679"})
    assert denied.status_code == 422 and "メンバー限定" in denied.json()["fields"]["url"]


@pytest.mark.integration
def test_manual_force_redownload_with_quality(client, fake_youtube):
    vid = "f12345678ab"
    state(fake_youtube, vid, "was_live")
    assert client.post("/api/videos/manual", json={"url": vid}).status_code == 200
    with SessionLocal() as db:
        row = db.scalar(select(Video).where(Video.youtube_video_id == vid))
        row.status = "ACTIVE"
        row_id = row.id
        db.commit()
    refused = client.post("/api/videos/manual", json={"url": vid})
    assert refused.status_code == 409 and refused.json()["can_force"] is True
    bad = client.post("/api/videos/manual", json={"url": vid, "force": True, "quality": "nope"})
    assert bad.status_code == 422
    ok = client.post("/api/videos/manual", json={"url": vid, "force": True, "quality": "720p"})
    assert ok.status_code == 200 and ok.json()["forced"] is True
    with SessionLocal() as db:
        row = db.get(Video, row_id)
        assert row.status == "DISCOVERED"
        assert row.raw_metadata["quality"] == "720p" and row.raw_metadata["force_redownload"] is True
        assert db.scalar(select(AuditLog).where(AuditLog.video_id == row_id, AuditLog.action == "MANUAL_REDOWNLOAD"))
        row.status = "RECORDING"
        db.commit()
    running = client.post("/api/videos/manual", json={"url": vid, "force": True})
    assert running.status_code == 409
