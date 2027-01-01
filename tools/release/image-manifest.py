"""Validate an OCI registry index and select its exact runnable image manifests."""
import json
import re
import sys

DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
IMAGE_TYPES = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}
ARCHITECTURES = ("amd64", "arm64")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def valid_digest(value: object) -> bool:
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def children(index: dict) -> dict[str, str]:
    require(index.get("schemaVersion") == 2 and index.get("mediaType") in INDEX_TYPES, "Expected schema-2 image index")
    manifests = index.get("manifests")
    require(isinstance(manifests, list) and manifests, "Missing index manifests")
    images = {}
    attestations = []
    seen = set()
    for entry in manifests:
        require(isinstance(entry, dict) and entry.get("mediaType") in IMAGE_TYPES, "Unexpected manifest descriptor")
        digest = entry.get("digest")
        require(valid_digest(digest) and digest not in seen, "Invalid or duplicate manifest digest")
        seen.add(digest)
        platform = entry.get("platform", {})
        os_name, arch = platform.get("os"), platform.get("architecture")
        annotations = entry.get("annotations", {})
        if os_name == arch == "unknown":
            subject = annotations.get("vnd.docker.reference.digest")
            require(annotations.get("vnd.docker.reference.type") == "attestation-manifest" and valid_digest(subject), "Not a recognized attestation")
            attestations.append(subject)
        else:
            require(os_name == "linux" and arch in ARCHITECTURES, "Unexpected manifest platform")
            require(arch not in images, "Duplicate image architecture")
            require(annotations.get("vnd.docker.reference.type") != "attestation-manifest", "Attestation claims a runnable platform")
            require(platform.get("variant", "") in ({"", "v8"} if arch == "arm64" else {""}), "Unexpected platform variant")
            images[arch] = digest
    require(all(subject in images.values() for subject in attestations), "Orphan attestation")
    return images


def child(manifest: dict, parent: str, arch: str) -> str:
    require(arch in ARCHITECTURES and valid_digest(parent), "Invalid requested child")
    if manifest.get("mediaType") in IMAGE_TYPES:
        # Direct manifest; caller still verifies actual image config and runtime.
        require(manifest.get("schemaVersion") == 2, "Expected schema-2 image manifest")
        return parent
    images = children(manifest)
    require(arch in images, "Requested platform absent")
    return images[arch]


def verify_config(config: dict, arch: str, revision: str) -> None:
    require(arch in ARCHITECTURES and SHA.fullmatch(revision) is not None, "Invalid config verifier input")
    require(config.get("os") == "linux" and config.get("architecture") == arch, "Registry child platform differs from manifest descriptor")
    require(config.get("config", {}).get("Labels", {}).get("org.opencontainers.image.revision") == revision,
            "Registry child was built from another commit")


def main() -> None:
    mode = sys.argv[1]
    manifest = json.load(sys.stdin)
    if mode == "children" and len(sys.argv) == 3:
        images = children(manifest)
        require(set(images) == set(ARCHITECTURES), "Expected exactly one amd64 and one arm64 image")
        for arch in ARCHITECTURES:
            print(images[arch])
    elif mode == "child" and len(sys.argv) == 4:
        print(child(manifest, sys.argv[2], sys.argv[3]))
    elif mode == "config" and len(sys.argv) == 4:
        verify_config(manifest, sys.argv[2], sys.argv[3])
    else:
        raise ValueError("Unrecognized manifest operation")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, AttributeError, KeyError, IndexError) as exc:
        sys.exit(f"Image manifest rejected: {exc}")
