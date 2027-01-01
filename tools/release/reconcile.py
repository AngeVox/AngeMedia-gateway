"""Verify published release receipts and reconcile Docker Hub's mutable latest alias.

Only run under the repository's shared latest concurrency group. Release tag
and asset mutations are never permitted here. External writers are outside
GitHub's lock; failures are recoverable by rerunning the reconciliation job.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass

HERE = Path(__file__).resolve().parent
TAG = r"v[0-9]+\.[0-9]+\.[0-9]+"
VERSION = re.compile(TAG + r"(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def command(*args: str) -> str:
    return subprocess.check_output(args, text=True, encoding="utf-8").strip()


@dataclass(frozen=True)
class Receipt:
    tag: str
    digest: str


def release_receipt(image: str, tag: str | None = None) -> Receipt:
    args = ["gh", "release", "view"]
    if tag:
        args.append(tag)
    result = json.loads(command(*args, "--json", "tagName,isDraft,isPrerelease,body"))
    actual = result["tagName"]
    require(bool(VERSION.fullmatch(actual)), "Unexpected release tag")
    require(result["isDraft"] is False, "Release is still a draft")
    require(result["isPrerelease"] is ("-" in actual), "Release prerelease flag does not match tag")
    if tag:
        require(actual == tag, "Unexpected requested release")
    else:
        require(not result["isPrerelease"], "Current release is not a stable version")
    prefix = f"Docker (linux/amd64, linux/arm64): `{image}:{actual}` · `{image}@"
    lines = [line for line in result["body"].splitlines() if line.startswith("Docker (linux/amd64, linux/arm64): ")]
    require(len(lines) == 1 and lines[0].startswith(prefix) and lines[0].endswith("`"), "Missing or ambiguous published image receipt")
    digest = lines[0][len(prefix):-1]
    require(bool(DIGEST.fullmatch(digest)), "Invalid image digest in release receipt")
    return Receipt(actual, digest)


def source_commit(tag: str) -> str:
    # Resolve the tag actually advertised, including an annotated tag's peeled commit.
    lines = command("git", "ls-remote", "--exit-code", "origin", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}").splitlines()
    refs = {ref: oid for oid, ref in (line.split("\t") for line in lines)}
    ref = f"refs/tags/{tag}"
    sha = refs.get(ref + "^{}", refs.get(ref, ""))
    require(bool(SHA.fullmatch(sha)), "Release tag does not resolve to a commit")
    return sha


def sha256_file(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def archive_inventory(path: Path, root: str = "") -> dict:
    # Compare path/kind/executable/content, not tar header timestamps, compression or
    # owner IDs. The skill archive is stripped from the committed gateway tree.
    # Never extract an untrusted public archive.
    inventory = {}
    with tarfile.open(path, "r:*") as archive:
        for member in archive:
            name = member.name
            while name.startswith("./"):
                name = name[2:]
            name = name.rstrip("/")
            if root:
                if not name.startswith(root + "/"):
                    continue
                name = name[len(root) + 1:]
            if name in {"", "."} and member.isdir():
                continue
            p = PurePosixPath(name)
            require(bool(name) and not p.is_absolute() and "\\" not in name and ".." not in p.parts, "Invalid archive member path")
            key = p.as_posix()
            require(key not in inventory, "Duplicate archive member")
            if member.isfile():
                stream = archive.extractfile(member)
                require(stream is not None, "Unreadable archive member")
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                value = ("file", bool(member.mode & 0o111), member.size, digest)
            elif member.isdir():
                value = ("dir",)
            elif member.issym():
                value = ("symlink", member.linkname)
            elif member.islnk():
                # Git archives contain no synthesized hard links; reject an
                # unexpected relation rather than following it outside the tree.
                raise RuntimeError("Unexpected archive hard link")
            else:
                raise RuntimeError("Unsupported archive member")
            inventory[key] = value
    return inventory


def validate_downloads(receipt: Receipt, sha: str) -> None:
    with tempfile.TemporaryDirectory(prefix="angemedia-release-") as tmp:
        base = Path(tmp)
        public = base / "public"
        public.mkdir()
        command("gh", "release", "download", receipt.tag, "--dir", str(public))
        names = [f"angemedia-{kind}-{receipt.tag}.tar.gz" for kind in ("gateway", "skill")]
        require({p.name for p in public.iterdir()} == {*names, "SHA256SUMS"}, "Unexpected release assets")
        sums = "".join(f"{sha256_file(public / name)}  {name}\n" for name in names)
        require((public / "SHA256SUMS").read_bytes() == sums.encode("ascii"), "Published assets fail SHA-256 verification")
        # Fetch the exact tag and independently compare contents of both
        # archives with the source tree. FETCH_HEAD also guards a moved tag.
        command("git", "fetch", "--no-tags", "--depth=1", "origin", f"refs/tags/{receipt.tag}")
        require(command("git", "rev-parse", "FETCH_HEAD^{commit}") == sha, "Source tag changed")
        canonical = base / "expected.tar"
        command("git", "archive", "--format=tar", "--output=" + str(canonical), sha)
        require(archive_inventory(public / names[0]) == archive_inventory(canonical), "Published gateway archive differs from committed source")
        require(archive_inventory(public / names[1]) == archive_inventory(canonical, "skill"), "Published skill archive differs from committed source")


def lookup(image: str, tag: str) -> str:
    return command("bash", str(HERE / "image-index.sh"), "lookup", image, tag)


def read_stable(image: str) -> tuple[Receipt, str]:
    receipt = release_receipt(image)
    sha = source_commit(receipt.tag)
    require(lookup(image, receipt.tag) == receipt.digest, "Published version tag and recorded digest differ")
    return receipt, sha


def latest_snapshot(image: str) -> tuple[Receipt, str]:
    """Resolve the current published stable release before native verification."""
    receipt, sha = read_stable(image)
    return receipt, sha


def write_snapshot(image: str) -> None:
    receipt, sha = latest_snapshot(image)
    output = f"tag={receipt.tag}\nsource_sha={sha}\ndigest={receipt.digest}\n"
    destination = os.getenv("GITHUB_OUTPUT")
    if destination:
        with open(destination, "a", encoding="utf-8") as stream:
            stream.write(output)
    else:
        print(output, end="")


def reconcile_latest(image: str, target: tuple[Receipt, str]) -> None:
    """Promote only the exact digest already tested by both native jobs.

    The workflow must require successful native verification jobs and hold the
    shared latest concurrency lock for this step. External writers are not
    serialized by that lock. A changed target needs another native verification,
    not a retry using the old verification or a foreign-platform emulator.
    """
    receipt, sha = target
    tag, digest = receipt.tag, receipt.digest
    require(bool(re.fullmatch(TAG, tag) and SHA.fullmatch(sha) and DIGEST.fullmatch(digest)),
            "Invalid verified stable snapshot")
    changed = "Current release or latest digest changed during reconciliation; rerun the reconciliation job"
    require(read_stable(image) == target, changed)
    validate_downloads(receipt, sha)
    command("bash", str(HERE / "image-index.sh"), "verify-index", image, digest, sha)
    require(read_stable(image) == target, changed)
    if lookup(image, "latest") != digest:
        require(read_stable(image) == target, changed)
        command("docker", "buildx", "imagetools", "create", "--tag", image + ":latest", image + "@" + digest)
    written = lookup(image, "latest")
    require(read_stable(image) == target and written == digest, changed)
    print(f"Verified latest: {receipt.tag} {receipt.digest}")


def verify_public(image: str, tag: str, digest: str, expected_sha: str) -> None:
    receipt = release_receipt(image, tag)
    require(receipt.digest == digest, "Published release points to another image")
    sha = source_commit(tag)
    require(sha == expected_sha, "Published tag no longer refers to the checked-out commit")
    validate_downloads(receipt, sha)
    require(source_commit(tag) == sha and release_receipt(image, tag) == receipt, "Public receipt changed during verification")
    print("Existing public release verified without replacing any asset")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["checked-reconcile", "latest-snapshot", "verify-public"])
    parser.add_argument("--image", default=os.getenv("IMAGE", ""))
    parser.add_argument("--tag")
    parser.add_argument("--digest")
    parser.add_argument("--source-commit")
    args = parser.parse_args()
    require(bool(args.image), "Configure DOCKERHUB_REPOSITORY")
    if args.command == "verify-public":
        require(bool(args.tag) and bool(args.digest) and bool(args.source_commit), "Specify tag, digest and source commit")
        verify_public(args.image, args.tag, args.digest, args.source_commit)
    elif args.command == "latest-snapshot":
        write_snapshot(args.image)
    else:
        require(bool(args.tag) and bool(args.digest) and bool(args.source_commit), "Specify tag, digest and source commit")
        reconcile_latest(args.image, (Receipt(args.tag, args.digest), args.source_commit))


if __name__ == "__main__":
    main()
