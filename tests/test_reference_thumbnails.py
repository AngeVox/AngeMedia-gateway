"""Reference thumbnails share the existing native media read gate."""
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from test_admin_api import C, app, init_db, ensure_default_admin_user


def test_bounded_thumbnail_preserves_auth_visibility_and_original(tmp_path, monkeypatch):
    upload = tmp_path / "uploads"
    output = tmp_path / "generated"
    upload.mkdir()
    output.mkdir()
    monkeypatch.setattr(C, "DB_FILE", tmp_path / "state.db")
    monkeypatch.setattr(C, "UPLOAD_DIR", upload)
    monkeypatch.setattr(C, "OUTPUT_DIR", output)
    monkeypatch.setenv("ADMIN_USERNAME", "thumbnail-review")
    monkeypatch.setenv("ADMIN_DEFAULT_PASSWORD", "thumbnail-fixture-password")
    init_db()
    ensure_default_admin_user()
    original = upload / "fixture.png"
    Image.new("RGBA", (1000, 750), (20, 80, 160, 150)).save(original)
    original_bytes = original.read_bytes()
    (upload / "damaged.png").write_bytes(b"not an image")
    (upload / "renamed.png").write_bytes(b"<svg/>")
    (upload / "not-raster.svg").write_bytes(b"<svg/>")
    layer = output / ".image-layers" / ("a" * 32) / "000.png"
    layer.parent.mkdir(parents=True)
    layer.write_bytes(original_bytes)
    route = "/v1/admin/media/uploads/fixture.png"
    with TestClient(app) as client:
        for suffix in ("", "?thumbnail=true"):
            assert client.get(route + suffix).status_code == 401
        login = client.post("/v1/admin/login", json={"username":"thumbnail-review", "password":"thumbnail-fixture-password"})
        assert login.status_code == 200
        context = login.json()["session_context"]
        for suffix in ("", "?thumbnail=true"):
            assert client.get(route + suffix, headers={"X-Studio-Session-Context":"invalid"}).status_code == 409
        headers = {"X-Studio-Session-Context": context}
        original_response = client.get(route, headers=headers)
        assert original_response.content == original_bytes
        derivative = client.get(route + "?thumbnail=true", headers=headers)
        assert derivative.status_code == 200
        assert derivative.headers["content-type"] == "image/jpeg"
        assert derivative.headers["cache-control"] == "private, no-store"
        with Image.open(BytesIO(derivative.content)) as image:
            assert (image.format,image.size) == ("JPEG",(480,360))
        head = client.head(route + "?thumbnail=true", headers=headers)
        assert head.status_code == 200 and head.content == b""
        assert int(head.headers["content-length"]) == len(derivative.content)
        for name in ("damaged.png", "renamed.png", "not-raster.svg"):
            assert client.get("/v1/admin/media/uploads/"+name+"?thumbnail=true",headers=headers).status_code == 404
        hidden = "/v1/admin/media/generated/" + layer.relative_to(output).as_posix()
        for suffix in ("", "?thumbnail=true"):
            assert client.get(hidden+suffix,headers=headers).status_code == 404
        # Bounds are checked before image decoding and do not alter original delivery.
        from angemedia_gateway import image_thumbnail
        with monkeypatch.context() as bounds:
            bounds.setattr(image_thumbnail, "THUMB_MAX_PIXELS", 1)
            assert client.get(route+"?thumbnail=true",headers=headers).status_code == 404
        with monkeypatch.context() as bounds:
            bounds.setattr(image_thumbnail, "THUMB_MAX_BYTES", 1)
            assert client.get(route+"?thumbnail=true",headers=headers).status_code == 404
        assert client.get(route,headers=headers).content == original_bytes
    assert original.read_bytes() == original_bytes
    assert sorted(p.name for p in upload.iterdir()) == ["damaged.png","fixture.png","not-raster.svg","renamed.png"]
def test_owned_thumbnail_checks_same_snapshot_and_not_uploads(tmp_path, monkeypatch):
    """A registered work's name commits to the bytes the derivative decodes."""
    import hashlib
    from angemedia_gateway.repositories.jobs import create_job
    from angemedia_gateway.repositories.assets import save_asset
    from angemedia_gateway.services.image_delivery import owner_prefix

    def pixels(color):
        data = BytesIO()
        with Image.new("RGB", (4, 4), color) as image:
            image.save(data, format="PNG", compress_level=0)
        return data.getvalue()

    red, blue = pixels("red"), pixels("blue")
    assert len(red) == len(blue) and red != blue
    upload, output = tmp_path / "uploads", tmp_path / "generated"
    upload.mkdir(); output.mkdir()
    monkeypatch.setattr(C, "DB_FILE", tmp_path / "state.db")
    monkeypatch.setattr(C, "UPLOAD_DIR", upload)
    monkeypatch.setattr(C, "OUTPUT_DIR", output)
    monkeypatch.setenv("ADMIN_USERNAME", "thumbnail-review")
    monkeypatch.setenv("ADMIN_DEFAULT_PASSWORD", "thumbnail-fixture-password")
    init_db(); ensure_default_admin_user()
    job = create_job(kind="image", status="succeeded", prompt="fixture")
    name = owner_prefix(job["id"]) + hashlib.sha256(red).hexdigest() + ".png"
    artifact = output / name
    artifact.write_bytes(red)
    private = output / ".tmp"
    private.mkdir()
    (private / "preview.png").write_bytes(red)
    # Upload bytes are not scoped output, even if the leaf looks like a generated name.
    (upload / name).write_bytes(blue)
    route = "/v1/admin/media/generated/" + name
    with TestClient(app) as client:
        login = client.post("/v1/admin/login", json={"username":"thumbnail-review","password":"thumbnail-fixture-password"})
        assert login.status_code == 200
        headers = {"X-Studio-Session-Context": login.json()["session_context"]}
        for hidden in (route, "/v1/admin/media/generated/"+name.upper(),
                       "/v1/admin/media/generated/.tmp/preview.png"):
            assert client.get(hidden+"?thumbnail=true", headers=headers).status_code == 404
        save_asset(id="thumbnail-owned-fixture", filename=name, storage_area="output",
                   relative_path=name, url_path="/generated/"+name, media_type="image",
                   source="generated", size=len(red), job_id=job["id"])
        good = client.get(route+"?thumbnail=true",headers=headers)
        assert good.status_code == 200
        with Image.open(BytesIO(good.content)) as image:
            r,g,b = image.getpixel((0,0))
            assert r > g and r > b
        artifact.write_bytes(blue)  # still a valid PNG with identical length
        assert client.get(route,headers=headers).status_code == 404
        assert client.get(route+"?thumbnail=true",headers=headers).status_code == 404
        assert client.head(route+"?thumbnail=true",headers=headers).status_code == 404
        assert client.get("/v1/admin/media/uploads/"+name+"?thumbnail=true",headers=headers).status_code == 200
