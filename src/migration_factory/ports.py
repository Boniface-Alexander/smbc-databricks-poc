from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ModelBundle:
    model_id: str
    name: str
    tmsl_bim: dict[str, Any]
    tmdl_files: dict[str, str] = field(default_factory=dict)
    m_expressions: dict[str, str] = field(default_factory=dict)
    last_refresh_utc: str | None = None


@dataclass
class LayoutBundle:
    report_id: str
    name: str
    model_id: str
    layout_format: str  # PBIR_LEGACY | PBIR_ENHANCED | UNSUPPORTED
    report_json: dict[str, Any] | None = None
    pbir_parts: dict[str, Any] = field(default_factory=dict)
    static_resources: dict[str, bytes] = field(default_factory=dict)


@dataclass
class ArtifactReceipt:
    file_path: str
    filename: str
    byte_size: int
    sha256: str
    format: str  # pbit | tmdl_zip


class SourceExtractorPort(Protocol):
    def fetch_model(self, workspace_id: str, model_id: str) -> ModelBundle: ...
    def fetch_report_layout(self, workspace_id: str, report_id: str) -> LayoutBundle: ...


class PbitPackagerPort(Protocol):
    def build_pbit(
        self,
        model_bim: dict[str, Any],
        report_json: dict[str, Any],
        out_path: str,
        static_resources: dict[str, bytes] | None = None,
    ) -> ArtifactReceipt: ...

