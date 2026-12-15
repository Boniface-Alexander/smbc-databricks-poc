from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from migration_factory.models import ApprovalRecord, ManifestRecord, ManifestState


class GovernanceError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def canonicalize_json(payload: dict[str, Any]) -> str:
    """RFC 8785-compatible canonical JSON serialization for deterministic SHA-256 hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_manifest_hash(payload: dict[str, Any]) -> tuple[str, str]:
    canonical = canonicalize_json(payload)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return canonical, digest


def verify_approval_request(
    manifest: ManifestRecord,
    submitted_sha256: str,
    target_catalog: str,
    target_schema: str,
    approver: str,
    allow_self_approval: bool,
) -> None:
    if manifest.state != ManifestState.FROZEN:
        raise GovernanceError(
            "MANIFEST_INVALID_STATE",
            f"Manifest '{manifest.manifest_id}' is in state '{manifest.state}' and cannot be approved.",
            status_code=409,
        )
    if manifest.sha256 != submitted_sha256:
        raise GovernanceError(
            "MANIFEST_HASH_MISMATCH",
            "Submitted manifest SHA-256 does not match the frozen canonical manifest.",
            status_code=409,
        )
    if manifest.target_catalog != target_catalog or manifest.target_schema != target_schema:
        raise GovernanceError(
            "TARGET_MISMATCH",
            "Approval target catalog/schema does not match the frozen manifest target.",
            status_code=409,
        )
    if not allow_self_approval and approver.strip().lower() == manifest.created_by.strip().lower():
        raise GovernanceError(
            "SELF_APPROVAL_FORBIDDEN",
            "Separation of duties violation: manifest requester cannot approve their own manifest.",
            status_code=403,
        )


def verify_approval_for_run(manifest: ManifestRecord, approval: ApprovalRecord | None) -> None:
    if manifest.state == ManifestState.CONSUMED:
        raise GovernanceError(
            "MANIFEST_ALREADY_CONSUMED",
            "This approved manifest has already started a run and cannot be reused.",
            status_code=409,
        )
    if manifest.state != ManifestState.APPROVED or approval is None or approval.decision != "approved":
        raise GovernanceError(
            "APPROVAL_REQUIRED",
            "A valid, unexpired approval bound to the manifest SHA-256 is required before starting a run.",
            status_code=403,
        )
    now = datetime.now(timezone.utc)
    if approval.expires_at < now:
        raise GovernanceError(
            "APPROVAL_EXPIRED",
            "Manifest approval has expired (7-day limit); create and approve a new manifest.",
            status_code=410,
        )
    if approval.manifest_sha256 != manifest.sha256:
        raise GovernanceError(
            "HASH_MISMATCH",
            "Manifest hash no longer matches the approved digest; run blocked (fail closed).",
            status_code=409,
        )


def approval_expiry(days: int = 7) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)

