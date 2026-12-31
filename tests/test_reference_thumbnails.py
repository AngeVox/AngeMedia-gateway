"""Reference thumbnails share the existing native media read gate."""
from io import BytesIO
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from test_admin_api import C, app, init_db, ensure_default_admin_user


class ReferenceThumbnailsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="reference-thumbnails-")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.upload = root / "uploads"
        self.output = root / "generated"
        self.upload.mkdir()
        self.output.mkdir()

        config = patch.multiple(C, DB_FILE=root / "state.db",
                                UPLOAD_DIR=self.upload, OUTPUT_DIR=self.output)
        config.start()
        self.addCleanup(config.stop)
        env = patch.dict(os.environ, ADMIN_USERNAME="thumbnail-review",
                         ADMIN_DEFAULT_PASSWORD="thumbnail-fixture-password")
        env.start()
        self.addCleanup(env.stop)
        init_db()
        ensure_default_admin_user()

    def test_bounded_thumbnail_preserves_auth_visibility_and_original(self):
        upload, output = self.upload, self.output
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
                self.assertEqual(client.get(route + suffix).status_code, 401)
            login = client.post("/v1/admin/login", json={"username":"thumbnail-review", "password":"thumbnail-fixture-password"})
            self.assertEqual(login.status_code, 200)
            context = login.json()["session_context"]
            for suffix in ("", "?thumbnail=true"):
                self.assertEqual(client.get(route + suffix, headers={"X-Studio-Session-Context":"invalid"}).status_code, 409)
            headers = {"X-Studio-Session-Context": context}
            original_response = client.get(route, headers=headers)
            self.assertEqual(original_response.content, original_bytes)
            derivative = client.get(route + "?thumbnail=true", headers=headers)
            self.assertEqual(derivative.status_code, 200)
            self.assertEqual(derivative.headers["content-type"], "image/jpeg")
            self.assertEqual(derivative.headers["cache-control"], "private, no-store")
            with Image.open(BytesIO(derivative.content)) as image:
                self.assertEqual((image.format, image.size), ("JPEG", (480, 360)))
            head = client.head(route + "?thumbnail=true", headers=headers)
            self.assertEqual(head.status_code, 200)
            self.assertEqual(head.content, b"")
            self.assertEqual(int(head.headers["content-length"]), len(derivative.content))
            for name in ("damaged.png", "renamed.png", "not-raster.svg"):
                self.assertEqual(client.get("/v1/admin/media/uploads/"+name+"?thumbnail=true",headers=headers).status_code, 404)
            hidden = "/v1/admin/media/generated/" + layer.relative_to(output).as_posix()
            for suffix in ("", "?thumbnail=true"):
                self.assertEqual(client.get(hidden+suffix, headers=headers).status_code, 404)
            # Bounds are checked before image decoding and do not alter original delivery.
            from angemedia_gateway import image_thumbnail
            with patch.object(image_thumbnail, "THUMB_MAX_PIXELS", 1):
                self.assertEqual(client.get(route+"?thumbnail=true", headers=headers).status_code, 404)
            with patch.object(image_thumbnail, "THUMB_MAX_BYTES", 1):
                self.assertEqual(client.get(route+"?thumbnail=true", headers=headers).status_code, 404)
            self.assertEqual(client.get(route,headers=headers).content, original_bytes)
        self.assertEqual(original.read_bytes(), original_bytes)
        self.assertEqual(sorted(p.name for p in upload.iterdir()), ["damaged.png","fixture.png","not-raster.svg","renamed.png"])

    def test_owned_thumbnail_checks_same_snapshot_and_not_uploads(self):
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
        self.assertEqual(len(red), len(blue))
        self.assertNotEqual(red, blue)
        upload, output = self.upload, self.output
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
            self.assertEqual(login.status_code, 200)
            headers = {"X-Studio-Session-Context": login.json()["session_context"]}
            for hidden in (route, "/v1/admin/media/generated/"+name.upper(),
                           "/v1/admin/media/generated/.tmp/preview.png"):
                self.assertEqual(client.get(hidden+"?thumbnail=true", headers=headers).status_code, 404)
            save_asset(id="thumbnail-owned-fixture", filename=name, storage_area="output",
                       relative_path=name, url_path="/generated/"+name, media_type="image",
                       source="generated", size=len(red), job_id=job["id"])
            good = client.get(route+"?thumbnail=true", headers=headers)
            self.assertEqual(good.status_code, 200)
            with Image.open(BytesIO(good.content)) as image:
                r, g, b = image.getpixel((0, 0))
                self.assertGreater(r, g)
                self.assertGreater(r, b)
            artifact.write_bytes(blue)  # still a valid PNG with identical length
            self.assertEqual(client.get(route, headers=headers).status_code, 404)
            self.assertEqual(client.get(route+"?thumbnail=true", headers=headers).status_code, 404)
            self.assertEqual(client.head(route+"?thumbnail=true", headers=headers).status_code, 404)
            self.assertEqual(client.get("/v1/admin/media/uploads/"+name+"?thumbnail=true", headers=headers).status_code, 200)
