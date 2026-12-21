from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "src"))

from migration_factory.live.tenant_scanner import (
    FABRIC_ADMIN_DOMAINS,
    PBI_ADMIN,
    TenantScanner,
)


def _resp(status: int, body: Any = None, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers, request=httpx.Request("GET", "https://test"))


class FakeAdminApi:
    def __init__(self, workspaces: list[dict[str, Any]], domains: list[dict[str, Any]] | None = None, domain_map: dict[str, list[str]] | None = None) -> None:
        self.workspaces = {ws["id"]: ws for ws in workspaces}
        self.domains = domains
        self.domain_map = domain_map or {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.scans: dict[str, list[str]] = {}
        self.status_calls: dict[str, int] = {}
        self.running_polls = 1
        self.modified_response: httpx.Response | None = None
        self.domains_status = 200

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append(("GET", url, kwargs))
        if url == f"{PBI_ADMIN}/modified":
            if self.modified_response is not None:
                return self.modified_response
            return _resp(200, [{"id": ws_id} for ws_id in self.workspaces])
        if url.startswith(f"{PBI_ADMIN}/scanStatus/"):
            scan_id = url.rsplit("/", 1)[1]
            self.status_calls[scan_id] = self.status_calls.get(scan_id, 0) + 1
            state = "Running" if self.status_calls[scan_id] <= self.running_polls else "Succeeded"
            return _resp(200, {"id": scan_id, "status": state})
        if url.startswith(f"{PBI_ADMIN}/scanResult/"):
            scan_id = url.rsplit("/", 1)[1]
            return _resp(200, {"workspaces": [self.workspaces[w] for w in self.scans[scan_id]]})
        if url == FABRIC_ADMIN_DOMAINS:
            if self.domains is None:
                return _resp(self.domains_status, {"errorCode": "Unauthorized", "message": "Caller is not a Fabric admin"})
            return _resp(200, {"domains": self.domains})
        if url.startswith(f"{FABRIC_ADMIN_DOMAINS}/") and url.endswith("/workspaces"):
            domain_id = url.split("/")[-2]
            return _resp(200, {"value": [{"id": w, "displayName": w} for w in self.domain_map.get(domain_id, [])]})
        raise AssertionError(f"unexpected GET {url}")

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append(("POST", url, kwargs))
        assert url == f"{PBI_ADMIN}/getInfo"
        scan_id = f"scan-{len(self.scans) + 1}"
        self.scans[scan_id] = list(kwargs["json"]["workspaces"])
        return _resp(202, {"id": scan_id, "status": "NotStarted"})


def _workspace(ws_id: str, datasets: list[dict[str, Any]] | None = None, reports: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"id": ws_id, "name": f"WS {ws_id}", "type": "Workspace", "state": "Active", "datasets": datasets or [], "reports": reports or []}


def _scanner(api: FakeAdminApi, sleeps: list[float] | None = None) -> TenantScanner:
    sink = sleeps if sleeps is not None else []
    return TenantScanner(lambda scope: "token", api, poll_interval_s=30.0, domains_min_interval_s=0.0, sleep=sink.append)


class TestTenantScanner(unittest.TestCase):
    def test_batches_over_100_workspaces_into_chunks_of_at_most_100(self) -> None:
        api = FakeAdminApi([_workspace(f"ws{i:03d}") for i in range(250)], domains=[])

        result = _scanner(api).scan()

        posts = [c for c in api.calls if c[0] == "POST"]
        self.assertEqual([len(c[2]["json"]["workspaces"]) for c in posts], [100, 100, 50])
        self.assertEqual(posts[0][2]["params"]["lineage"], "True")
        self.assertEqual(posts[0][2]["params"]["datasetSchema"], "True")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["totals"]["workspaces"], 250)

    def test_polls_scan_status_until_succeeded_waiting_between_polls(self) -> None:
        api = FakeAdminApi([_workspace("a")], domains=[])
        api.running_polls = 2
        sleeps: list[float] = []

        result = _scanner(api, sleeps).scan()

        self.assertEqual(api.status_calls, {"scan-1": 3})
        self.assertEqual(sleeps, [30.0, 30.0, 30.0])
        result_calls = [c for c in api.calls if "/scanResult/" in c[1]]
        self.assertEqual(len(result_calls), 1)
        self.assertEqual(result["totals"]["workspaces"], 1)

    def test_shared_semantic_model_appears_once_with_all_its_reports(self) -> None:
        api = FakeAdminApi(
            [
                _workspace(
                    "a",
                    datasets=[{"id": "m1", "name": "Sales", "configuredBy": "owner@contoso.com", "tables": [{"name": "F"}, {"name": "D"}]}],
                    reports=[
                        {"id": "r1", "name": "Sales Daily", "datasetId": "m1", "reportType": "PowerBIReport"},
                        {"id": "r2", "name": "Sales Monthly", "datasetId": "m1", "reportType": "PowerBIReport"},
                    ],
                ),
                _workspace("b", reports=[{"id": "r3", "name": "Exec", "datasetId": "m1", "datasetWorkspaceId": "a"}]),
            ],
            domains=[],
        )

        result = _scanner(api).scan()

        self.assertEqual(result["totals"], {"domains": 0, "workspaces": 2, "semanticModels": 1, "reports": 3})
        ws_a = next(w for w in result["domains"][0]["workspaces"] if w["id"] == "a")
        self.assertEqual(len(ws_a["semanticModels"]), 1)
        model = ws_a["semanticModels"][0]
        self.assertEqual((model["configuredBy"], model["tablesCount"]), ("owner@contoso.com", 2))
        self.assertEqual([r["id"] for r in model["reports"]], ["r1", "r2"])
        self.assertEqual([(r["id"], r["workspaceId"]) for r in model["crossWorkspaceReports"]], [("r3", "b")])
        ws_b = next(w for w in result["domains"][0]["workspaces"] if w["id"] == "b")
        self.assertEqual((ws_b["semanticModels"], ws_b["unboundReports"], ws_b["reportCount"]), ([], [], 1))

    def test_workspaces_without_a_domain_go_to_unassigned(self) -> None:
        api = FakeAdminApi(
            [_workspace("a"), _workspace("b")],
            domains=[{"id": "d1", "displayName": "Finance", "parentDomainId": None}],
            domain_map={"d1": ["a"]},
        )

        result = _scanner(api).scan()

        self.assertEqual(result["totals"]["domains"], 1)
        self.assertEqual(
            [(d["name"], d["isUnassigned"], [w["id"] for w in d["workspaces"]]) for d in result["domains"]],
            [("Finance", False, ["a"]), ("Unassigned", True, ["b"])],
        )

    def test_domains_api_refusal_puts_everything_under_unassigned_with_a_note(self) -> None:
        api = FakeAdminApi([_workspace("a"), _workspace("b")], domains=None)
        api.domains_status = 403

        result = _scanner(api).scan()

        self.assertEqual(result["status"], "ok")
        self.assertEqual([(d["name"], len(d["workspaces"])) for d in result["domains"]], [("Unassigned", 2)])
        self.assertTrue(any("Domains API unavailable (HTTP 403" in n for n in result["notes"]))

    def test_admin_api_403_returns_actionable_error_result(self) -> None:
        api = FakeAdminApi([_workspace("a")], domains=[])
        api.modified_response = _resp(403, {"error": {"code": "PowerBINotAuthorizedException", "message": "Unauthorized"}})

        result = _scanner(api).scan()

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"]["code"], "admin_api_forbidden")
        self.assertEqual(result["error"]["httpStatus"], 403)
        self.assertTrue(any("Service principals can access read-only admin APIs" in step for step in result["error"]["remediation"]))
        self.assertEqual(result["domains"], [])
        self.assertFalse(any(c[0] == "POST" for c in api.calls))


if __name__ == "__main__":
    unittest.main()
