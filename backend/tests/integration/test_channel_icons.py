import pytest

from app.config import settings
from app.db import SessionLocal
from app.models import Channel
from app.services import channel_icons as ci


@pytest.fixture
def channel(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    with SessionLocal() as db:
        ch = Channel(youtube_channel_id="UC" + "i" * 22, url="https://example.test", name="c", enabled=False,
                     avatar_url="https://yt3.ggpht.com/avatar=s900")
        db.add(ch)
        db.commit()
        return ch.id


@pytest.mark.integration
def test_icon_history_and_auto_recovery(client, channel, monkeypatch):
    images = [b"old", b"old", b"new"]
    monkeypatch.setattr(ci, "download_image_bytes", lambda url, **kw: (images.pop(0), ".png", "image/png"))
    monkeypatch.setattr("app.api.common.refresh_channel_metadata", lambda ch: None)
    # 未取得のチャンネルはワーカーが自動で取得する
    ci.channel_icon_worker()
    assert client.get(f"/api/channels/{channel}/avatar").content == b"old"
    # 同じ内容なら世代は増えず、差し替わったら増える (旧画像は残る)
    for _ in range(2):
        with SessionLocal() as db:
            ci.download_icon(db, db.get(Channel, channel))
            db.commit()
    items = client.get(f"/api/channels/{channel}/icons").json()["items"]
    assert len(items) == 2 and items[0]["current"] is True and items[1]["current"] is False
    assert client.get(items[0]["url"]).content == b"new"
    assert client.get(items[1]["url"]).content == b"old"
    assert client.get(f"/api/channels/{channel}/avatar").content == b"new"
    assert not ci.allowed_icon_url("http://yt3.ggpht.com/x") and not ci.allowed_icon_url("https://evil.test/x")
