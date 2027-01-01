"""Build and verify release payloads against the exact committed source tree."""
from __future__ import annotations

import argparse
import copy
import gzip
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile

from reconcile import DIGEST, SHA, VERSION, archive_inventory, require, sha256_file

IMAGE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*/[a-z0-9]+(?:[._-][a-z0-9]+)*\Z")
PRIVATE_DOC = re.compile(r"(?:AUDIT[^/]*|HANDOFF[^/]*|.*Release-Report.*|DEVELOPMENT|design-qa)\.md\Z")
RECEIPT_PREFIX = "Docker (linux/amd64, linux/arm64): "


def git(source: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(source), *args], text=True, encoding="utf-8"
    ).strip()


def source_check(source: Path, sha: str, tag: str) -> None:
    require(bool(SHA.fullmatch(sha)) and bool(VERSION.fullmatch(tag)), "Invalid source SHA or release tag")
    require(git(source, "rev-parse", sha + "^{commit}") == sha, "Unexpected source commit")
    require(git(source, "rev-parse", "HEAD^{commit}") == sha, "Source checkout is not the requested commit")
    version = git(source, "show", sha + ":scripts/angemedia_gateway/version.py")
    match = re.findall(r'(?m)^__version__\s*=\s*["\'](v[0-9]+\.[0-9]+\.[0-9]+)["\']\s*$', version)
    require(match == [tag.split("-", 1)[0]], "Release tag does not match runtime version")


def canonical_notes(source: Path, sha: str, tag: str) -> str:
    source_check(source, sha, tag)
    version = tag.split("-", 1)[0]
    changelog = git(source, "show", sha + ":CHANGELOG.md")
    headings = list(re.finditer(r"(?m)^## \[(v[^\]]+)\](?:[ \t].*)?$", changelog))
    selected = [i for i, match in enumerate(headings) if match.group(1) == version]
    require(len(selected) == 1, "Missing or ambiguous changelog section")
    i = selected[0]
    stop = headings[i + 1].start() if i + 1 < len(headings) else len(changelog)
    body = changelog[headings[i].end():stop].strip("\n")
    require(bool(body.strip()), "Empty release notes")
    require(not any(line.startswith(RECEIPT_PREFIX) for line in body.splitlines()), "Unexpected image receipt in release notes")
    return body + "\n"


def archive_paths(tag: str) -> tuple[str, str]:
    return f"angemedia-gateway-{tag}.tar.gz", f"angemedia-skill-{tag}.tar.gz"


def check_inventory(inventory: dict) -> None:
    for name in inventory:
        parts = PurePosixPath(name).parts
        forbidden = (
            any(part in {".env", "generated", "uploads", "output"} for part in parts)
            or bool(PRIVATE_DOC.fullmatch(parts[-1]))
            or name == "docs/assistant/EXECUTION_PLAN.md"
        )
        require(not forbidden, f"Forbidden release member: {name}")


def exact_files(directory: Path, names: set[str]) -> None:
    files = list(directory.iterdir())
    require({p.name for p in files} == names, "Unexpected release assets")
    require(all(p.is_file() and not p.is_symlink() for p in files), "Expected regular release files")


def canonical_archive(source: Path, sha: str, output: Path, *, compressed: bool = False) -> None:
    git(source, "archive", "--format=" + ("tar.gz" if compressed else "tar"),
        "--output=" + str(output.resolve()), sha)


def check_archives(source: Path, sha: str, tag: str, dist: Path) -> None:
    source_check(source, sha, tag)
    names = archive_paths(tag)
    with tempfile.TemporaryDirectory(prefix="angemedia-source-") as tmp:
        canonical = Path(tmp) / "canonical.tar"
        canonical_archive(source, sha, canonical)
        expected = archive_inventory(canonical)
        check_inventory(expected)
        require(archive_inventory(dist / names[0]) == expected, "Gateway archive differs from committed source")
        skill = archive_inventory(canonical, "skill")
        require(bool(skill) and "SKILL.md" in skill, "Missing skill content")
        require(archive_inventory(dist / names[1]) == skill, "Skill archive differs from committed source")


def package_skill(gateway: Path, output: Path) -> None:
    # A git archive of a bare tree uses the current time. Instead, derive the
    # skill archive from the commit archive, retaining member timestamps and
    # executable modes. Fixed gzip headers make interrupted uploads resumable.
    with tarfile.open(gateway, "r:*") as source, output.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as target:
                for member in source:
                    if not member.name.startswith("skill/"):
                        continue
                    name = member.name[len("skill/"):].rstrip("/")
                    if not name:
                        continue
                    entry = copy.copy(member)
                    entry.name = name
                    entry.pax_headers = dict(member.pax_headers)
                    entry.pax_headers.pop("path", None)
                    if member.isfile():
                        stream = source.extractfile(member)
                        require(stream is not None, "Unreadable skill archive member")
                        with stream:
                            target.addfile(entry, stream)
                    else:
                        target.addfile(entry)


def package(source: Path, sha: str, tag: str, dist: Path) -> None:
    source_check(source, sha, tag)
    dist.mkdir(parents=True, exist_ok=True)
    exact_files(dist, set())
    gateway, skill = archive_paths(tag)
    canonical_archive(source, sha, dist / gateway, compressed=True)
    check_inventory(archive_inventory(dist / gateway))
    package_skill(dist / gateway, dist / skill)
    check_archives(source, sha, tag, dist)


def expected_notes(source: Path, sha: str, tag: str, image: str, digest: str) -> str:
    require(bool(IMAGE.fullmatch(image)), "Invalid or absent Docker repository")
    require(bool(DIGEST.fullmatch(digest)), "Invalid or absent Docker index digest")
    return (
        canonical_notes(source, sha, tag) + "\n"
        + f"{RECEIPT_PREFIX}`{image}:{tag}` · `{image}@{digest}`\n"
    )


def checksums(tag: str, dist: Path) -> bytes:
    return "".join(f"{sha256_file(dist / name)}  {name}\n" for name in archive_paths(tag)).encode("ascii")


def prepare(source: Path, sha: str, tag: str, image: str, digest: str, dist: Path, notes: Path) -> None:
    body = expected_notes(source, sha, tag, image, digest)
    exact_files(dist, set(archive_paths(tag)))
    check_archives(source, sha, tag, dist)
    require(notes.read_text(encoding="utf-8") == canonical_notes(source, sha, tag), "Staged notes differ from committed changelog")
    (dist / "SHA256SUMS").write_bytes(checksums(tag, dist))
    notes.write_bytes(body.encode("utf-8"))
    verify(source, sha, tag, image, digest, dist, notes)


def verify(source: Path, sha: str, tag: str, image: str, digest: str, dist: Path, notes: Path) -> None:
    body = expected_notes(source, sha, tag, image, digest)
    exact_files(dist, {*archive_paths(tag), "SHA256SUMS"})
    require((dist / "SHA256SUMS").read_bytes() == checksums(tag, dist), "Release checksum mismatch")
    require(notes.read_text(encoding="utf-8") == body, "Release notes or image receipt differs from committed source")
    check_archives(source, sha, tag, dist)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("notes")
    p.add_argument("source", type=Path)
    p.add_argument("tag")
    p.add_argument("notes", type=Path)
    for name in ("package", "prepare", "verify"):
        p = commands.add_parser(name)
        p.add_argument("source", type=Path)
        p.add_argument("sha")
        p.add_argument("tag")
        if name != "package":
            p.add_argument("image")
            p.add_argument("digest")
        p.add_argument("dist", type=Path)
        if name != "package":
            p.add_argument("notes", type=Path)
    args = parser.parse_args()
    if args.command == "notes":
        text = canonical_notes(args.source, git(args.source, "rev-parse", "HEAD^{commit}"), args.tag)
        args.notes.write_bytes(text.encode("utf-8"))
    elif args.command == "package":
        package(args.source, args.sha, args.tag, args.dist)
    elif args.command == "prepare":
        prepare(args.source, args.sha, args.tag, args.image, args.digest, args.dist, args.notes)
    else:
        verify(args.source, args.sha, args.tag, args.image, args.digest, args.dist, args.notes)


if __name__ == "__main__":
    main()
