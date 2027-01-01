from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "src"))

from starlette.testclient import TestClient

from migration_factory.agent.gold_builder import plan_gold_build
from migration_factory.config import FactorySettings
from migration_factory.genie.two_wave_engine import TwoWaveGenieEngine, name_key, names_match
from migration_factory.manifest.governance import GovernanceError
from migration_factory.live.fabric_client import MinIntervalThrottle
from migration_factory.models import CheckStatus, ExecutionMode, ReadinessState, SelectionMode, SourceMode, TableMappingRule
from migration_factory.packager.pbit_builder import PurePythonPbitPackager
from migration_factory.rationalization.scoring import hash_actor_id
from migration_factory.sanitizer.clean_data import CleanDataSanitizer
from migration_factory.sanitizer.migration_flags import build_migration_flags
from migration_factory.service import MigrationFactoryService
from migration_factory.validation.parity_engine import classify_live_parity, compare_numeric_value, select_parity_measure


def _create_temp_pbip_git_mirror(root: Path) -> Path:
    """Creates a real PBIP Fabric Git mirror directory (TMSL model.bim + PBIR-Legacy report.json) for offline testing."""
    ws = root / "Treasury_Workspace"
    model_dir = ws / "Treasury_Model.SemanticModel"
    (model_dir / "definition").mkdir(parents=True, exist_ok=True)
    report_dir = ws / "Liquidity_Report.Report"
    report_dir.mkdir(parents=True, exist_ok=True)

    model_bim = {
        "name": "Treasury_Model",
        "compatibilityLevel": 1567,
        "model": {
            "tables": [
                {
                    "name": "Fact_Liquidity",
                    "columns": [{"name": "AsOfDate", "dataType": "dateTime"}, {"name": "AmountUSD", "dataType": "double"}],
                    "measures": [{"name": "Total Liquidity", "expression": "SUM('Fact_Liquidity'[AmountUSD])"}],
                    "partitions": [
                        {
                            "name": "Fact_Liquidity",
                            "source": {"type": "m", "expression": ['let Source = Databricks.Catalogs("adb-1.azuredatabricks.net") in Source']},
                        }
                    ],
                },
                {
                    "name": "LocalDateTable_12345",
                    "isHidden": True,
                    "columns": [{"name": "Date", "dataType": "dateTime"}],
                },
            ],
            "relationships": [
                {"name": "rel_date", "fromTable": "Fact_Liquidity", "fromColumn": "AsOfDate", "toTable": "LocalDateTable_12345", "toColumn": "Date"}
            ],
        },
    }
    (model_dir / "model.bim").write_text(json.dumps(model_bim), encoding="utf-8")
    (model_dir / "definition" / "model.tmdl").write_text("model Treasury_Model\n\tculture: en-US\n", encoding="utf-8")

    (report_dir / "definition.pbir").write_text(
        json.dumps({"version": "1.0", "datasetReference": {"byPath": {"path": "../Treasury_Model.SemanticModel"}}}),
        encoding="utf-8",
    )
    (report_dir / "report.json").write_text(
        json.dumps({"id": 0, "sections": [{"id": 0, "displayName": "Executive Overview", "visualContainers": [{"x": 0, "y": 0}]}]}),
        encoding="utf-8",
    )
    return root


class TestMigrationFactoryLivePipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="mf_live_test_")
        base = Path(self.tmp.name)
        self.git_mirror = _create_temp_pbip_git_mirror(base / "fabric_git_mirror")
        self.settings = FactorySettings(
            env="dev",
            storage_backend="sqlite",
            sqlite_path=str(base / "test.db"),
            staging_root=str(base / "staging"),
            release_git_dir=str(base / "release"),
            allow_self_approval=False,
            history_enabled=False,
        )
        self.settings.enforce_security_invariants()
        self.svc = MigrationFactoryService(self.settings)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_clean_startup_has_zero_mocked_data(self) -> None:
        self.assertEqual(len(self.svc.list_accounts()), 0)
        self.assertEqual(len(self.svc.list_projects()), 0)

    def test_actor_hashing_and_parity_tolerances(self) -> None:
        h1 = hash_actor_id("User@Bank.com", "salt-x")
        h2 = hash_actor_id("user@bank.com ", "salt-x")
        self.assertEqual(h1, h2)
        from datetime import date

        from migration_factory.rationalization.usage import aggregate_report_usage

        usage = aggregate_report_usage(
            [
                {"ReportId": "RPT-1", "UserId": "User@Bank.com", "CreationTime": "2026-12-15T09:00:00Z"},
                {"ReportId": "rpt-1", "UserId": "user@bank.com ", "CreationTime": "2026-12-10T09:00:00Z"},
                {"ReportId": "rpt-1", "UserId": "other@bank.com", "CreationTime": "2026-11-25T09:00:00Z"},
                {"ReportId": "rpt-1", "UserId": "old@bank.com", "CreationTime": "2026-10-01T09:00:00Z"},
            ],
            "salt-x",
            date(2026, 12, 16),
        )
        self.assertEqual(
            usage,
            {"rpt-1": {"report_id": "rpt-1", "views_28d": 3, "unique_viewers_28d": 2, "days_since_last_view": 1, "trend_ratio": 0.6667}},
        )
        self.assertNotIn("bank.com", json.dumps(usage))
        self.assertTrue(compare_numeric_value(100.00, 100.009, "currency")[0])
        self.assertFalse(compare_numeric_value(100.00, 100.05, "currency")[0])
        self.assertTrue(compare_numeric_value(None, None, "currency")[0])
        self.assertFalse(compare_numeric_value(None, 0.0, "currency")[0])

        self.assertEqual(select_parity_measure("total liquidity", ["Other KPI", "Total Liquidity"]), "Total Liquidity")
        self.assertIsNone(select_parity_measure("Total Liquidity", ["Other KPI"]))
        self.assertIsNone(select_parity_measure("", ["Other KPI"]))

        status, _, diffs = classify_live_parity("Total Liquidity", 100.00, 100.004)
        self.assertEqual(status, CheckStatus.PASS)
        self.assertEqual(diffs[0]["status"], "pass")
        status, _, diffs = classify_live_parity("Total Liquidity", 100.00, 250.00)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertEqual(diffs[0]["status"], "fail")
        status, summary, diffs = classify_live_parity("Total Liquidity", None, 250.00, "no Power BI measure named 'x'")
        self.assertEqual(status, CheckStatus.REVIEW)
        self.assertIn("Not compared", summary)
        self.assertIsNone(diffs[0]["pbi"])
        self.assertEqual(classify_live_parity("Total Liquidity", 100.00, None)[0], CheckStatus.REVIEW)

        throttle = MinIntervalThrottle(0.05)
        self.assertEqual(throttle.wait(), 0)
        self.assertGreater(throttle.wait(), 0.03)

    def test_end_to_end_real_pbip_git_mirror_two_wave_and_pbit_packaging(self) -> None:
        # 1. Save real Fabric Git Mirror account into Fernet Vault
        git_acc = self.svc.save_account(
            account_id="",
            name="Local PBIP Git Mirror",
            plugin_id="fabric_git",
            auth_mode="local_path",
            config={"local_repo_path": str(self.git_mirror)},
            secrets={"git_token": "ghp_secret_token_4321"},
            actor="engineer@bank.com",
            correlation_id="req_1",
        )
        self.assertEqual(git_acc.masked_secrets["git_token"], "••••••••4321")

        # 2. Test live connection & workspace discovery
        test_res = self.svc.test_account(git_acc.account_id, "engineer@bank.com", "req_2")
        self.assertEqual(test_res["status"], "connected")

        disc = self.svc.discover_endpoint_resources("fabric_git", "workspaces", git_acc.account_id, {})
        self.assertEqual(disc["options"][0]["value"], "Treasury_Workspace")

        # 3. Create project bound to real workspace
        proj = self.svc.create_project(
            name="Treasury Migration",
            source_mode=SourceMode.FABRIC_GIT,
            selection_mode=SelectionMode.WORKSPACE,
            source_account_id=git_acc.account_id,
            source_workspace_id="Treasury_Workspace",
            source_workspace_name="Treasury_Workspace",
            target_catalog="prod_gold",
            target_schema="treasury_migrated",
            staging_volume_path="/Volumes/prod_gold/treasury_migrated/staging",
            dim_date_table="prod_gold.common.dim_date",
            actor="engineer@bank.com",
            correlation_id="req_3",
        )

        # 4. Run real pre-flight sanitization (strips LocalDateTable_12345)
        pf = self.svc.evaluate_preflight(proj.project_id)
        self.assertEqual(pf["summary"]["total_reports"], 1)
        self.assertEqual(pf["reports"][0]["readiness"], ReadinessState.READY.value)
        self.assertTrue(any(f["code"] == "AUTO_DATE_STRIPPED" for f in pf["reports"][0]["findings"]))

        with self.assertRaises(GovernanceError) as usage_err:
            self.svc.sync_usage(proj.project_id, "engineer@bank.com", "req_usage_1")
        self.assertEqual(usage_err.exception.code, "USAGE_NEEDS_LIVE_FABRIC")
        self.svc.repo.save_usage(proj.project_id, {"synced_at": "2026-12-16T00:00:00Z", "window_days": 28, "reports": {}})
        unused = self.svc.evaluate_preflight(proj.project_id)["reports"][0]
        self.assertEqual((unused["readiness"], unused["usage"]["views_28d"]), (ReadinessState.RETIRE_CANDIDATE.value, 0))
        self.assertTrue(any(f["code"] == "ZERO_USAGE_RETIRE_CANDIDATE" for f in unused["findings"]))
        viewed = {"report_id": "liquidity_report", "views_28d": 40, "unique_viewers_28d": 9, "days_since_last_view": 1, "trend_ratio": 0.5}
        self.svc.repo.save_usage(proj.project_id, {"synced_at": "2026-12-16T00:00:00Z", "window_days": 28, "reports": {"liquidity_report": viewed}})
        used = self.svc.evaluate_preflight(proj.project_id)["reports"][0]
        self.assertEqual((used["readiness"], used["usage"]["views_28d"], used["usage"]["confidence"]), (ReadinessState.READY.value, 40, "High"))

        # 5. Freeze manifest + enforce separation of duties
        mf = self.svc.freeze_manifest(proj.project_id, ["Liquidity_Report"], "engineer@bank.com", "req_4")
        with self.assertRaises(GovernanceError) as ctx:
            self.svc.approve_manifest(mf.manifest_id, mf.sha256, mf.target_catalog, mf.target_schema, "engineer@bank.com", "self", "req_5")
        self.assertEqual(ctx.exception.code, "SELF_APPROVAL_FORBIDDEN")

        approved, _ = self.svc.approve_manifest(mf.manifest_id, mf.sha256, mf.target_catalog, mf.target_schema, "approver@bank.com", "ok", "req_6")
        self.assertEqual(approved.state.value, "approved")

        # 6. Start Run -> Single-Wait stages standalone report (.pbit without LocalDateTable_12345!) immediately in 1 pass
        run = self.svc.start_run(mf.manifest_id, "engineer@bank.com", "idem_live_1", "req_7")
        self.assertEqual(run.current_wave, 2)
        self.assertEqual(len(run.batches), 1)
        self.assertIn("Single-Pass BI Migration", run.batches[0].generated_prompt)
        pbit_item = next(i for i in run.items if i.asset_type == "report")
        assert pbit_item.artifact_path is not None
        with zipfile.ZipFile(pbit_item.artifact_path, "r") as zf:
            schema = json.loads(zf.read("DataModelSchema").decode("utf-16-le"))
            table_names = [t["name"] for t in schema["model"]["tables"]]
            self.assertIn("Fact_Liquidity", table_names)
            self.assertNotIn("LocalDateTable_12345", table_names)
            layout = json.loads(zf.read("Report/Layout").decode("utf-16-le"))
            self.assertEqual(layout["sections"][0]["displayName"], "Executive Overview")

        # 7. Test Pre-Deploy Snapshot + Stage Revert + Full Rollback
        self.svc.repo.save_rollback_snapshot(
            run_id=run.run_id,
            item_id=pbit_item.item_id,
            asset_type="dashboard",
            display_name="Liquidity_Report",
            target_object_id="01f1_test_dashboard_id",
            action_taken="created",
        )
        snaps = self.svc.list_rollback_snapshots(run.run_id)
        self.assertEqual(len(snaps), 1)
        self.assertFalse(snaps[0]["rolled_back"])

        rev_w2 = self.svc.rollback_run(run.run_id, "wave2", "engineer@bank.com", "req_9")
        self.assertEqual(rev_w2["run"]["state"], "wave2_awaiting_operator")
        self.assertTrue(self.svc.list_rollback_snapshots(run.run_id)[0]["rolled_back"])

        full_rb = self.svc.rollback_run(run.run_id, "full_rollback", "engineer@bank.com", "req_11")
        self.assertEqual(full_rb["run"]["state"], "rolled_back")

    def test_shared_model_bulk_batching_single_wait_and_tooltip_filtering(self) -> None:
        # Create 5 reports sharing 1 semantic model (plus a hidden Tooltip page that must be filtered out)
        bulk_root = Path(self.tmp.name) / "pbip_bulk"
        ws = bulk_root / "Bulk_Workspace"
        model_dir = ws / "Enterprise_Sales.SemanticModel"
        model_dir.mkdir(parents=True)
        (model_dir / "model.bim").write_text(
            json.dumps(
                {
                    "model": {
                        "tables": [
                            {
                                "name": "SalesFact",
                                "columns": [{"name": "Region", "dataType": "string"}, {"name": "Amount", "dataType": "double"}],
                                "measures": [{"name": "Total Sales", "expression": "SUM(SalesFact[Amount])"}],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        report_names = [f"Sales_Report_{i}" for i in range(1, 6)]
        for rname in report_names:
            rdir = ws / f"{rname}.Report"
            rdir.mkdir(parents=True)
            (rdir / "definition.pbir").write_text(
                json.dumps({"datasetReference": {"byPath": {"path": "../Enterprise_Sales.SemanticModel"}}}),
                encoding="utf-8",
            )
            if rname == "Sales_Report_5":
                continue
            (rdir / "report.json").write_text(
                json.dumps(
                    {
                        "sections": [
                            {"displayName": "Overview", "width": 1280, "height": 720, "visualContainers": []},
                            {"displayName": "Tooltip", "width": 320, "height": 240, "visualContainers": []},
                        ]
                    }
                ),
                encoding="utf-8",
            )

        pbir_def = ws / "Sales_Report_5.Report" / "definition"
        pbir_files = {
            "report.json": {"themeCollection": {"baseTheme": {"name": "CY24SU06"}}},
            "pages/pages.json": {"pageOrder": ["p_overview", "p_hidden"], "activePageName": "p_overview"},
            "pages/p_overview/page.json": {"name": "p_overview", "displayName": "Regional Overview", "width": 1280, "height": 720},
            "pages/p_hidden/page.json": {"name": "p_hidden", "displayName": "Helper", "visibility": "HiddenInViewMode"},
            "pages/p_overview/visuals/v_bar/visual.json": {
                "name": "v_bar",
                "position": {"x": 40, "y": 60, "z": 0, "width": 600, "height": 320},
                "visual": {
                    "visualType": "clusteredBarChart",
                    "query": {
                        "queryState": {
                            "Category": {
                                "projections": [
                                    {
                                        "field": {"Column": {"Expression": {"SourceRef": {"Entity": "SalesFact"}}, "Property": "Region"}},
                                        "queryRef": "SalesFact.Region",
                                    }
                                ]
                            },
                            "Y": {
                                "projections": [
                                    {
                                        "field": {"Measure": {"Expression": {"SourceRef": {"Entity": "SalesFact"}}, "Property": "Total Sales"}},
                                        "queryRef": "SalesFact.Total Sales",
                                    }
                                ]
                            },
                        }
                    },
                },
            },
        }
        for rel, doc in pbir_files.items():
            (pbir_def / rel).parent.mkdir(parents=True, exist_ok=True)
            (pbir_def / rel).write_text(json.dumps(doc), encoding="utf-8")

        git_acc = self.svc.save_account(
            account_id="",
            name="Bulk Git Mirror",
            plugin_id="fabric_git",
            auth_mode="local_mirror",
            config={"local_repo_path": str(bulk_root)},
            secrets={},
            actor="engineer@bank.com",
            correlation_id="req_bulk_1",
        )
        proj = self.svc.create_project(
            name="Bulk 5-Report Shared Model",
            execution_mode=ExecutionMode.GENIE_TWO_WAVE,
            source_mode=SourceMode.FABRIC_GIT,
            selection_mode=SelectionMode.WORKSPACE,
            source_account_id=git_acc.account_id,
            source_workspace_id="Bulk_Workspace",
            source_workspace_name="Bulk_Workspace",
            target_catalog="prod_gold",
            target_schema="sales_bulk",
            dim_date_table="prod_gold.common.dim_date",
            actor="engineer@bank.com",
            correlation_id="req_bulk_2",
        )
        mf = self.svc.freeze_manifest(proj.project_id, report_names, "engineer@bank.com", "req_bulk_3")
        self.svc.approve_manifest(mf.manifest_id, mf.sha256, mf.target_catalog, mf.target_schema, "approver@bank.com", "ok", "req_bulk_4")

        # Single-Wait stages Step A (1 shared model batch) + Step B (3 dashboard batches of 2+2+1) in ONE call!
        run = self.svc.start_run(mf.manifest_id, "engineer@bank.com", "idem_bulk_1", "req_bulk_5", batch_size=2)
        wave1_batches = [b for b in run.batches if b.wave == 1]
        wave2_batches = [b for b in run.batches if b.wave == 2]
        self.assertEqual(len(wave1_batches), 1)
        self.assertEqual(len(wave2_batches), 3)
        self.assertEqual([len(b.artifact_files) for b in wave2_batches], [2, 2, 1])

        pbir_item = next(i for i in run.items if i.display_name == "Sales_Report_5")
        self.assertEqual(pbir_item.state, "handed_off")
        with zipfile.ZipFile(pbir_item.artifact_path, "r") as zf:
            converted = json.loads(zf.read("Report/Layout").decode("utf-16-le"))
        self.assertEqual([s["displayName"] for s in converted["sections"]], ["Regional Overview", "Helper"])
        self.assertEqual(json.loads(converted["sections"][1]["config"])["visibility"], 1)
        bar = converted["sections"][0]["visualContainers"][0]
        bar_visual = json.loads(bar["config"])["singleVisual"]
        self.assertEqual((bar["x"], bar["width"], bar_visual["visualType"]), (40, 600, "clusteredBarChart"))
        self.assertEqual(bar_visual["prototypeQuery"]["From"], [{"Name": "s", "Entity": "SalesFact", "Type": 0}])
        self.assertEqual(
            bar_visual["prototypeQuery"]["Select"],
            [
                {"Column": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Region"}, "Name": "SalesFact.Region"},
                {"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Total Sales"}, "Name": "SalesFact.Total Sales"},
            ],
        )
        self.assertEqual(bar_visual["projections"]["Y"], [{"queryRef": "SalesFact.Total Sales"}])
        self.assertIn("clusteredBarChart", wave2_batches[2].generated_prompt)
        self.assertNotIn("Helper", wave2_batches[2].generated_prompt)

        # Verify Tooltip page is filtered out of generated /importBI prompt
        self.assertNotIn("Page 'Tooltip'", wave2_batches[0].generated_prompt)
        self.assertIn("Step B", wave2_batches[0].generated_prompt)

        # Verify progress payload & 1-click reconcile_all_batches
        prog = self.svc.get_run_progress(run.run_id)
        self.assertEqual(prog["status"], "ready")
        self.assertEqual(prog["percent"], 100)
        self.assertTrue(prog["has_shared_model"])
        self.assertEqual(prog["batches_ready"], 4)

        from unittest.mock import MagicMock

        self.assertEqual(self.settings.default_batch_size, 50)
        tampered = next(i for i in run.items if i.display_name == "Sales_Report_1")
        with open(tampered.artifact_path, "ab") as fh:
            fh.write(b"tampered")
        fake_dbx = MagicMock()
        fake_dbx.list_tables.return_value = []
        fake_dbx.list_lakeview_dashboards.return_value = [
            {"dashboard_id": "d2", "display_name": "Sales_Report_2", "update_time": "2026-12-16T00:00:00Z"},
            {"dashboard_id": "d3", "display_name": "Sales_Report_3 old copy", "update_time": "2026-12-15T00:00:00Z"},
        ]
        orig_dbx = self.svc._databricks_client
        self.svc._databricks_client = lambda _p: fake_dbx  # type: ignore[method-assign]
        try:
            reconciled = self.svc.reconcile_all_batches(run.run_id, "engineer@bank.com", "all verified", "req_bulk_6")
        finally:
            self.svc._databricks_client = orig_dbx  # type: ignore[method-assign]
        self.assertTrue(all(b.state == "validated" for b in reconciled.batches))

        items_by_name = {i.display_name: i for i in reconciled.items if i.asset_type == "report"}
        self.assertEqual((items_by_name["Sales_Report_2"].state, items_by_name["Sales_Report_2"].target_object_id), ("validated", "d2"))
        self.assertEqual((items_by_name["Sales_Report_3"].state, items_by_name["Sales_Report_3"].target_object_id), ("validation_review", None))
        evidence = self.svc.repo.list_validation_results(run.run_id)
        by_item_check = {(e.item_id, e.check_code): e for e in evidence}
        self.assertIn("Similar: Sales_Report_3 old copy", by_item_check[(items_by_name["Sales_Report_3"].item_id, "V2")].summary)
        self.assertEqual(by_item_check[(tampered.item_id, "V1")].status, CheckStatus.FAIL)
        self.assertEqual(by_item_check[(items_by_name["Sales_Report_2"].item_id, "V1")].status, CheckStatus.PASS)
        self.assertTrue(all(e.status == CheckStatus.PASS for e in evidence if e.check_code == "V1" and e.item_id != tampered.item_id))
        self.assertEqual(reconciled.state.value, "completed_with_exceptions")

    def test_direct_automated_mode_skips_wave1_manual_step_and_completes_in_one_shot(self) -> None:
        git_acc = self.svc.save_account(
            account_id="",
            name="Local Git Mirror Auto",
            plugin_id="fabric_git",
            auth_mode="local_path",
            config={"local_repo_path": str(self.git_mirror)},
            secrets={},
            actor="engineer@bank.com",
            correlation_id="req_auto_1",
        )
        proj = self.svc.create_project(
            name="Direct Automated Wave",
            execution_mode=ExecutionMode.DIRECT_AUTOMATED,
            source_mode=SourceMode.FABRIC_GIT,
            selection_mode=SelectionMode.WORKSPACE,
            source_account_id=git_acc.account_id,
            source_workspace_id="Treasury_Workspace",
            source_workspace_name="Treasury_Workspace",
            target_catalog="prod_gold",
            target_schema="treasury_migrated",
            dim_date_table="prod_gold.common.dim_date",
            actor="engineer@bank.com",
            correlation_id="req_auto_2",
        )
        mf = self.svc.freeze_manifest(proj.project_id, ["Liquidity_Report"], "engineer@bank.com", "req_auto_3")
        self.svc.approve_manifest(mf.manifest_id, mf.sha256, mf.target_catalog, mf.target_schema, "approver@bank.com", "ok", "req_auto_4")

        # Direct automated mode skips wave1_awaiting_operator and completes immediately in Wave 2 with validation evidence
        run = self.svc.start_run(mf.manifest_id, "engineer@bank.com", "idem_auto_1", "req_auto_5")
        self.assertEqual(run.current_wave, 2)
        self.assertEqual(run.state.value, "completed")
        self.assertEqual(len(run.batches), 1)
        self.assertEqual(run.batches[0].wave, 2)
        self.assertGreaterEqual(len(self.svc.repo.list_validation_results(run.run_id)), 2)

        from unittest.mock import MagicMock, patch

        from migration_factory.live.databricks_client import LiveDatabricksClient

        self.assertFalse(self.settings.publish_embed_credentials)
        created = MagicMock(status_code=201)
        created.json.return_value = {"dashboard_id": "dash_1", "display_name": "Liquidity"}
        with patch("migration_factory.live.databricks_client.httpx.post", return_value=created) as posted:
            LiveDatabricksClient({"host": "adb-1.azuredatabricks.net"}, {"access_token": "t"}).deploy_lakeview_dashboard(
                "Liquidity", "{}", "/sql/1.0/warehouses/wh1"
            )
        publish_call = next(c for c in posted.call_args_list if c.args[0].endswith("/published"))
        self.assertEqual(publish_call.kwargs["json"], {"embed_credentials": False, "warehouse_id": "wh1"})

    def test_pdf_attachment_visual_spec_and_lakeview_colors(self) -> None:
        from migration_factory.packager.lvdash_builder import build_lvdash_from_pbit
        from migration_factory.packager.visual_spec import extract_visual_spec_from_pbit

        # Build a PBIP mirror with colored visuals
        pbip_root = Path(self.tmp.name) / "pbip_colors"
        ws = pbip_root / "Color_Workspace"
        model_dir = ws / "Sales_Model.SemanticModel"
        report_dir = ws / "Sales_Exec.Report"
        model_dir.mkdir(parents=True)
        report_dir.mkdir(parents=True)
        (model_dir / "model.bim").write_text(
            json.dumps(
                {
                    "model": {
                        "tables": [
                            {
                                "name": "SalesFact",
                                "columns": [{"name": "Region", "dataType": "string"}, {"name": "Amount", "dataType": "double"}],
                                "measures": [{"name": "Total Sales", "expression": "SUM(SalesFact[Amount])"}],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        (report_dir / "definition.pbir").write_text(
            json.dumps({"datasetReference": {"byPath": {"path": "../Sales_Model.SemanticModel"}}}),
            encoding="utf-8",
        )
        (report_dir / "report.json").write_text(
            json.dumps(
                {
                    "sections": [
                        {
                            "displayName": "Executive",
                            "width": 1280,
                            "height": 720,
                            "visualContainers": [
                                {
                                    "x": 10,
                                    "y": 20,
                                    "width": 600,
                                    "height": 340,
                                    "config": json.dumps(
                                        {
                                            "singleVisual": {
                                                "visualType": "barChart",
                                                "prototypeQuery": {
                                                    "From": [{"Name": "s", "Entity": "SalesFact"}],
                                                    "Select": [
                                                        {"Column": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Region"}, "Name": "SalesFact.Region"},
                                                        {"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Total Sales"}, "Name": "SalesFact.Total Sales"},
                                                    ],
                                                },
                                                "objects": {
                                                    "dataPoint": [
                                                        {"properties": {"fill": {"solid": {"color": {"expr": {"Literal": {"Value": "'#D9593D'"}}}}}}},
                                                        {"properties": {"fill": {"solid": {"color": {"expr": {"Literal": {"Value": "'#212C4C'"}}}}}}},
                                                    ]
                                                },
                                            }
                                        }
                                    ),
                                }
                            ],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        git_acc = self.svc.save_account(
            account_id="",
            name="Color Git Mirror",
            plugin_id="fabric_git",
            auth_mode="local_mirror",
            config={"local_repo_path": str(pbip_root)},
            secrets={},
            actor="engineer@bank.com",
            correlation_id="req_clr_1",
        )
        proj = self.svc.create_project(
            name="Color Test Project",
            execution_mode=ExecutionMode.GENIE_TWO_WAVE,
            source_mode=SourceMode.FABRIC_GIT,
            selection_mode=SelectionMode.WORKSPACE,
            source_account_id=git_acc.account_id,
            source_workspace_id="Color_Workspace",
            source_workspace_name="Color_Workspace",
            target_catalog="prod_gold",
            target_schema="sales_migrated",
            dim_date_table="prod_gold.common.dim_date",
            actor="engineer@bank.com",
            correlation_id="req_clr_2",
        )
        for page_no in (1, 2):
            (ws / f"Sales_Exec_p{page_no}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([page_no]))
        mf = self.svc.freeze_manifest(proj.project_id, ["Sales_Exec"], "engineer@bank.com", "req_clr_3")
        self.svc.approve_manifest(mf.manifest_id, mf.sha256, mf.target_catalog, mf.target_schema, "approver@bank.com", "ok", "req_clr_4")

        run = self.svc.start_run(mf.manifest_id, "engineer@bank.com", "idem_clr_1", "req_clr_5")
        wave2_batch = next(b for b in run.batches if b.wave == 2)
        wave2_item = next(i for i in run.items if i.batch_id == wave2_batch.batch_id)
        self.assertIsNotNone(wave2_item.artifact_path)

        staged_shots = wave2_batch.artifact_files[0]["screenshot_paths"]
        self.assertEqual([p.rsplit("/", 2)[-2:] for p in staged_shots], [["screenshots", "sales_exec_page01.png"], ["screenshots", "sales_exec_page02.png"]])
        for shot in staged_shots:
            self.assertIn(shot, wave2_batch.generated_prompt)
        self.assertIn("Validate each dashboard's layout and numbers", wave2_batch.generated_prompt)

        # Verify visual_spec extraction & Lakeview color palette injection
        vspec = extract_visual_spec_from_pbit(wave2_item.artifact_path, report_name="Sales_Exec")
        self.assertIn("#D9593D", vspec["color_palette"])
        self.assertIn("#212C4C", vspec["color_palette"])
        self.assertEqual(vspec["visual_type_counts"].get("barChart"), 1)

        lvdash = json.loads(
            build_lvdash_from_pbit(
                pbit_path=wave2_item.artifact_path,
                display_name="Sales_Exec",
                target_catalog="prod_gold",
                target_schema="sales_migrated",
            )
        )
        self.assertIn("#D9593D", lvdash["uiSettings"]["theme"]["visualizationColors"])
        # Horizontal barChart maps quantitative measure to x and categorical dimension to y
        bar_widget = next(w["widget"] for w in lvdash["pages"][0]["layout"] if w["widget"].get("spec", {}).get("widgetType") == "bar")
        self.assertEqual(bar_widget["spec"]["encodings"]["x"]["scale"]["type"], "quantitative")
        self.assertEqual(bar_widget["spec"]["encodings"]["y"]["scale"]["type"], "categorical")

        # Attach manual PDF and verify prompt + ZIP bundling
        import io

        import pypdfium2 as pdfium

        pdf_doc = pdfium.PdfDocument.new()
        pdf_doc.new_page(640, 360)
        pdf_doc.new_page(640, 360)
        pdf_buffer = io.BytesIO()
        pdf_doc.save(pdf_buffer)
        fake_pdf = pdf_buffer.getvalue()
        run = self.svc.attach_pdf_to_item(run.run_id, wave2_item.item_id, fake_pdf, "engineer@bank.com", "req_clr_7")
        w2_after = next(b for b in run.batches if b.wave == 2)
        self.assertIn("sales_exec.pdf", w2_after.generated_prompt)
        self.assertIn("#D9593D", w2_after.generated_prompt)
        rendered_shots = next(af for af in w2_after.artifact_files if af["item_id"] == wave2_item.item_id)["screenshot_paths"]
        self.assertEqual([p.rsplit("/", 1)[-1] for p in rendered_shots], ["sales_exec_page01.png", "sales_exec_page02.png"])
        self.assertIn(rendered_shots[1], w2_after.generated_prompt)

        zpath = self.svc.build_batch_zip(run.run_id, w2_after.batch_id)
        with zipfile.ZipFile(zpath, "r") as zf:
            names = set(zf.namelist())
        self.assertIn("sales_exec.pbit", names)
        self.assertIn("sales_exec.pdf", names)
        self.assertIn("sales_exec_visual_spec.json", names)
        self.assertIn("screenshots/sales_exec_page02.png", names)

        validation = self.svc.get_item_validation_report(run.run_id, wave2_item.item_id)
        polish = validation["genie_polish_prompt"]
        self.assertIn("Edit the existing draft dashboard in place", polish)
        self.assertIn("Reference — the Power BI report page by page", polish)
        self.assertIn("After each edit, re-open the saved dashboard and confirm the setting is in its JSON", polish)
        self.assertIn(f"- `{rendered_shots[0]}`", polish)

        from migration_factory.packager.page_description import describe_page_images, page_descriptions_block, page_descriptions_reference

        seen: list[int] = []

        def _fake_vision(_system: str, _user: str, urls: list[str]) -> str:
            seen.append(len(urls))
            if len(seen) == 2:
                raise RuntimeError("HTTP 429")
            return "Card 'This Year Sales' shows $22M\nPie (no hole), labels value (percent)"

        descriptions = describe_page_images([b"png-1", b"png-2"], _fake_vision, max_workers=1)
        self.assertEqual(descriptions, ["Card 'This Year Sales' shows $22M\nPie (no hole), labels value (percent)", "(page not described: HTTP 429)"])
        block = page_descriptions_block("Sales Exec", descriptions, ["Overview", "Detail"])
        self.assertIn("Page 1 'Overview':\n        Card 'This Year Sales' shows $22M\n        Pie (no hole), labels value (percent)", block)
        self.assertIn("Page 2 'Detail':\n        (page not described: HTTP 429)", block)
        self.assertEqual(page_descriptions_block("Sales Exec", []), "")
        self.assertIn("read `/Volumes/c/s/v/sales_exec_pages.md`", page_descriptions_reference("Sales Exec", "/Volumes/c/s/v/sales_exec_pages.md"))
        positional = page_descriptions_block("Sales & Returns", ["Header: Skateboard Store, cards ...", "Header: Skateboard Store, map ..."], ["Net Sales", "Returns"])
        self.assertIn("Page 1 'Net Sales':\n        Header: Skateboard Store, cards", positional)
        self.assertIn("Page 2 'Returns':\n        Header: Skateboard Store, map", positional)
        by_title = page_descriptions_block(
            "Store Sales",
            ["Title: STORE SALES REPORT New Stores ...", "Title: STORE SALES REPORT Store Sales Overview ..."],
            ["Store Sales Overview", "New Stores", "District Monthly Sales"],
        )
        self.assertLess(by_title.index("Page 1 'Store Sales Overview':\n        Title: STORE SALES REPORT Store Sales Overview"), by_title.index("Page 2 'New Stores':\n        Title: STORE SALES REPORT New Stores"))
        self.assertIn("Page 1 '", polish)
        self.assertIn("Save every dashboard in the workspace folder `/Workspace/Shared/bi-migration-factory`", w2_after.generated_prompt)

        self.assertEqual(validation["execution_mode"]["code"], "workspace_importbi")
        security = self.svc.get_item_security_checks(run.run_id, wave2_item.item_id)
        by_code = {c["code"]: c["status"] for c in security["checks"]}
        self.assertEqual(by_code["STALE_SOURCE"], "pass")
        self.assertEqual(by_code["SIGNOFF"], "review")
        self.svc.signoff_item_security(run.run_id, wave2_item.item_id, "security@bank.com", "verified", "req_clr_sec")
        signed = {c["code"]: c for c in self.svc.get_item_security_checks(run.run_id, wave2_item.item_id)["checks"]}
        self.assertEqual((signed["SIGNOFF"]["status"], signed["SIGNOFF"]["signoff"]["actor"]), ("pass", "security@bank.com"))

        pack_name, pack = self.svc.build_evidence_pack(run.run_id, wave2_item.item_id)
        self.assertTrue(pack_name.startswith("evidence_pack_sales_exec_"))
        with zipfile.ZipFile(io.BytesIO(pack)) as zf:
            pack_names = set(zf.namelist())
            pack_manifest = json.loads(zf.read("manifest.json"))
        self.assertTrue({"validation_report.json", "security_checks.json", "audit_events.json", "source/sales_exec.pbit"} <= pack_names)
        self.assertEqual(set(pack_manifest["files"]), pack_names - {"manifest.json"})

        from unittest.mock import MagicMock

        fake_dbx = MagicMock()
        fake_dbx.host = "dbc.example.com"
        fake_dbx.list_lakeview_dashboards.return_value = [
            {"dashboard_id": "a" * 32, "display_name": "SalesExec", "create_time": "2026-12-18T09:00:00Z", "lifecycle_state": "ACTIVE"}
        ]
        fake_dbx.get_lakeview_dashboard.return_value = {"update_time": "2026-12-21T10:00:00Z"}
        self.svc._databricks_client = lambda _p: fake_dbx  # type: ignore[method-assign]
        synced = self.svc.live_sync_status(run.run_id, "2026-12-21T09:59:00Z")
        self.assertEqual((synced["synced"], synced["total"], synced["percent"]), (1, 1, 100))
        self.assertEqual(synced["items"][0]["url"], f"https://dbc.example.com/dashboardsv3/{'a' * 32}")
        waiting = self.svc.live_sync_status(run.run_id, "2026-12-21T10:05:00Z")
        self.assertEqual((waiting["synced"], waiting["items"][0]["synced"]), (0, False))

    def test_direct_automated_compiles_metric_view_and_binds_dashboard(self) -> None:
        from migration_factory.packager.lvdash_builder import build_lvdash_from_pbit, card_measures_by_title
        from migration_factory.packager.metric_view_builder import build_metric_view_from_pbit

        pbip_root = Path(self.tmp.name) / "pbip_direct_mv"
        ws = pbip_root / "Direct_MV_Workspace"
        model_dir = ws / "Sales_Model.SemanticModel"
        report_dir = ws / "Sales_Exec.Report"
        model_dir.mkdir(parents=True)
        report_dir.mkdir(parents=True)
        (model_dir / "model.bim").write_text(
            json.dumps(
                {
                    "model": {
                        "tables": [
                            {
                                "name": "SalesFact",
                                "columns": [
                                    {"name": "ProductID", "dataType": "int64"},
                                    {"name": "Revenue", "dataType": "double"},
                                    {"name": "Units", "dataType": "int64"},
                                ],
                                "measures": [
                                    {"name": "Total Revenue", "expression": "SUM(SalesFact[Revenue])"},
                                    {"name": "Total Units", "expression": "SUM(SalesFact[Units])"},
                                    {"name": "Avg Price", "expression": "DIVIDE([Total Revenue], [Total Units])"},
                                ],
                            },
                            {
                                "name": "Product",
                                "columns": [
                                    {"name": "ProductID", "dataType": "int64"},
                                    {"name": "CategoryID", "dataType": "int64"},
                                    {"name": "ProductName", "dataType": "string"},
                                ],
                            },
                            {
                                "name": "Category",
                                "columns": [
                                    {"name": "CategoryID", "dataType": "int64"},
                                    {"name": "CategoryName", "dataType": "string"},
                                ],
                            },
                        ],
                        "relationships": [
                            {"fromTable": "SalesFact", "fromColumn": "ProductID", "toTable": "Product", "toColumn": "ProductID"},
                            {"fromTable": "Product", "fromColumn": "CategoryID", "toTable": "Category", "toColumn": "CategoryID"},
                        ],
                    }
                }
            ),
            encoding="utf-8",
        )
        (report_dir / "definition.pbir").write_text(
            json.dumps({"datasetReference": {"byPath": {"path": "../Sales_Model.SemanticModel"}}}),
            encoding="utf-8",
        )
        (report_dir / "report.json").write_text(
            json.dumps(
                {
                    "sections": [
                        {
                            "displayName": "Overview",
                            "width": 1280,
                            "height": 720,
                            "visualContainers": [
                                {
                                    "x": 10,
                                    "y": 10,
                                    "width": 300,
                                    "height": 140,
                                    "config": json.dumps(
                                        {
                                            "singleVisual": {
                                                "visualType": "card",
                                                "prototypeQuery": {
                                                    "From": [{"Name": "s", "Entity": "SalesFact"}],
                                                    "Select": [
                                                        {"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Total Revenue"}, "Name": "SalesFact.Total Revenue"}
                                                    ],
                                                },
                                                "vcObjects": {"title": [{"properties": {"text": {"expr": {"Literal": {"Value": "'Revenue (All Channels)'"}}}}}]},
                                            }
                                        }
                                    ),
                                },
                                {
                                    "x": 10,
                                    "y": 180,
                                    "width": 600,
                                    "height": 340,
                                    "config": json.dumps(
                                        {
                                            "singleVisual": {
                                                "visualType": "barChart",
                                                "prototypeQuery": {
                                                    "From": [
                                                        {"Name": "s", "Entity": "SalesFact"},
                                                        {"Name": "c", "Entity": "Category"},
                                                    ],
                                                    "Select": [
                                                        {"Column": {"Expression": {"SourceRef": {"Source": "c"}}, "Property": "CategoryName"}, "Name": "Category.CategoryName"},
                                                        {"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Avg Price"}, "Name": "SalesFact.Avg Price"},
                                                    ],
                                                },
                                            }
                                        }
                                    ),
                                },
                            ],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        git_acc = self.svc.save_account(
            account_id="",
            name="Local Git Mirror MV",
            plugin_id="fabric_git",
            auth_mode="local_path",
            config={"local_repo_path": str(pbip_root)},
            secrets={},
            actor="engineer@bank.com",
            correlation_id="req_mv_0",
        )
        proj = self.svc.create_project(
            name="Direct MV Test",
            execution_mode=ExecutionMode.DIRECT_AUTOMATED,
            source_mode=SourceMode.FABRIC_GIT,
            selection_mode=SelectionMode.WORKSPACE,
            source_account_id=git_acc.account_id,
            source_workspace_id="Direct_MV_Workspace",
            source_workspace_name="Direct_MV_Workspace",
            target_catalog="prod_gold",
            target_schema="sales_migrated",
            dim_date_table="prod_gold.common.dim_date",
            actor="engineer@bank.com",
            correlation_id="req_mv_1",
        )
        mf = self.svc.freeze_manifest(proj.project_id, ["Sales_Exec"], "engineer@bank.com", "req_mv_3")
        self.svc.approve_manifest(mf.manifest_id, mf.sha256, mf.target_catalog, mf.target_schema, "approver@bank.com", "ok", "req_mv_4")

        run = self.svc.start_run(mf.manifest_id, "engineer@bank.com", "idem_mv_1", "req_mv_5")
        # Direct Automated run should create both a semantic_model (Metric View) item and a report item
        mv_items = [i for i in run.items if i.asset_type == "semantic_model"]
        rep_items = [i for i in run.items if i.asset_type == "report"]
        self.assertEqual(len(mv_items), 1)
        self.assertEqual(len(rep_items), 1)
        self.assertTrue((mv_items[0].target_object_id or "").startswith("prod_gold.sales_migrated.mv_"))
        ev_list = self.svc.repo.list_validation_results(run.run_id)
        self.assertTrue(any(e.check_code == "V3" for e in ev_list))

        # Verify generated SQL DDL & YAML structure (including nested snowflake join & DIVIDE ratio!)
        mv_sql_path = Path(mv_items[0].artifact_path or "")
        self.assertTrue(mv_sql_path.exists())
        ddl = mv_sql_path.read_text(encoding="utf-8")
        self.assertIn("CREATE OR REPLACE VIEW", ddl)
        self.assertIn("WITH METRICS", ddl)
        self.assertIn("LANGUAGE YAML", ddl)
        self.assertIn("version: 1.1", ddl)
        self.assertIn("dim_product.dim_category.CategoryName", ddl)
        self.assertIn("try_divide(MEASURE(`Total Revenue`), MEASURE(`Total Units`))", ddl)

        # Verify Lakeview compiler binds both KPI card & bar chart directly to MEASURE(...) on the Metric View
        mv_spec = build_metric_view_from_pbit(
            view_base_name="Sales_Model",
            target_catalog="prod_gold",
            target_schema="sales_migrated",
            pbit_path=rep_items[0].artifact_path,
        )
        self.assertIsNotNone(mv_spec)
        assert mv_spec is not None
        self.assertEqual(card_measures_by_title(rep_items[0].artifact_path or ""), {"revenue (all channels)": "Total Revenue"})
        lvdash = json.loads(
            build_lvdash_from_pbit(
                pbit_path=rep_items[0].artifact_path or "",
                display_name="Sales_Exec",
                target_catalog="prod_gold",
                target_schema="sales_migrated",
                metric_view=mv_spec,
            )
        )
        all_sql = "\n".join("\n".join(ds.get("queryLines") or []) for ds in lvdash["datasets"])
        self.assertIn(f"FROM {mv_spec.fqn}", all_sql)
        self.assertIn("MEASURE(`Total Revenue`)", all_sql)
        self.assertIn("MEASURE(`Avg Price`)", all_sql)

        # Verify DABs release export picks up the compiled Metric View DDL
        from unittest.mock import MagicMock

        from migration_factory.live.fabric_client import LiveFabricClient

        parity_dbx = MagicMock()
        parity_dbx.execute_sql.side_effect = lambda _hp, sql, *_a, **_k: (
            [{"dim": "Widgets", "val": 25.0}] if "GROUP BY" in sql.upper() else [{"kpi": 500.0}]
        )
        live_fabric = LiveFabricClient({}, {})
        live_fabric.list_reports = MagicMock(return_value=[{"report_id": rep_items[0].source_id, "model_id": "ds_1"}])  # type: ignore[method-assign]
        live_fabric.execute_dax = MagicMock(
            side_effect=[
                [{"[val]": 500.0}],
                [{"[CategoryName]": "Widgets", "[val]": 25.0}],
                [{"[val]": 900.0}],
                [{"[CategoryName]": "Widgets", "[val]": 40.0}],
            ]
        )  # type: ignore[method-assign]
        originals = (self.svc._databricks_client, self.svc._source_client, self.svc._resolve_report_data_schema)
        self.svc._databricks_client = lambda _p: parity_dbx  # type: ignore[method-assign]
        self.svc._resolve_report_data_schema = lambda *_a, **_k: ("sales_migrated", [], {}, "")  # type: ignore[method-assign]
        try:
            not_compared = [e for e in self.svc.run_live_parity_check(run.run_id, "engineer@bank.com", "req_par_1") if e.check_code == "V4"]
            self.assertEqual([(e.status, e.diffs[0]["pbi"]) for e in not_compared], [(CheckStatus.REVIEW, None)])
            self.assertIn("Not compared", not_compared[0].summary)

            self.svc._source_client = lambda _p: ("fabric", live_fabric, {})  # type: ignore[method-assign]
            self.svc.run_live_parity_check(run.run_id, "engineer@bank.com", "req_par_2")
            self.svc.run_live_parity_check(run.run_id, "engineer@bank.com", "req_par_3")
        finally:
            self.svc._databricks_client, self.svc._source_client, self.svc._resolve_report_data_schema = originals  # type: ignore[method-assign]
        dax_queries = [c.args[2] for c in live_fabric.execute_dax.call_args_list]
        self.assertEqual(
            dax_queries,
            [
                'EVALUATE ROW("val", [Total Revenue])',
                'EVALUATE TOPN(25, SUMMARIZECOLUMNS(\'Category\'[CategoryName], "val", [Avg Price]), [val], DESC)',
                'EVALUATE ROW("val", [Total Revenue])',
                'EVALUATE TOPN(25, SUMMARIZECOLUMNS(\'Category\'[CategoryName], "val", [Avg Price]), [val], DESC)',
            ],
        )
        all_ev = self.svc.repo.list_validation_results(run.run_id)
        compared_kpi = [e for e in all_ev if e.check_code == "V4" and e.pbi_query]
        compared_chart = [e for e in all_ev if e.check_code == "V4_CHART" and e.pbi_query]
        self.assertEqual(sorted(e.status for e in compared_kpi), [CheckStatus.FAIL, CheckStatus.PASS])
        self.assertEqual(sorted(e.status for e in compared_chart), [CheckStatus.FAIL, CheckStatus.PASS])

        with self.assertRaises(GovernanceError) as ctx:
            self.svc.promote_run(run.run_id, "engineer@bank.com", "req_mv_6_blocked")
        self.assertEqual(ctx.exception.code, "PROMOTION_BLOCKED_BY_FAILED_CHECKS")

        promo = self.svc.promote_run(
            run.run_id,
            "engineer@bank.com",
            "req_mv_6",
            force_override=True,
            override_reason="Expected parity mismatch in unit test",
        )
        exported_mv_files = [f for f in promo["exported_files"] if "/metric_views/" in f.replace("\\", "/") and f.endswith(".sql")]
        bundle_yaml = Path(next(f for f in promo["exported_files"] if f.endswith("databricks.yml"))).read_text(encoding="utf-8")
        self.assertIn(f"name: bi-migration-release-{run.run_id}", bundle_yaml)
        self.assertIn("file_path: ./dashboards/sales_exec.lvdash.json", bundle_yaml)
        self.assertIn(f"path: ./metric_views/{Path(exported_mv_files[0]).name}", bundle_yaml)
        self.assertTrue(exported_mv_files)
        self.assertIn("WITH METRICS", Path(exported_mv_files[0]).read_text(encoding="utf-8"))

    def test_data_availability_advisor_classifies_ready_missing_cols_and_missing_tables(self) -> None:
        from unittest.mock import MagicMock

        pbip_root = Path(self.tmp.name) / "pbip_avail"
        ws = pbip_root / "Avail_Workspace"
        for mname, tables in [
            (
                "Model_Ready",
                [
                    {
                        "name": "SalesFact",
                        "columns": [
                            {"name": "ProductID", "dataType": "int64"},
                            {"name": "Revenue", "dataType": "double"},
                            {"name": "Date", "dataType": "dateTime"},
                            {"name": "Margin %", "dataType": "double"},
                        ],
                    },
                    {"name": "Measures Only", "columns": [], "measures": [{"name": "Total", "expression": "SUM(SalesFact[Revenue])"}]},
                ],
            ),
            ("Model_Cols", [{"name": "SalesFact", "columns": [{"name": "ProductID", "dataType": "int64"}, {"name": "MissingCol", "dataType": "double"}]}]),
            ("Model_Tbls", [{"name": "MissingTable", "columns": [{"name": "Id", "dataType": "int64"}]}]),
        ]:
            mdir = ws / f"{mname}.SemanticModel"
            rdir = ws / f"Rep_{mname}.Report"
            mdir.mkdir(parents=True)
            rdir.mkdir(parents=True)
            roles = [{"name": "RegionManager"}] if mname == "Model_Ready" else []
            page_total = 16 if mname == "Model_Ready" else 1
            (mdir / "model.bim").write_text(json.dumps({"model": {"tables": tables, "roles": roles}}), encoding="utf-8")
            (rdir / "definition.pbir").write_text(
                json.dumps({"datasetReference": {"byPath": {"path": f"../{mname}.SemanticModel"}}}),
                encoding="utf-8",
            )
            (rdir / "report.json").write_text(
                json.dumps({"sections": [{"displayName": f"P{n}", "visualContainers": []} for n in range(1, page_total + 1)]}),
                encoding="utf-8",
            )

        git_acc = self.svc.save_account(
            account_id="",
            name="Avail Git",
            plugin_id="fabric_git",
            auth_mode="local_path",
            config={"local_repo_path": str(pbip_root)},
            secrets={},
            actor="engineer@bank.com",
            correlation_id="req_av_0",
        )
        proj = self.svc.create_project(
            name="Availability Advisor Test",
            execution_mode=ExecutionMode.GENIE_TWO_WAVE,
            source_mode=SourceMode.FABRIC_GIT,
            selection_mode=SelectionMode.WORKSPACE,
            source_account_id=git_acc.account_id,
            source_workspace_id="Avail_Workspace",
            source_workspace_name="Avail_Workspace",
            target_catalog="prod_gold",
            target_schema="sales_analytics",
            dim_date_table="prod_gold.common.dim_date",
            actor="engineer@bank.com",
            correlation_id="req_av_1",
        )

        fake_dbx = MagicMock()
        gold_schema = {"sales_fact": [("ProductID", "BIGINT"), ("Revenue", "STRING"), ("COL_DATE", "TIMESTAMP"), ("MARGIN_PCT", "DOUBLE")]}
        fake_dbx.check_table_data.return_value = {
            "prod_gold.sales_analytics.sales_fact": {"row_status": "has_rows", "has_rows": True, "last_altered": "2020-01-01T00:00:00Z", "error": None}
        }
        catalogs = {
            "prod_gold": {"sales_analytics": gold_schema, "other_schema": {"missing_table": [("Id", "BIGINT")]}},
            "prod_bronze": {"raw": {"sales_fact": [("ProductID", "BIGINT"), ("MissingCol", "DOUBLE")]}},
        }
        fake_dbx.list_schema_table_columns.side_effect = lambda catalog, schema: gold_schema if catalog == "prod_gold" else {}
        fake_dbx.list_catalog_table_columns.side_effect = lambda catalog: catalogs[catalog]
        orig_fn = self.svc._databricks_client
        self.svc._databricks_client = lambda _p: fake_dbx  # type: ignore[method-assign]
        try:
            res = self.svc.check_data_availability(proj.project_id, scope="schema")
        finally:
            self.svc._databricks_client = orig_fn  # type: ignore[method-assign]

        self.assertEqual(res["summary"]["total_checked"], 3)
        self.assertEqual(res["summary"]["ready"], 1)
        self.assertEqual(res["summary"]["missing_columns"], 1)
        self.assertEqual(res["summary"]["missing_tables"], 1)
        by_name = {r["report_name"]: r for r in res["reports"]}
        self.assertTrue(by_name["Rep_Model_Ready"]["can_proceed"])
        self.assertEqual(by_name["Rep_Model_Cols"]["status"], "missing_columns")
        self.assertFalse(by_name["Rep_Model_Cols"]["can_proceed"])
        self.assertEqual(by_name["Rep_Model_Cols"]["missing_columns"], 1)
        self.assertEqual(by_name["Rep_Model_Tbls"]["status"], "missing_tables")
        self.assertFalse(by_name["Rep_Model_Tbls"]["can_proceed"])
        self.assertEqual(by_name["Rep_Model_Tbls"]["missing_tables"], 1)
        self.assertEqual([(m["table"], m["column"]) for m in by_name["Rep_Model_Ready"]["type_mismatches"]], [("SalesFact", "Revenue")])
        self.assertEqual(
            by_name["Rep_Model_Ready"]["data_quality"],
            {"tables_checked": 1, "populated": 1, "empty": 0, "unknown": 0, "stale": 1, "max_age_days": 7, "type_mismatches": 1},
        )
        self.assertEqual({m["model_name"]: m["status"] for m in res["semantic_models"]}, {"Model_Ready": "ready", "Model_Cols": "missing_columns", "Model_Tbls": "missing_tables"})
        self.assertEqual(
            [(i["gap"], i["unlocks"], i["affects"]) for i in res["remediation_impact"]],
            [("MissingTable", 1, 1), ("SalesFact.MissingCol", 1, 1)],
        )
        mapping_checks = self.svc.mapping_type_checks(proj.project_id)
        self.assertEqual(mapping_checks[f"{by_name['Rep_Model_Ready']['model_id']}|salesfact"]["status"], "incompatible")
        ready_model = by_name["Rep_Model_Ready"]["model_id"]
        suggested = TableMappingRule(
            source_model_id=ready_model, pbi_table="SalesFact", uc_catalog="prod_gold", uc_schema="sales_analytics", uc_table="sales_fact_v2",
            match_method="ai_suggested", confidence=0.72, approval_status="approved",
        )
        saved = self.svc.update_mappings(proj.project_id, [suggested], "engineer@bank.com", "req_map_1")
        self.assertEqual((saved[0].approval_status, saved[0].confidence), ("pending", 0.72))
        approved = self.svc.decide_mapping(proj.project_id, ready_model, "SalesFact", "approved", "lead@bank.com", "req_map_2")
        self.assertEqual((approved[0].approval_status, approved[0].decided_by), ("approved", "lead@bank.com"))
        manual = self.svc.update_mappings(proj.project_id, [approved[0].model_copy(update={"uc_table": "sales_fact", "match_method": "manual"})], "engineer@bank.com", "req_map_3")
        self.assertEqual((manual[0].match_method, manual[0].approval_status), ("manual", "approved"))
        with self.assertRaises(GovernanceError):
            self.svc.decide_mapping(proj.project_id, ready_model, "SalesFact", "maybe", "lead@bank.com", "req_map_4")
        resuggested = self.svc.update_mappings(
            proj.project_id, [manual[0].model_copy(update={"uc_table": "sales_fact_v3", "match_method": "ai_suggested", "approval_status": "approved"})], "agent", "req_map_5"
        )
        self.assertEqual(resuggested[0].approval_status, "pending")

        self.assertEqual(by_name["Rep_Model_Ready"]["page_count"], 16)
        self.assertEqual(
            [f["code"] for f in by_name["Rep_Model_Ready"]["migration_flags"]],
            ["DASHBOARD_PAGE_LIMIT_EXCEEDED", "RLS_ROLES_NOT_MIGRATED"],
        )
        self.assertEqual(by_name["Rep_Model_Cols"]["migration_flags"], [])
        self.assertEqual(res["sensitivity_label_scan"], "unavailable")
        self.assertEqual(
            [f["code"] for f in build_migration_flags(page_count=51, premium_per_user=True, sensitivity_label_id="lbl-1", rls_roles=[])],
            ["DASHBOARD_PAGE_LIMIT_EXCEEDED", "PDF_EXPORT_PAGE_LIMIT_EXCEEDED", "PREMIUM_PER_USER_NO_AUTO_EXPORT", "SENSITIVITY_LABEL_PRESENT"],
        )
        self.assertEqual(build_migration_flags(page_count=None, premium_per_user=False, sensitivity_label_id=None, rls_roles=[]), [])

        self.assertFalse(res["medallion_configured"])
        self.assertEqual({n: r["verdict"] for n, r in by_name.items()}, {"Rep_Model_Ready": "green", "Rep_Model_Cols": "unknown", "Rep_Model_Tbls": "unknown"})

        self.svc.update_project_configuration(
            proj.project_id,
            {"silver_locations": "prod_silver.sales", "bronze_locations": ["prod_bronze"]},
            "engineer@bank.com",
            "req_av_layers",
        )
        self.svc._databricks_client = lambda _p: fake_dbx  # type: ignore[method-assign]
        try:
            triaged = self.svc.check_data_availability(proj.project_id, scope="schema")
        finally:
            self.svc._databricks_client = orig_fn  # type: ignore[method-assign]
        triaged_by_name = {r["report_name"]: r for r in triaged["reports"]}
        self.assertEqual(
            {n: (r["verdict"], r["path"], r["wave"]) for n, r in triaged_by_name.items()},
            {"Rep_Model_Ready": ("green", 1, 1), "Rep_Model_Cols": ("amber", 2, 2), "Rep_Model_Tbls": ("red", 3, 3)},
        )
        self.assertEqual((triaged["summary"]["green"], triaged["summary"]["amber"], triaged["summary"]["red"]), (1, 1, 1))
        partial_table = triaged_by_name["Rep_Model_Cols"]["tables"][0]
        self.assertEqual((partial_table["base_layer"], partial_table["base_table"]), ("bronze", "prod_bronze.raw.sales_fact"))
        self.assertEqual([c.get("base_column") for c in partial_table["columns"] if not c["available"]], ["MissingCol"])
        self.assertEqual(triaged["etl_checklist"], [{"pbi_table": "MissingTable", "columns": ["Id"], "reports": ["Rep_Model_Tbls"]}])
        self.assertEqual(
            triaged["amber_groups"],
            [{"pbi_table": "SalesFact", "base_layer": "bronze", "base_table": "prod_bronze.raw.sales_fact", "reports": ["Rep_Model_Cols"]}],
        )
        self.assertFalse(triaged_by_name["Rep_Model_Cols"]["can_proceed"])

        def _deploy_view(ddl: str, _warehouse: str = "") -> tuple[bool, str]:
            gold_schema["sales_fact_rpt"] = [("product_id", "BIGINT"), ("missing_col", "DOUBLE")]
            return True, "created"

        def _drop_view(_fqn: str) -> tuple[bool, str]:
            gold_schema.pop("sales_fact_rpt")
            return True, "dropped"

        fake_dbx.describe_query.return_value = ["product_id", "missing_col"]
        fake_dbx.show_create_object.return_value = None
        fake_dbx.deploy_metric_view.side_effect = _deploy_view
        fake_dbx.drop_view.side_effect = _drop_view
        self.svc._databricks_client = lambda _p: fake_dbx  # type: ignore[method-assign]
        try:
            plans = self.svc.agent.propose(proj.project_id, "engineer@bank.com", "req_gld_1")
            self.assertEqual(len(plans), 1)
            plan = plans[0]
            self.assertEqual((plan["state"], plan["target_fqn"], plan["needs_mapping"]), ("proposed", "prod_gold.sales_analytics.sales_fact_rpt", True))
            self.assertEqual(
                plan["ddl_sql"],
                "CREATE OR REPLACE VIEW prod_gold.sales_analytics.sales_fact_rpt AS\n"
                "SELECT\n  b.ProductID AS product_id,\n  b.MissingCol AS missing_col\nFROM prod_bronze.raw.sales_fact AS b",
            )
            self.assertEqual(plan["reports"], ["Rep_Model_Cols"])

            with self.assertRaises(GovernanceError) as not_approved:
                self.svc.agent.apply(plan["plan_id"], "engineer@bank.com", "req_gld_2")
            self.assertEqual(not_approved.exception.code, "GOLD_BUILD_NOT_APPROVED")
            with self.assertRaises(GovernanceError) as self_approval:
                self.svc.agent.approve(plan["plan_id"], "engineer@bank.com", "req_gld_3")
            self.assertEqual(self_approval.exception.code, "SELF_APPROVAL_FORBIDDEN")
            self.svc.agent.approve(plan["plan_id"], "approver@bank.com", "req_gld_4")

            applied = self.svc.agent.apply(plan["plan_id"], "engineer@bank.com", "req_gld_5")
            self.assertEqual((applied["plan"]["state"], applied["verdicts"]), ("applied", {"Rep_Model_Cols": "green"}))
            after_build = self.svc.check_data_availability(proj.project_id, scope="schema")
            self.assertEqual(
                {r["report_name"]: r["verdict"] for r in after_build["reports"]},
                {"Rep_Model_Ready": "green", "Rep_Model_Cols": "green", "Rep_Model_Tbls": "red"},
            )

            rolled_back = self.svc.agent.rollback(plan["plan_id"], "engineer@bank.com", "req_gld_6")
            self.assertEqual((rolled_back["plan"]["state"], rolled_back["verdicts"]), ("rolled_back", {"Rep_Model_Cols": "amber"}))
        finally:
            self.svc._databricks_client = orig_fn  # type: ignore[method-assign]

        margin_table = {"columns": [{"name": "Amount", "dataType": "double"}, {"name": "Margin", "dataType": "double", "expression": "[Amount] - [Cost]"}]}
        margin_args = {
            "pbi_table": "SalesFact",
            "model_table": margin_table,
            "required_columns": ["Amount", "Margin"],
            "base_table": "prod_bronze.raw.sales_fact",
            "base_layer": "bronze",
            "base_columns": [("amount", "STRING"), ("cost", "DOUBLE")],
            "gold_catalog": "prod_gold",
            "gold_schema": "sales_analytics",
            "existing_gold_table": None,
        }
        without_model = plan_gold_build(**margin_args, chat_model=None)
        self.assertEqual(without_model.target_fqn, "prod_gold.sales_analytics.sales_fact")
        self.assertEqual([(c.alias, c.expression, c.origin) for c in without_model.columns], [("amount", "CAST(b.amount AS DOUBLE)", "cast")])
        self.assertEqual([u["name"] for u in without_model.unresolved], ["Margin"])

        asked: list[str] = []

        def _fake_model(_system: str, user: str) -> str:
            asked.append(user)
            return 'Here you go: {"columns": [{"name": "Margin", "expression": "b.amount - b.cost", "explanation": "Amount minus cost"}], "unresolved": []}'

        with_model = plan_gold_build(**margin_args, chat_model=_fake_model)
        self.assertEqual([(c.alias, c.expression, c.origin) for c in with_model.columns][1], ("margin", "b.amount - b.cost", "model"))
        self.assertEqual(with_model.unresolved, [])
        self.assertIn('"dax_expression": "[Amount] - [Cost]"', asked[0])
        unsafe = plan_gold_build(
            **margin_args,
            chat_model=lambda _s, _u: '{"columns": [{"name": "Margin", "expression": "1; DROP TABLE x"}], "unresolved": []}',
        )
        self.assertEqual([u["name"] for u in unsafe.unresolved], ["Margin"])

        # Verify freeze_manifest strictly enforces Ready-only migration
        with self.assertRaises(GovernanceError) as ctx:
            self.svc.freeze_manifest(proj.project_id, ["Rep_Model_Cols", "Rep_Model_Tbls"], "engineer@bank.com", "req_av_blk")
        self.assertEqual(ctx.exception.code, "DATA_AVAILABILITY_BLOCKED")

        mf_ready = self.svc.freeze_manifest(
            proj.project_id,
            ["Rep_Model_Ready", "Rep_Model_Cols", "Rep_Model_Tbls"],
            "engineer@bank.com",
            "req_av_ok",
        )
        self.assertEqual(mf_ready.report_ids, ["Rep_Model_Ready"])

        # Now run Full Catalog scan — Rep_Model_Tbls should match `other_schema.missing_table` and become ready!
        self.svc._databricks_client = lambda _p: fake_dbx  # type: ignore[method-assign]
        try:
            cat_res = self.svc.check_data_availability(proj.project_id, scope="catalog")
        finally:
            self.svc._databricks_client = orig_fn  # type: ignore[method-assign]

        self.assertEqual(cat_res["scope"], "catalog")
        self.assertEqual(cat_res["summary"]["ready"], 2)
        cat_by_name = {r["report_name"]: r for r in cat_res["reports"]}
        self.assertTrue(cat_by_name["Rep_Model_Tbls"]["can_proceed"])
        self.assertEqual(cat_by_name["Rep_Model_Tbls"]["matched_schema"], "other_schema")
        self.assertIn("other_schema", cat_res["available_uc_tables"])

        # Verify persisted availability survives a simulated server restart & routes matched_schema into /importBI prompt
        self.svc._availability_cache.clear()
        saved = self.svc.get_saved_availability(proj.project_id)
        self.assertIsNotNone(saved)
        real_preflight = self.svc.evaluate_preflight

        def _gold_view_preflight(project_id: str) -> dict:
            pf = real_preflight(project_id)
            for r in pf["reports"]:
                if r["report_id"] == "Rep_Model_Tbls":
                    r["readiness"] = "needs_gold_view"
            return pf

        self.svc.evaluate_preflight = _gold_view_preflight  # type: ignore[method-assign]
        try:
            mf_mixed = self.svc.freeze_manifest(proj.project_id, ["Rep_Model_Ready", "Rep_Model_Tbls"], "engineer@bank.com", "req_av_gold_mixed")
            with self.assertRaises(GovernanceError) as gold_ctx:
                self.svc.freeze_manifest(proj.project_id, ["Rep_Model_Tbls"], "engineer@bank.com", "req_av_gold_only")
        finally:
            self.svc.evaluate_preflight = real_preflight  # type: ignore[method-assign]
        self.assertEqual(mf_mixed.report_ids, ["Rep_Model_Ready"])
        self.assertEqual(gold_ctx.exception.code, "M_QUERY_GOLD_VIEW_REQUIRED")
        mf_tbls =self.svc.freeze_manifest(proj.project_id, ["Rep_Model_Tbls"], "engineer@bank.com", "req_av_cat_mf")
        self.svc.approve_manifest(mf_tbls.manifest_id, mf_tbls.sha256, mf_tbls.target_catalog, mf_tbls.target_schema, "approver@bank.com", "ok", "req_av_cat_apr")
        run_cat = self.svc.start_run(mf_tbls.manifest_id, "engineer@bank.com", "idem_av_cat_1", "req_av_cat_run")
        w2_b = next(b for b in run_cat.batches if b.wave == 2)
        self.assertIn("prod_gold.other_schema", w2_b.generated_prompt)

        self.assertEqual(
            [(m["layer"], m["location"], m["ok"]) for m in self.svc.check_project_readiness(proj.project_id)["medallion"]],
            [("gold", "prod_gold.sales_analytics", False), ("silver", "prod_silver.sales", False), ("bronze", "prod_bronze", False)],
        )
        connector = self.svc.check_project_readiness(proj.project_id)["genie_powerbi_connector"]
        self.assertEqual((connector["applicable"], connector["verified"]), (False, False))
        self.assertNotIn("Power BI connector", w2_b.generated_prompt)

        engine = TwoWaveGenieEngine(self.settings.staging_root)
        self.assertIn(
            "\n5. If the Power BI connector is connected, check every measure against the live semantic model in Power BI workspace `Finance WS`",
            engine.generate_wave1_prompt("/Volumes/c/s/v", "c", "s", "c.s.dim_date", [], ["Model"], source_workspace="Finance WS"),
        )
        live_prompt = engine.generate_single_pass_prompt(
            "/Volumes/c/s/v", "c", "s", "c.s.dim_date", [], ["Report"],
            screenshot_paths=["/Volumes/c/s/v/screenshots/report_page01.png"],
            source_workspace="Finance WS",
        )
        self.assertIn("\n8. If the Power BI connector is connected", live_prompt)
        self.assertIn("\n9. Validate each dashboard's layout and numbers", live_prompt)
        self.assertIn("Always order chronologically by `MonthNumber`", live_prompt)
        self.assertEqual(name_key("PerformanceAnalyzerExportReport"), name_key("Performance Analyzer Export Report"))
        self.assertEqual(
            [names_match("Sales", n) for n in ("Sales", "sales 2026-12-21 10:00", "Sales Overview")],
            [True, True, False],
        )

        portfolio = self.svc.get_portfolio(proj.project_id)
        self.assertEqual(
            {k: portfolio["summary"][k] for k in ("total", "green", "amber", "red", "migrated", "verified")},
            {"total": 3, "green": 2, "amber": 1, "red": 0, "migrated": 0, "verified": 0},
        )
        wave_one = next(w for w in portfolio["waves"] if w["wave"] == 1)
        self.assertEqual(
            [(r["report_name"], r["migration_status"]) for r in wave_one["reports"]],
            [("Rep_Model_Ready", "not_started"), ("Rep_Model_Tbls", "staged")],
        )
        self.assertEqual([(b["pbi_table"], b["state"]) for b in portfolio["gold_builds"]], [("SalesFact", "rolled_back")])

        # Verify Databricks App runtime detection disables local CLI cleanly
        import os
        from migration_factory.genie.cli_runner import detect_genie_cli

        old_app = os.environ.get("DATABRICKS_APP_NAME")
        os.environ["DATABRICKS_APP_NAME"] = "bi-migration-factory-prod"
        try:
            cli_info = detect_genie_cli()
            self.assertTrue(cli_info["hosted_databricks_app"])
            self.assertFalse(cli_info["installed"])
        finally:
            if old_app is None:
                os.environ.pop("DATABRICKS_APP_NAME", None)
            else:
                os.environ["DATABRICKS_APP_NAME"] = old_app


class TestRestApiLiveStartup(unittest.TestCase):
    def test_health_and_oauth_routes(self) -> None:
        from app.main import app

        client = TestClient(app)
        r = client.get("/api/v1/migration-factory/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")
        self.assertIn("genie_cli", r.json())
        self.assertEqual(client.get("/api/v1/migration-factory/settings/accounts").status_code, 200)

        prefix = "/api/v1/migration-factory"
        self.assertEqual(client.get(f"{prefix}/projects/prj_missing/portfolio").status_code, 404)
        self.assertEqual(client.get(f"{prefix}/projects/prj_missing/gold-builds").status_code, 404)
        self.assertEqual(client.post(f"{prefix}/gold-builds/gld_missing/apply").status_code, 404)

        import os
        from unittest.mock import patch

        approval_body = {"manifest_sha256": "x", "target_catalog": "c", "target_schema": "s", "approver": "typed.name@bank.com"}
        with patch.dict(os.environ, {"DATABRICKS_APP_NAME": "bi-migration-factory-prod"}):
            unsigned = client.post(f"{prefix}/manifests/mf_missing/approve", json=approval_body)
            self.assertEqual((unsigned.status_code, unsigned.json()["error"]["code"]), (401, "IDENTITY_REQUIRED"))
            signed = client.post(f"{prefix}/manifests/mf_missing/approve", json=approval_body, headers={"X-Forwarded-Email": "real.user@bank.com"})
            self.assertNotEqual(signed.status_code, 401)

        self.assertEqual(client.get(f"{prefix}/runs/run_missing/items/itm_missing/validation-report").status_code, 404)


class TestExtendedParityAuditAndCatalogVolumes(unittest.TestCase):
    def test_catalog_wide_volume_discovery_prioritizes_target_and_default_schemas(self) -> None:
        from unittest.mock import MagicMock, patch

        from migration_factory.live.databricks_client import LiveDatabricksClient
        from migration_factory.platform.discovery import discover_resources

        client = LiveDatabricksClient({"host": "dbc-test.cloud.databricks.com"}, {"access_token": "tok"})
        with (
            patch.object(
                client,
                "list_schemas",
                return_value=[{"value": "z_schema"}, {"value": "default"}, {"value": "analytics"}],
            ),
            patch.object(
                client,
                "list_volumes",
                side_effect=lambda cat, sch: {
                    "z_schema": [{"value": f"/Volumes/{cat}/z_schema/raw_vol", "label": f"/Volumes/{cat}/z_schema/raw_vol"}],
                    "default": [{"value": f"/Volumes/{cat}/default/staging", "label": f"/Volumes/{cat}/default/staging"}],
                    "analytics": [{"value": f"/Volumes/{cat}/analytics/bi_vol", "label": f"/Volumes/{cat}/analytics/bi_vol"}],
                }.get(sch, []),
            ),
        ):
            vols = client.list_catalog_volumes("prod_gold", preferred_schema="analytics")
        self.assertEqual(
            [v["value"] for v in vols],
            [
                "/Volumes/prod_gold/analytics/bi_vol",
                "/Volumes/prod_gold/default/staging",
                "/Volumes/prod_gold/z_schema/raw_vol",
            ],
        )

        # Discovery should work when only catalog is passed (without schema)
        fake_client = MagicMock()
        fake_client.list_catalog_volumes.return_value = vols
        with patch("migration_factory.platform.discovery.LiveDatabricksClient", return_value=fake_client):
            items, warn = discover_resources(
                "databricks",
                "volumes",
                {"host": "dbc-test.cloud.databricks.com"},
                {"access_token": "tok"},
                {"catalog": "prod_gold"},
            )
        self.assertEqual(warn, "")
        self.assertEqual(len(items), 3)
        self.assertEqual(items[1]["value"], "/Volumes/prod_gold/default/staging")

    def test_extended_parity_filtered_kpi_grouped_chart_and_slicer_domain(self) -> None:
        from migration_factory.validation.extended_parity import (
            build_dax_grouped_query,
            build_dax_kpi_query,
            build_dax_slicer_values_query,
            compare_grouped_rows,
            compare_slicer_domain,
        )

        # Filtered KPI uses CALCULATE + KEEPFILTERS(TREATAS(...))
        dax_kpi = build_dax_kpi_query("Online Sales", [("Channel", "ChannelName", "IN", ["'Online'"])])
        self.assertIn("CALCULATE([Online Sales]", dax_kpi)
        self.assertIn('KEEPFILTERS(TREATAS({"Online"}, \'Channel\'[ChannelName]))', dax_kpi)

        # Grouped chart DAX
        dax_chart = build_dax_grouped_query("Sales", "Region", "Total Revenue")
        self.assertIn("SUMMARIZECOLUMNS('Sales'[Region]", dax_chart)
        self.assertIn('"val", [Total Revenue]', dax_chart)

        # Grouped row comparison: exact pass vs. mismatch fail
        pbi_rows = [{"[Region]": "APAC", "[val]": 100.0}, {"[Region]": "EMEA", "[val]": 250.0}]
        dbx_rows_ok = [{"dim": "APAC", "val": 100.0}, {"dim": "EMEA", "val": 250.0}]
        status_ok, _summary, diffs = compare_grouped_rows("Sales by Region", "Total Revenue", "Region", pbi_rows, dbx_rows_ok)
        self.assertEqual(status_ok, CheckStatus.PASS)
        self.assertEqual(len(diffs), 2)

        dbx_rows_bad = [{"dim": "APAC", "val": 100.0}, {"dim": "EMEA", "val": 180.0}]
        status_bad, summary_bad, _ = compare_grouped_rows("Sales by Region", "Total Revenue", "Region", pbi_rows, dbx_rows_bad)
        self.assertEqual(status_bad, CheckStatus.FAIL)
        self.assertIn("1/2 matched", summary_bad)

        # Slicer domain comparison
        self.assertIn("VALUES('Channel'[ChannelName])", build_dax_slicer_values_query("Channel", "ChannelName"))
        s_ok, s_sum_ok, _ = compare_slicer_domain("Channel", ["Online", "Stores"], ["Stores", "Online"])
        self.assertEqual(s_ok, CheckStatus.PASS)
        self.assertIn("2 distinct filter option(s) match", s_sum_ok)
        s_bad, _s_sum_bad, s_diff = compare_slicer_domain("Channel", ["Online", "Outlet"], ["Online"])
        self.assertEqual(s_bad, CheckStatus.REVIEW)
        self.assertIn("outlet", s_diff[0]["detail"])

    def test_structural_visual_audit_scoring_and_polish_prompt(self) -> None:
        from migration_factory.models import ValidationResultRecord
        from migration_factory.validation.visual_audit import build_structural_visual_audit

        source_spec = {
            "color_palette": ["#00B8AA", "#374649", "#FD625E"],
            "pages": [
                {
                    "name": "Executive Overview",
                    "visuals": [
                        {"title": "Total Sales", "type": "card"},
                        {"title": "Sales by Channel", "type": "donutChart"},
                        {"title": "Region Slicer", "type": "slicer"},
                        {"title": "Decomposition Tree", "type": "decompositionTree"},
                        {"title": "Store Clusters", "type": "ClusterMap1652434605854"},
                        {"title": "Ask a question", "type": "qnaVisual"},
                    ],
                },
                {
                    "name": "Regional Drilldown",
                    "visuals": [
                        {"title": "Monthly Trend", "type": "lineChart"},
                    ],
                },
            ],
        }
        target_lvdash = {
            "uiSettings": {"theme": {"visualizationColors": ["#00B8AA", "#374649"]}},
            "pages": [
                {
                    "displayName": "Executive Overview",
                    "layout": [
                        {"widget": {"spec": {"widgetType": "counter", "frame": {"title": "Total Sales"}}}},
                        {"widget": {"spec": {"widgetType": "pie", "frame": {"title": "Sales by Channel"}}}},
                        {"widget": {"spec": {"widgetType": "filter-multi-select", "frame": {"title": "Region Slicer"}}}},
                    ],
                }
            ],
        }
        v4_pass = ValidationResultRecord(
            evidence_id="ev_1",
            run_id="run_1",
            item_id="itm_1",
            asset_name="Competitive Marketing",
            check_code="V4",
            check_name="Live KPI Parity",
            status=CheckStatus.PASS,
            summary="KPI matched",
            executed_at="2026-12-16T00:00:00Z",
        )
        audit = build_structural_visual_audit(
            report_name="Competitive Marketing",
            source_visual_spec=source_spec,
            target_serialized_dashboard=target_lvdash,
            parity_records=[v4_pass],
            target_dashboard_id="dash_123",
            target_dashboard_name="Competitive Marketing",
        )
        self.assertTrue(audit["has_live_dashboard"])
        self.assertEqual(audit["pages"]["matched"], ["Executive Overview"])
        self.assertEqual(audit["pages"]["missing"], ["Regional Drilldown"])
        self.assertEqual(audit["scores"]["pages"], 50)
        self.assertEqual(audit["scores"]["filters"], 100)
        self.assertEqual(audit["colors"]["matched"], ["#00B8AA", "#374649"])
        self.assertIn("Regional Drilldown", audit["genie_polish_prompt"])
        self.assertIn("#FD625E", audit["genie_polish_prompt"])
        self.assertIn("'Store Clusters' on page 'Executive Overview': Power BI custom visual 'ClusterMap' has no AI/BI equivalent.", audit["platform_limits"])
        self.assertTrue(any("'Ask a question'" in limit and "Genie space" in limit for limit in audit["platform_limits"]))
        self.assertFalse(any("Store Clusters" in gap or "Ask a question" in gap for gap in audit["gap_notes"]))

        nested_names = build_structural_visual_audit(
            report_name="HR",
            source_visual_spec={"pages": [{"name": "New Hires", "visuals": []}, {"name": "New Hires Scorecard", "visuals": []}]},
            target_serialized_dashboard={"pages": [{"displayName": "New Hires", "layout": []}, {"displayName": "New Hires Scorecard", "layout": []}]},
            parity_records=[],
        )
        self.assertFalse(any("Reorder the page tabs" in gap for gap in nested_names["gap_notes"]))
        swapped = build_structural_visual_audit(
            report_name="HR",
            source_visual_spec={"pages": [{"name": "New Hires", "visuals": []}, {"name": "New Hires Scorecard", "visuals": []}]},
            target_serialized_dashboard={"pages": [{"displayName": "New Hires Scorecard", "layout": []}, {"displayName": "New Hires", "layout": []}]},
            parity_records=[],
        )
        self.assertIn("Reorder the page tabs to match Power BI: New Hires, New Hires Scorecard.", swapped["gap_notes"])

    def test_visual_spec_canvas_grid_sort_hints_and_genie_cli_image_flags(self) -> None:
        from unittest.mock import MagicMock, patch

        from migration_factory.genie.cli_runner import GenieCliRunner
        from migration_factory.packager.visual_spec import extract_visual_spec, format_visual_spec_for_prompt
        from migration_factory.validation.fidelity_fix import apply_fidelity_fixes, lakeview_format
        from migration_factory.validation.visual_audit import build_structural_visual_audit

        report_json = {
            "sections": [
                {
                    "displayName": "Bad Hires",
                    "width": 1280,
                    "height": 720,
                    "config": json.dumps(
                        {
                            "objects": {
                                "background": [
                                    {"properties": {"color": {"solid": {"color": {"expr": {"Literal": {"Value": "'#3B3B3B'"}}}}}}}
                                ]
                            }
                        }
                    ),
                    "visualContainers": [
                        {
                            "x": 20,
                            "y": 380,
                            "width": 360,
                            "height": 300,
                            "config": json.dumps(
                                {
                                    "singleVisual": {
                                        "visualType": "barChart",
                                        "vcObjects": {
                                            "title": [{"properties": {"text": {"expr": {"Literal": {"Value": "'BadHire%ofActives by AgeGroup'"}}}}}],
                                        },
                                        "projections": {"Category": [{"queryRef": "AgeGroup"}], "Y": [{"queryRef": "BadHire%ofActives"}]},
                                    }
                                }
                            ),
                        },
                        {
                            "x": 400,
                            "y": 20,
                            "width": 840,
                            "height": 300,
                            "config": json.dumps(
                                {
                                    "singleVisual": {
                                        "visualType": "lineChart",
                                        "vcObjects": {
                                            "title": [{"properties": {"text": {"expr": {"Literal": {"Value": "'Bad Hires YoY % Change by Month'"}}}}}],
                                        },
                                        "projections": {"Category": [{"queryRef": "Month"}], "Y": [{"queryRef": "Bad Hires YoY % Change"}]},
                                    }
                                }
                            ),
                        },
                    ],
                }
            ]
        }
        kpi_query = {
            "From": [{"Name": "s", "Entity": "Sales", "Type": 0}, {"Name": "t", "Entity": "Time", "Type": 0}],
            "Select": [
                {"Column": {"Expression": {"SourceRef": {"Source": "t"}}, "Property": "Month"}, "Name": "Time.Month"},
                {"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Revenue LY"}, "Name": "Sales.Revenue LY"},
                {"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": "Revenue TY"}, "Name": "Sales.Revenue TY"},
            ],
        }
        report_json["sections"].insert(
            0,
            {
                "displayName": "Summary",
                "ordinal": 1,
                "visualContainers": [
                    {
                        "x": 0,
                        "y": 0,
                        "width": 640,
                        "height": 300,
                        "config": json.dumps(
                            {
                                "singleVisual": {
                                    "visualType": "clusteredColumnChart",
                                    "prototypeQuery": kpi_query,
                                    "projections": {
                                        "Category": [{"queryRef": "Time.Month"}],
                                        "Y": [{"queryRef": "Sales.Revenue LY"}, {"queryRef": "Sales.Revenue TY"}],
                                    },
                                    "objects": {
                                        "labels": [{"properties": {"show": {"expr": {"Literal": {"Value": "true"}}}}}],
                                        "dataPoint": [
                                            {
                                                "properties": {"fill": {"solid": {"color": {"expr": {"ThemeDataColor": {"ColorId": 0, "Percent": -0.1}}}}}},
                                                "selector": {"metadata": "Sales.Revenue LY"},
                                            },
                                            {
                                                "properties": {"fill": {"solid": {"color": {"expr": {"Literal": {"Value": "'#99D6FF'"}}}}}},
                                                "selector": {"metadata": "Sales.Pipeline"},
                                            },
                                        ],
                                    },
                                }
                            }
                        ),
                    }
                ],
            },
        )
        model_bim = {
            "model": {
                "tables": [
                    {"name": "Sales", "measures": [{"name": "Revenue LY", "formatString": "\\$#,0;(\\$#,0);\\$#,0"}, {"name": "Revenue TY", "formatString": "0.0%"}]},
                    {"name": "Time", "columns": [{"name": "Month", "sortByColumn": "MonthNumber"}]},
                ]
            }
        }
        spec = extract_visual_spec(report_json, report_name="Employee Hiring", model_bim=model_bim)
        self.assertEqual([p["page_name"] for p in spec["pages"]], ["Bad Hires", "Summary"])
        summary_bp = spec["pages"][1]["visuals"][0]["blueprint"]
        self.assertEqual(summary_bp["title"], "Revenue LY and Revenue TY by Month")
        self.assertEqual(summary_bp["series_colors"], {"Revenue LY": "#E6E6E6"})
        self.assertEqual(
            [(b["label"], b["format"], b["sort_by_column"]) for b in summary_bp["bindings"]],
            [
                ("Month", None, "MonthNumber"),
                ("Revenue LY", "currency $, 0 decimal(s), thousands separator, negatives in parentheses", None),
                ("Revenue TY", "percent, 1 decimal(s)", None),
            ],
        )

        audit = build_structural_visual_audit(
            report_name="Employee Hiring",
            source_visual_spec=spec,
            target_serialized_dashboard={
                "pages": [
                    {"displayName": "Summary", "layout": [{"widget": {"spec": {"widgetType": "bar", "frame": {"title": "Revenue LY and Revenue TY by Month"}, "encodings": {}}}}]},
                    {"displayName": "Bad Hires", "layout": []},
                ]
            },
            parity_records=[],
        )
        self.assertEqual(audit["pages"]["matched"], ["Bad Hires", "Summary"])
        self.assertEqual(
            audit["gap_notes"][:4],
            [
                "Reorder the page tabs to match Power BI: Bad Hires, Summary.",
                "Format the values of 'Revenue LY and Revenue TY by Month' on page 'Summary': Revenue LY as currency $, 0 decimal(s), thousands separator, negatives in parentheses; Revenue TY as percent, 1 decimal(s).",
                "Set the series colours of 'Revenue LY and Revenue TY by Month' on page 'Summary': Revenue LY = #E6E6E6.",
                "Turn on data labels for 'Revenue LY and Revenue TY by Month' on page 'Summary'.",
            ],
        )
        built = {
            "pages": [
                {
                    "displayName": "Summary",
                    "layout": [
                        {
                            "widget": {
                                "spec": {
                                    "widgetType": "bar",
                                    "frame": {"title": "Revenue LY and Revenue TY by Month"},
                                    "encodings": {
                                        "x": {"fieldName": "Month", "scale": {"type": "categorical"}},
                                        "y": {"scale": {"type": "quantitative"}, "fields": [{"fieldName": "revenue_ty", "displayName": "Revenue TY"}, {"fieldName": "revenue_ly", "displayName": "Revenue LY"}]},
                                    },
                                    "mark": {"colors": ["#111111", "#222222"]},
                                }
                            }
                        }
                    ],
                },
                {"displayName": "Bad Hires", "layout": []},
            ]
        }
        fixed = apply_fidelity_fixes(spec, built)
        fixed_spec = fixed["doc"]["pages"][0]["layout"][0]["widget"]["spec"]
        self.assertEqual(fixed_spec["mark"]["colors"], ["#111111", "#E6E6E6"])
        self.assertEqual(fixed_spec["encodings"]["y"]["format"]["type"], "number-currency")
        self.assertEqual(built["pages"][0]["layout"][0]["widget"]["spec"]["mark"]["colors"], ["#111111", "#222222"])
        refixed = build_structural_visual_audit(report_name="Employee Hiring", source_visual_spec=spec, target_serialized_dashboard=fixed["doc"], parity_records=[])
        self.assertFalse([g for g in refixed["gap_notes"] if g.startswith(("Format the values", "Set the series colours"))])
        sibling = {
            "pages": [
                {
                    "displayName": "Summary",
                    "layout": [
                        {"widget": {"name": "w_sales", "spec": {"widgetType": "counter", "frame": {"title": "Sales"}, "encodings": {"value": {"fieldName": "revenue_ly", "displayName": "Revenue LY"}}}}},
                        {
                            "widget": {
                                "name": "w_margin",
                                "spec": {
                                    "widgetType": "bar",
                                    "frame": {"title": "Revenue LY and Revenue TY by Month"},
                                    "encodings": {"x": {"fieldName": "Month", "scale": {"type": "categorical"}}, "y": {"fieldName": "margin", "displayName": "Revenue LY", "scale": {"type": "quantitative"}}},
                                },
                            }
                        },
                    ],
                },
                {"displayName": "Bad Hires", "layout": []},
            ]
        }
        sibling_fixed = apply_fidelity_fixes(spec, sibling)["doc"]["pages"][0]["layout"][1]["widget"]["spec"]
        self.assertNotIn("format", sibling_fixed["encodings"]["y"])
        self.assertIsNone(lakeview_format("\\$#,0.###############;(\\$#,0.###############)", "auto (compact, e.g. 22M)"))
        self.assertEqual(
            (lakeview_format("#,0", None), lakeview_format("0.0%", "auto (compact, e.g. 22M)"), lakeview_format("\\$#,0;(\\$#,0)", "auto (compact, e.g. 22M)")),
            (
                {"type": "number-plain", "abbreviation": "none", "decimalPlaces": {"type": "exact", "places": 0}},
                {"type": "number-percent", "decimalPlaces": {"type": "exact", "places": 1}},
                {"type": "number-currency", "currencyCode": "USD", "abbreviation": "compact", "decimalPlaces": {"type": "exact", "places": 0}, "negativeSign": "accounting"},
            ),
        )
        self.assertEqual(spec["canvas_background_color"], "#3B3B3B")
        v0, v1 = spec["pages"][0]["visuals"]
        self.assertEqual((v0["grid_w"], v0["is_percentage"]), (2, True))
        self.assertEqual((v1["grid_w"], v1["needs_chronological_sort"]), (4, True))

        brief = format_visual_spec_for_prompt(spec)
        self.assertIn("Canvas BG: #3B3B3B", brief)
        self.assertIn("position: columns 1-2 of 6", brief)
        self.assertIn("values are percentages: format them as percent", brief)
        self.assertIn("sort the month/quarter axis chronologically by MonthNumber", brief)

        # Verify GenieCliRunner passes -i <image> to genie exec
        with tempfile.TemporaryDirectory() as td:
            img_path = Path(td) / "source_page01.png"
            img_path.write_bytes(b"\x89PNG\r\n\x1a\n")
            runner = GenieCliRunner(max_concurrent=1)
            fake_proc = MagicMock()
            fake_proc.stdin = MagicMock()
            fake_proc.stdout = iter(["ok\n"])
            fake_proc.wait.return_value = 0
            captured_cmds: list[list[str]] = []

            def _fake_popen(cmd: list[str], **_kw: object) -> MagicMock:
                captured_cmds.append(list(cmd))
                return fake_proc

            with (
                patch("migration_factory.genie.cli_runner.detect_genie_cli", return_value={"installed": True, "binary_path": "/fake/genie"}),
                patch("migration_factory.genie.cli_runner.subprocess.Popen", side_effect=_fake_popen),
            ):
                runner._execute_one("/fake/genie", "bat_img", "Polish dashboard", None, [str(img_path)])
            self.assertEqual(len(captured_cmds), 1)
            self.assertIn("-i", captured_cmds[0])
            self.assertIn(str(img_path), captured_cmds[0])
            self.assertEqual(captured_cmds[0][-2:], ["--", "-"])
            fake_proc.stdin.write.assert_called_once_with("Polish dashboard")
            fake_proc.stdin.close.assert_called_once()

    def test_http_retry_token_cache_and_genie_post_verify_auto_repair(self) -> None:
        from unittest.mock import MagicMock, patch

        from migration_factory.genie.cli_runner import GenieCliRunner
        from migration_factory.live.http import HttpSession, TokenCache

        # 1. Verify HttpSession retries transient 429 and TokenCache deduplicates fetches
        r429 = MagicMock(status_code=429, headers={"Retry-After": "0"})
        r200 = MagicMock(status_code=200, headers={})
        sess = HttpSession(max_attempts=3, base_backoff_s=0.0)
        with patch("migration_factory.live.http.httpx.get", side_effect=[r429, r200]) as mocked_get:
            res = sess.get("https://example.test/api")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(mocked_get.call_count, 2)

        tc = TokenCache(skew_s=10.0)
        calls = {"n": 0}

        def _fetch_tok() -> tuple[str, int]:
            calls["n"] += 1
            return f"tok_{calls['n']}", 3600

        self.assertEqual(tc.get_or_fetch("k", _fetch_tok), "tok_1")
        self.assertEqual(tc.get_or_fetch("k", _fetch_tok), "tok_1")
        self.assertEqual(calls["n"], 1)

        # 2. Verify GenieCliRunner invokes post_verify_fn and launches 1 repair pass when errors exist
        runner = GenieCliRunner(max_concurrent=1)
        written_prompts: list[str] = []

        def _make_proc(*_a: object, **_k: object) -> MagicMock:
            p = MagicMock()
            p.stdin = MagicMock()
            p.stdin.write.side_effect = lambda s: written_prompts.append(s)
            p.stdout = iter(["ok\n"])
            p.wait.return_value = 0
            return p

        with patch("migration_factory.genie.cli_runner.subprocess.Popen", side_effect=_make_proc):
            runner._jobs["bat_rep"] = {"status": "queued", "logs": []}
            runner._execute_one(
                "/fake/genie",
                "bat_rep",
                "Initial /importBI prompt",
                None,
                None,
                post_verify_fn=lambda: "Fix TABLE_OR_VIEW_NOT_FOUND in place",
            )
        self.assertEqual(written_prompts, ["Initial /importBI prompt", "Fix TABLE_OR_VIEW_NOT_FOUND in place"])
        self.assertEqual(runner._jobs["bat_rep"]["status"], "succeeded")

    def test_col_date_prefix_join_and_month_number_sort_in_metric_view_and_lvdash(self) -> None:
        from migration_factory.packager.lvdash_builder import _match_uc_col as lv_match_col
        from migration_factory.packager.metric_view_builder import build_metric_view_from_pbit

        self.assertEqual(lv_match_col("Date", [("COL_DATE", "date")])[0], "COL_DATE")
        self.assertEqual(lv_match_col("Margin %", [("MARGIN_PCT", "double")])[0], "MARGIN_PCT")

        bim = {
            "model": {
                "tables": [
                    {
                        "name": "Employee",
                        "columns": [{"name": "EmplID", "dataType": "int64"}, {"name": "Date", "dataType": "dateTime"}],
                        "measures": [{"name": "New Hires", "expression": "COUNT(Employee[EmplID])"}],
                    },
                    {
                        "name": "Date",
                        "columns": [{"name": "Date", "dataType": "dateTime"}, {"name": "Month", "dataType": "string"}, {"name": "MonthNumber", "dataType": "int64"}],
                    },
                ],
                "relationships": [{"fromTable": "Employee", "fromColumn": "Date", "toTable": "Date", "toColumn": "Date"}],
            }
        }
        mv = build_metric_view_from_pbit(
            view_base_name="HR Sample",
            target_catalog="databricks_poc",
            target_schema="human_resources_sample",
            model_bim=bim,
            available_uc_tables=["employee", "date"],
            table_columns_map={
                "employee": [("EMPLID", "bigint"), ("COL_DATE", "date")],
                "date": [("COL_DATE", "date"), ("MONTH", "string"), ("MONTHNUMBER", "int")],
            },
        )
        self.assertIsNotNone(mv)
        assert mv is not None
        self.assertIn("source.COL_DATE = dim_date.COL_DATE", mv.yaml_body)
        self.assertIn("MONTH", mv.dim_by_col.values())
        self.assertIn("MONTHNUMBER", mv.dim_by_col.values())


if __name__ == "__main__":
    unittest.main()
