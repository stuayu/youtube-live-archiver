"""チャンネルアイコンの取得・自動復旧・世代管理。"""
import logging
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import select

from ..config import settings
from ..db import SessionLocal
from ..models import Channel, ChannelIcon, now
from .image_cache import download_image_bytes

log = logging.getLogger(__name__)
ICON_MAX_BYTES = 5 * 1024 * 1024
MISSING_RETRY = timedelta(hours=6)
REFRESH_INTERVAL = timedelta(days=7)
BATCH_SIZE = 5
_HOSTS = ("ggpht.com", "googleusercontent.com", "ytimg.com", "youtube.com")


def allowed_icon_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(host == h or host.endswith("." + h) for h in _HOSTS)


def icon_root() -> Path:
    return Path(settings.data_dir).resolve() / "channel-icons"


def has_cached_icon(ch: Channel) -> bool:
    return bool(ch.avatar_cache_path and Path(ch.avatar_cache_path).is_file())


def store_icon(db, ch: Channel, url: str | None, body: bytes, suffix: str, content_type: str) -> bool:
    """最新の世代と内容が同じなら保存しない。新しい世代は現在のアイコンになる。"""
    digest = sha256(body).hexdigest()
    latest = db.scalar(select(ChannelIcon).where(ChannelIcon.channel_id == ch.id)
                       .order_by(ChannelIcon.captured_at.desc(), ChannelIcon.id.desc()).limit(1))
    if latest is None and has_cached_icon(ch):
        # この機能の導入前に保存済みのアイコンを最初の世代として引き継ぐ。
        legacy = Path(ch.avatar_cache_path)
        data = legacy.read_bytes()
        latest = ChannelIcon(channel_id=ch.id, source_url=None, content_hash=sha256(data).hexdigest(),
                             file_path=str(legacy), size=len(data),
                             content_type={".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}.get(legacy.suffix, "image/jpeg"),
                             captured_at=datetime.fromtimestamp(legacy.stat().st_mtime, timezone.utc))
        db.add(latest)
    if latest and latest.content_hash == digest and Path(latest.file_path).is_file():
        ch.avatar_cache_path = latest.file_path
        return False
    captured = now()
    folder = icon_root() / "history" / ch.youtube_channel_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{captured.strftime('%Y%m%dT%H%M%S%f')}-{digest[:8]}{suffix}"
    path.write_bytes(body)
    db.add(ChannelIcon(channel_id=ch.id, source_url=url, content_hash=digest, file_path=str(path),
                       content_type=content_type, size=len(body), captured_at=captured))
    ch.avatar_cache_path = str(path)
    return True


def download_icon(db, ch: Channel) -> bool:
    """avatar_url からアイコンを取得して保存する。取得できたら True (内容が同じでも)。"""
    ch.avatar_checked_at = now()
    if not allowed_icon_url(ch.avatar_url):
        return False
    try:
        body, suffix, content_type = download_image_bytes(
            ch.avatar_url, allowed=allowed_icon_url, max_bytes=ICON_MAX_BYTES, context="channel icon", timeout_seconds=10)
    except ValueError as exc:
        log.info("channel icon download failed channel=%s: %s", ch.youtube_channel_id, exc)
        return False
    store_icon(db, ch, ch.avatar_url, body, suffix, content_type)
    return True


def channel_icon_worker() -> None:
    """アイコンが無い/ファイルが消えたチャンネルを自動で復旧し、定期的に差し替えも確認する。"""
    from ..api.common import refresh_channel_metadata
    at = now()
    with SessionLocal() as db:
        channels = db.scalars(select(Channel).order_by(Channel.avatar_checked_at.asc().nulls_first(), Channel.id)).all()
        due = []
        for ch in channels:
            interval = REFRESH_INTERVAL if has_cached_icon(ch) else MISSING_RETRY
            if ch.avatar_checked_at is None or at - ch.avatar_checked_at >= interval:
                due.append(ch.id)
        db.commit()
    for channel_id in due[:BATCH_SIZE]:
        with SessionLocal() as db:
            ch = db.get(Channel, channel_id)
            if ch is None:
                continue
            try:
                had = has_cached_icon(ch)
                # 取得済みの URL で足りなければ (未取得・失敗・定期確認) チャンネル情報から取り直す。
                if had or not ch.avatar_url or not download_icon(db, ch):
                    refresh_channel_metadata(ch)
                    if not has_cached_icon(ch):
                        download_icon(db, ch)
                ch.avatar_checked_at = now()
                db.commit()
            except Exception as exc:
                db.rollback()
                log.warning("channel icon recovery failed channel_id=%s: %s", channel_id, exc)
