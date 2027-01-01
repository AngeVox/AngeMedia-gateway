"""Offline external services for the draft publisher's POSIX process test."""
import json
import os
from pathlib import Path
import shutil
import sys

tool, *args = sys.argv[1:]
remote = Path(os.environ["FAKE_REMOTE"])
assets = remote / "assets"
phase = remote / "phase"
tag = os.environ["TAG"]
fault = os.getenv("FAULT")
api = f"repos/{os.environ['GH_REPO']}/releases/17"
release_list = f"repos/{os.environ['GH_REPO']}/releases?per_page=100"


def metadata():
    return {"id": 17, "tag_name": tag, "draft": phase.read_text() == "draft",
            "prerelease": "-" in tag, "body": (remote / "body").read_text(),
            "assets": [{"name": p.name} for p in sorted(assets.iterdir())]}


def record(write):
    with (remote / "writes").open("a", encoding="utf-8") as log:
        log.write(write + "\n")


if tool == "docker":
    assert args == ["buildx", "imagetools", "inspect", f"{os.environ['IMAGE']}:{tag}"], args
    print("Digest:", os.environ["DIGEST"])
elif args == ["api", "--method", "GET", "--paginate", release_list]:
    # `gh api --paginate` emits successive complete JSON arrays, not a
    # merged array. Put the requested release on the second page deliberately.
    print(json.dumps([{"id": 1, "tag_name": "v1.2.2"}]))
    if fault == "lookup":
        sys.exit("release not found (HTTP 500 while reading the next page)")
    if fault == "invalid-page":
        print(json.dumps({"message": "not a release array"}))
    elif fault == "invalid-id":
        print(json.dumps([{"id": -17, "tag_name": tag}]))
    elif fault == "duplicate" or (fault == "duplicate-after-read" and (remote / "did-get").exists()):
        print(json.dumps([{"id": 17, "tag_name": tag}]))
        print(json.dumps([{"id": 18, "tag_name": tag}]))
    else:
        print(json.dumps([metadata()] if phase.exists() else []))
elif args == ["api", "--method", "GET", api]:
    data = metadata()
    if fault == "duplicate-after-read":
        (remote / "did-get").touch()
    if fault == "wrong-id":
        data["id"] = 18
    if fault == "wrong-tag":
        data["tag_name"] = "v1.2.2"
    print(json.dumps(data))
elif args[:2] == ["release", "view"]:
    # Only the read-only public reconciler may use the ambiguous CLI tag
    # lookup. For draft discovery this would hide partial-list errors.
    if fault == "lookup":
        sys.exit("release not found (HTTP 500)")
    assert phase.read_text() == "public", "ambiguous CLI lookup of an unpublished release"
    data = {"tagName": tag, "isDraft": phase.read_text() == "draft", "isPrerelease": "-" in tag,
            "body": (remote / "body").read_text(), "assets": sorted(p.name for p in assets.iterdir()),
            "apiUrl": f"https://api.github.com/{api}"}
    print(json.dumps({k: data[k] for k in args[args.index("--json") + 1].split(",")}))
elif args[:2] == ["release", "create"]:
    assert args[2] == tag and {"--draft", "--verify-tag"} <= set(args) and not phase.exists(), args
    shutil.copyfile(args[args.index("--notes-file") + 1], remote / "body")
    assets.mkdir()
    phase.write_text("draft")
    record("create")
elif args[:2] == ["release", "upload"]:
    assert phase.read_text() == "draft" and args[2] == tag and len(args) == 4, args
    file = Path(args[3])
    assert not (assets / file.name).exists(), "attempted overwrite"
    shutil.copyfile(file, assets / file.name)
    record("upload " + file.name)
    if fault == "after-first-upload":
        sys.exit("connection lost after upload")
elif args[:2] == ["release", "download"]:
    assert args[2] == tag
    dest = Path(args[args.index("--dir") + 1])
    for file in assets.iterdir():
        shutil.copyfile(file, dest / file.name)
    if fault == "bad-download" and len(list(assets.iterdir())) == 3:
        (dest / "SHA256SUMS").write_bytes(b"truncated transfer")
elif args[:4] == ["api", "--method", "PATCH", api]:
    assert phase.read_text() == "draft" and "draft=false" in args and "make_latest=legacy" in args, args
    phase.write_text("public")
    record("publish")
    print("true")
else:
    sys.exit("unexpected fixture invocation: " + repr(args))
