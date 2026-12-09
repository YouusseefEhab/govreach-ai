"""Bounded media manifest checks for a quiesced synthetic recovery rehearsal."""

from app.creative_storage import AssetStore, LocalAssetStore


def build_manifest(rows, store: AssetStore):
    """Verify every sealed or recovery-unverified object before recording its immutable identity."""
    entries = []
    for key, digest, size in rows:
        if len(entries) >= 600:
            raise ValueError("Creative manifest exceeds the supported object limit")
        data = store.read(key, digest, size)
        entry = {"id": str(key), "sha256": digest, "bytes": size}
        if data[4:8] == b"ftyp":
            entry["mime_type"] = "video/mp4"
        entries.append(entry)
    return sorted(entries, key=lambda item: item["id"])


def verify_manifest(rows, store: AssetStore, expected):
    if build_manifest(rows, store) != expected:
        raise ValueError("Creative restore does not match the verified manifest")


def orphaned_keys(store: LocalAssetStore, catalog_keys):
    """Identify unowned blobs without deleting possible restoration evidence."""
    return store.inventory_keys() - set(catalog_keys)
