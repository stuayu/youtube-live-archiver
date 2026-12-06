"""サムネイルの世代管理と、配信枠 (予定) の情報の保存。

YouTube のサムネイル URL は差し替えても同じことが多いので、URL ではなく画像の内容
(SHA-256) で世代を判定する。配信枠が取り消されると YouTube 側からは取得できなくなるため、
見つけた時点と定期確認で保存しておく。画像は数十 KB なので容量はほとんど増えない。"""
import logging
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from sqlalchemy import select, func, or_

from ..config import settings
from ..db import SessionLocal
from ..models import Video, VideoThumbnail, now
from .image_cache import allowed_thumbnail_url, download_image_bytes, THUMBNAIL_MAX_BYTES

log = logging.getLogger(__name__)

BATCH_SIZE = 15
SNAPSHOT_FIELDS = ("title", "description", "tags", "categories", "channel", "channel_id", "availability",
                   "live_status", "release_timestamp", "timestamp", "duration", "thumbnail")


def history_root() -> Path:
    return Path(settings.data_dir) / "thumbnail_history"


def merge_stream_snapshot(metadata: dict, data: dict | None) -> dict:
    """配信枠の情報 (タイトル・説明・予定時刻など) を raw_metadata に残す。枠が消えても読めるように。"""
    if not isinstance(data, dict) or data.get("live_status") not in ("is_upcoming", "is_live"):
        return metadata
    snapshot = {key: data[key] for key in SNAPSHOT_FIELDS if data.get(key) not in (None, "", [])}
    previous = metadata.get("stream_snapshot") or {}
    if {k: v for k, v in previous.items() if k != "captured_at"} == snapshot:
        return metadata
    return {**metadata, "stream_snapshot": {**snapshot, "captured_at": now().isoformat()}}


def candidate_urls(video: Video) -> list[str]:
    urls = []
    if allowed_thumbnail_url(video.thumbnail_url):
        urls.append(video.thumbnail_url)
    fallback = f"https://i.ytimg.com/vi/{video.youtube_video_id}/hqdefault.jpg"
    if fallback not in urls:
        urls.append(fallback)
    return urls


def store_generation(db, video: Video, url: str | None, body: bytes, suffix: str, content_type: str) -> VideoThumbnail | None:
    """直近の世代と内容が同じなら保存しない。"""
    digest = sha256(body).hexdigest()
    latest = db.scalar(select(VideoThumbnail).where(VideoThumbnail.video_id == video.id)
                       .order_by(VideoThumbnail.captured_at.desc(), VideoThumbnail.id.desc()).limit(1))
    if latest and latest.content_hash == digest:
        return None
    captured = now()
    folder = history_root() / video.youtube_video_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{captured.strftime('%Y%m%dT%H%M%S%f')}-{digest[:8]}{suffix}"
    path.write_bytes(body)
    row = VideoThumbnail(video_id=video.id, source_url=url, content_hash=digest, file_path=str(path),
                         content_type=content_type, size=len(body), video_status=video.status, captured_at=captured)
    db.add(row)
    return row


def capture_thumbnail(db, video: Video) -> bool:
    """最新のサムネイルを取得して、変わっていれば新しい世代として保存する。"""
    video.thumbnail_checked_at = now()
    for url in candidate_urls(video):
        try:
            body, suffix, content_type = download_image_bytes(
                url, allowed=allowed_thumbnail_url, max_bytes=THUMBNAIL_MAX_BYTES, context="thumbnail")
        except ValueError:
            continue
        return store_generation(db, video, url, body, suffix, content_type) is not None
    return False


def check_interval(video: Video, at) -> timedelta:
    """新しい動画・配信枠ほど頻繁に確認する (投稿直後に差し替えられやすい)。"""
    if video.status == "CANCELLED":
        return timedelta(days=30)
    age = at - (video.created_at or at)
    if video.status in ("WAITING_LIVE", "RECORDING", "DISCOVERED") or age < timedelta(days=2):
        return timedelta(minutes=30)
    if age < timedelta(days=14):
        return timedelta(hours=6)
    return timedelta(days=7)


def thumbnail_history_worker() -> None:
    if not settings.remote_image_fetch_enabled:
        return
    at = now()
    with SessionLocal() as db:
        rows = db.scalars(select(Video).where(Video.status.not_in(("DELETED_BY_RETENTION", "DELETED_MANUALLY")))
                          .order_by(Video.thumbnail_checked_at.asc().nulls_first(), Video.id.desc())
                          .limit(BATCH_SIZE * 4)).all()
        due = [v.id for v in rows if v.thumbnail_checked_at is None
               or at - v.thumbnail_checked_at >= check_interval(v, at)][:BATCH_SIZE]
        db.commit()
    for video_id in due:
        with SessionLocal() as db:
            video = db.get(Video, video_id)
            if video is None:
                continue
            try:
                capture_thumbnail(db, video)
                db.commit()
            except Exception as exc:
                db.rollback()
                log.warning("thumbnail history failed video_id=%s: %s", video_id, exc)
