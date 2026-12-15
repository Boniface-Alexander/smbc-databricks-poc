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

from migration_factory.config import FactorySettings
from migration_factory.manifest.governance import GovernanceError
from migration_factory.models import ExecutionMode, ReadinessState, SelectionMode, SourceMode
from migration_factory.packager.pbit_builder import PurePythonPbitPackager
from migration_factory.rationalization.scoring import hash_actor_id
from migration_factory.sanitizer.clean_data import CleanDataSanitizer
from migration_factory.service import MigrationFactoryService
from migration_factory.validation.parity_engine import compare_numeric_value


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
        self.assertTrue(compare_numeric_value(100.00, 100.009, "currency")[0])
        self.assertFalse(compare_numeric_value(100.00, 100.05, "currency")[0])
        self.assertTrue(compare_numeric_value(None, None, "currency")[0])
        self.assertFalse(compare_numeric_value(None, 0.0, "currency")[0])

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

        # Verify Tooltip page is filtered out of generated /importBI prompt
        self.assertNotIn("Page 'Tooltip'", wave2_batches[0].generated_prompt)
        self.assertIn("Step B", wave2_batches[0].generated_prompt)

        # Verify progress payload & 1-click reconcile_all_batches
        prog = self.svc.get_run_progress(run.run_id)
        self.assertEqual(prog["status"], "ready")
        self.assertEqual(prog["percent"], 100)
        self.assertTrue(prog["has_shared_model"])
        self.assertEqual(prog["batches_ready"], 4)

        reconciled = self.svc.reconcile_all_batches(run.run_id, "engineer@bank.com", "all verified", "req_bulk_6")
        self.assertTrue(all(b.state == "validated" for b in reconciled.batches))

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
        mf = self.svc.freeze_manifest(proj.project_id, ["Sales_Exec"], "engineer@bank.com", "req_clr_3")
        self.svc.approve_manifest(mf.manifest_id, mf.sha256, mf.target_catalog, mf.target_schema, "approver@bank.com", "ok", "req_clr_4")

        run = self.svc.start_run(mf.manifest_id, "engineer@bank.com", "idem_clr_1", "req_clr_5")
        wave2_batch = next(b for b in run.batches if b.wave == 2)
        wave2_item = next(i for i in run.items if i.batch_id == wave2_batch.batch_id)
        self.assertIsNotNone(wave2_item.artifact_path)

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
        fake_pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n"
        run = self.svc.attach_pdf_to_item(run.run_id, wave2_item.item_id, fake_pdf, "engineer@bank.com", "req_clr_7")
        w2_after = next(b for b in run.batches if b.wave == 2)
        self.assertIn("sales_exec.pdf", w2_after.generated_prompt)
        self.assertIn("#D9593D", w2_after.generated_prompt)

        zpath = self.svc.build_batch_zip(run.run_id, w2_after.batch_id)
        with zipfile.ZipFile(zpath, "r") as zf:
            names = set(zf.namelist())
        self.assertIn("sales_exec.pbit", names)
        self.assertIn("sales_exec.pdf", names)
        self.assertIn("sales_exec_visual_spec.json", names)

    def test_direct_automated_compiles_metric_view_and_binds_dashboard(self) -> None:
        from migration_factory.packager.lvdash_builder import build_lvdash_from_pbit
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
        promo = self.svc.promote_run(run.run_id, "engineer@bank.com", "req_mv_6")
        exported_mv_files = [f for f in promo["exported_files"] if "/metric_views/" in f and f.endswith(".sql")]
        self.assertTrue(exported_mv_files)
        self.assertIn("WITH METRICS", Path(exported_mv_files[0]).read_text(encoding="utf-8"))

    def test_data_availability_advisor_classifies_ready_missing_cols_and_missing_tables(self) -> None:
        from unittest.mock import MagicMock

        pbip_root = Path(self.tmp.name) / "pbip_avail"
        ws = pbip_root / "Avail_Workspace"
        for mname, tables in [
            ("Model_Ready", [{"name": "SalesFact", "columns": [{"name": "ProductID", "dataType": "int64"}, {"name": "Revenue", "dataType": "double"}]}]),
            ("Model_Cols", [{"name": "SalesFact", "columns": [{"name": "ProductID", "dataType": "int64"}, {"name": "MissingCol", "dataType": "double"}]}]),
            ("Model_Tbls", [{"name": "MissingTable", "columns": [{"name": "Id", "dataType": "int64"}]}]),
        ]:
            mdir = ws / f"{mname}.SemanticModel"
            rdir = ws / f"Rep_{mname}.Report"
            mdir.mkdir(parents=True)
            rdir.mkdir(parents=True)
            (mdir / "model.bim").write_text(json.dumps({"model": {"tables": tables}}), encoding="utf-8")
            (rdir / "definition.pbir").write_text(
                json.dumps({"datasetReference": {"byPath": {"path": f"../{mname}.SemanticModel"}}}),
                encoding="utf-8",
            )
            (rdir / "report.json").write_text(json.dumps({"sections": [{"displayName": "P1", "visualContainers": []}]}), encoding="utf-8")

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
        fake_dbx.list_schema_table_columns.return_value = {
            "sales_fact": [("ProductID", "BIGINT"), ("Revenue", "DOUBLE")],
        }
        fake_dbx.list_catalog_table_columns.return_value = {
            "sales_analytics": {"sales_fact": [("ProductID", "BIGINT"), ("Revenue", "DOUBLE")]},
            "other_schema": {"missing_table": [("Id", "BIGINT")]},
        }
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
        mf_tbls = self.svc.freeze_manifest(proj.project_id, ["Rep_Model_Tbls"], "engineer@bank.com", "req_av_cat_mf")
        self.svc.approve_manifest(mf_tbls.manifest_id, mf_tbls.sha256, mf_tbls.target_catalog, mf_tbls.target_schema, "approver@bank.com", "ok", "req_av_cat_apr")
        run_cat = self.svc.start_run(mf_tbls.manifest_id, "engineer@bank.com", "idem_av_cat_1", "req_av_cat_run")
        w2_b = next(b for b in run_cat.batches if b.wave == 2)
        self.assertIn("prod_gold.other_schema", w2_b.generated_prompt)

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


if __name__ == "__main__":
    unittest.main()
