from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from migration_factory.ports import ArtifactReceipt

PBIT_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="json" ContentType="application/json" />
  <Default Extension="png" ContentType="image/png" />
  <Default Extension="svg" ContentType="image/svg+xml" />
  <Override PartName="/Version" ContentType="" />
  <Override PartName="/DataModelSchema" ContentType="" />
  <Override PartName="/Metadata" ContentType="" />
  <Override PartName="/Settings" ContentType="" />
  <Override PartName="/Report/Layout" ContentType="" />
</Types>
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class PurePythonPbitPackager:
    """
    Headless Linux .pbit builder requiring zero Windows / Power BI Desktop dependencies.
    Assembles UTF-16LE DataModelSchema (TMSL) + Report/Layout (PBIR-Legacy report.json)
    + StaticResources + boilerplate into a clean .pbit ZIP archive verified by SHA-256.
    """

    def build_pbit(
        self,
        model_bim: dict[str, Any],
        report_json: dict[str, Any],
        out_path: str,
        static_resources: dict[str, bytes] | None = None,
    ) -> ArtifactReceipt:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)

        metadata = {"version": 5, "autoCreatedRelationships": [], "createdFrom": "SemaBridge-Migration-Factory"}
        settings = {"Version": 4, "ReportSettings": {"UseStylableVisualContainerHeader": True}}

        with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", PBIT_CONTENT_TYPES_XML.encode("utf-8"))
            zf.writestr("Version", "1.28".encode("utf-16-le"))
            zf.writestr("DataModelSchema", json.dumps(model_bim, ensure_ascii=False).encode("utf-16-le"))
            zf.writestr("Report/Layout", json.dumps(report_json, ensure_ascii=False).encode("utf-16-le"))
            zf.writestr("Metadata", json.dumps(metadata).encode("utf-16-le"))
            zf.writestr("Settings", json.dumps(settings).encode("utf-16-le"))
            for res_path, res_bytes in (static_resources or {}).items():
                zf.writestr(res_path, res_bytes)

        # Verify ZIP integrity immediately
        with zipfile.ZipFile(dest, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise RuntimeError(f"Generated .pbit failed integrity check on member: {bad}")
            names = set(zf.namelist())
            if not {"DataModelSchema", "Report/Layout", "Version", "[Content_Types].xml"}.issubset(names):
                raise RuntimeError("Generated .pbit missing required Power BI template parts.")

        digest = sha256_file(dest)
        return ArtifactReceipt(
            file_path=str(dest),
            filename=dest.name,
            byte_size=dest.stat().st_size,
            sha256=digest,
            format="pbit",
        )

    def build_tmdl_bundle(self, tmdl_files: dict[str, str], out_path: str) -> ArtifactReceipt:
        """Packages Wave 1 sanitized .tmdl semantic model files into a content-addressed archive."""
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_path in sorted(tmdl_files):
                zf.writestr(rel_path, tmdl_files[rel_path].encode("utf-8"))
        digest = sha256_file(dest)
        return ArtifactReceipt(
            file_path=str(dest),
            filename=dest.name,
            byte_size=dest.stat().st_size,
            sha256=digest,
            format="tmdl_zip",
        )


class PbiToolsCorePackager:
    """
    Optional Linux packager backed by `pbi-tools.core compile -format PBIT`
    for TMDL-only sources where TMSL model.bim is not available.
    Falls back to PurePythonPbitPackager when `pbi-tools.core` is not installed.
    """

    def __init__(self, binary: str = "pbi-tools.core") -> None:
        self.binary = binary
        self._fallback = PurePythonPbitPackager()

    def is_available(self) -> bool:
        return shutil.which(self.binary) is not None

    def build_pbit(
        self,
        model_bim: dict[str, Any],
        report_json: dict[str, Any],
        out_path: str,
        static_resources: dict[str, bytes] | None = None,
    ) -> ArtifactReceipt:
        if not self.is_available():
            return self._fallback.build_pbit(model_bim, report_json, out_path, static_resources)

        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="pbitools_") as tmp:
            proj = Path(tmp)
            (proj / ".pbixproj.json").write_text(
                json.dumps({"version": "0.12", "mode": "Raw", "settings": {"model": {"serializationMode": "Raw"}}}),
                encoding="utf-8",
            )
            (proj / "Model").mkdir()
            (proj / "Model" / "database.json").write_text(json.dumps(model_bim), encoding="utf-8")
            (proj / "Report").mkdir()
            (proj / "Report" / "report.json").write_text(json.dumps(report_json), encoding="utf-8")
            subprocess.run(
                [self.binary, "compile", str(proj), str(dest), "-format", "PBIT", "-overwrite"],
                check=True,
                capture_output=True,
                text=True,
            )
        digest = sha256_file(dest)
        return ArtifactReceipt(
            file_path=str(dest),
            filename=dest.name,
            byte_size=dest.stat().st_size,
            sha256=digest,
            format="pbit",
        )

