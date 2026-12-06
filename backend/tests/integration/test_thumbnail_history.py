import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Channel, Video, VideoThumbnail
from app.services import thumbnail_history as th
from app.config import settings


@pytest.fixture
def seeded(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    with SessionLocal() as db:
        ch = Channel(youtube_channel_id="UC" + "t" * 22, url="https://example.test", name="c", enabled=False)
        db.add(ch)
        db.flush()
        v = Video(youtube_video_id="thumb123456", channel_id=ch.id, title="t", status="WAITING_LIVE",
                  thumbnail_url="https://i.ytimg.com/vi/thumb123456/maxresdefault.jpg")
        db.add(v)
        db.commit()
        return v.id


@pytest.mark.integration
def test_generations_are_kept_only_when_content_changes(client, seeded, monkeypatch):
    images = [b"one", b"one", b"two", b"one"]
    monkeypatch.setattr(th, "download_image_bytes",
                        lambda url, **kw: (images.pop(0), ".jpg", "image/jpeg"))
    for _ in range(4):
        with SessionLocal() as db:
            assert th.capture_thumbnail(db, db.get(Video, seeded)) in (True, False)
            db.commit()
    listing = client.get(f"/api/videos/{seeded}/thumbnails").json()
    assert len(listing["items"]) == 3  # one, two, one (差し替えて元に戻した場合も記録)
    first = listing["items"][-1]
    assert client.get(first["url"]).content == b"one"
    assert client.get(listing["items"][0]["url"]).content == b"one"
    assert client.get(listing["items"][1]["url"]).content == b"two"
    assert client.get(f"/api/videos/{seeded}/thumbnails/999999").status_code == 404


@pytest.mark.integration
def test_cancelled_video_keeps_history_and_stream_snapshot(client, seeded, monkeypatch):
    monkeypatch.setattr(th, "download_image_bytes", lambda url, **kw: (b"frame", ".jpg", "image/jpeg"))
    data = {"live_status": "is_upcoming", "title": "予定", "description": "説明", "release_timestamp": 1}
    with SessionLocal() as db:
        video = db.get(Video, seeded)
        video.raw_metadata = th.merge_stream_snapshot(video.raw_metadata or {}, data)
        th.capture_thumbnail(db, video)
        video.status = "CANCELLED"
        db.commit()
    th.thumbnail_history_worker()  # 取り消し後は頻繁に取りに行かない
    body = client.get(f"/api/videos/{seeded}/thumbnails").json()
    assert len(body["items"]) == 1 and body["stream_snapshot"]["description"] == "説明"
