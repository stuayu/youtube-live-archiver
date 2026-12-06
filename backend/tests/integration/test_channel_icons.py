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


@pytest.mark.integration
def test_cookie_profile_saved_normalized_and_errors_on_field(client, channel, tmp_path):
    cookie = tmp_path / "cookies.txt"
    cookie.write_text("# Netscape HTTP Cookie File")
    saved = client.patch(f"/api/channels/{channel}", json={"cookie_profile": f'  "{cookie}"  '})
    assert saved.status_code == 200 and saved.json()["cookie_profile"] == str(cookie)
    assert client.patch(f"/api/channels/{channel}", json={"cookie_profile": ""}).json()["cookie_profile"] is None
    missing = client.patch(f"/api/channels/{channel}", json={"cookie_profile": "C:\\nope\\cookies.txt"})
    assert missing.status_code == 422 and "サーバー上に見つかりません" in missing.json()["fields"]["cookie_profile"]


@pytest.mark.integration
def test_cookie_profile_accepts_pasted_netscape_text(client, channel):
    row = "\t".join([".youtube.com", "TRUE", "/", "TRUE", "2000000000", "SID", "secret"])
    pasted = "# Netscape HTTP Cookie File\n\n" + row + "\n"
    saved = client.patch(f"/api/channels/{channel}", json={"cookie_profile": pasted})
    assert saved.status_code == 200
    path = saved.json()["cookie_profile"]
    assert path.endswith(".txt") and "secret" not in path
    from pathlib import Path
    assert "secret" in Path(path).read_text()
    # ヘッダー無しで行だけ貼っても受け付ける
    assert client.patch(f"/api/channels/{channel}", json={"cookie_profile": row + "\n" + row}).status_code == 200
    bad = client.patch(f"/api/channels/{channel}", json={"cookie_profile": "a\tb\nc"})
    assert bad.status_code == 422 and "cookie_profile" in bad.json()["fields"]
    other = "\t".join([".example.com", "TRUE", "/", "TRUE", "2000000000", "X", "y"])
    assert client.patch(f"/api/channels/{channel}", json={"cookie_profile": other + "\n"}).status_code == 422
