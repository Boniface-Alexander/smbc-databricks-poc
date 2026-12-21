from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from migration_factory.agent.orchestrator import AgentMigratorIQ
from migration_factory.config import FactorySettings
from migration_factory.live.databricks_client import LiveDatabricksClient
from migration_factory.models import (
    CheckStatus,
    ExecutionMode,
    RunState,
    SelectionMode,
    SourceMode,
    ValidationResultRecord,
)
from migration_factory.packager.compiler_core import (
    dax_to_sql_agg_checked,
    filter_active_relationships,
    is_many_to_many_relationship,
    parse_literal_checked,
)
from migration_factory.packager.lvdash_builder import (
    _build_join_sql,
    compile_lvdash_from_pbit,
)
from migration_factory.packager.pbir_adapter import pbir_to_legacy_report_json
from migration_factory.packager.release_bundle import build_release_bundle_yaml
from migration_factory.packager.visual_blueprint import describe_format, page_order_key, resolve_color
from migration_factory.platform.vault import SecretVault, VaultDecryptionError
from migration_factory.service import GovernanceError, MigrationFactoryService
from migration_factory.validation.medallion_triage import parse_locations, summarise_verdicts, triage_report
from migration_factory.validation.visual_audit import build_structural_visual_audit


def _make_pbit(path: Path, model_doc: dict, layout_doc: dict) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("DataModelSchema", json.dumps(model_doc).encode("utf-16-le"))
        zf.writestr("Report/Layout", json.dumps(layout_doc).encode("utf-16-le"))
    return path


class TestGapsHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.settings = FactorySettings(
            env="dev",
            storage_backend="sqlite",
            sqlite_path=str(root / "test.db"),
            staging_root=str(root / "staging"),
            release_git_dir=str(root / "release"),
            allow_self_approval=False,
            history_enabled=False,
        )
        self.settings.enforce_security_invariants()
        self.svc = MigrationFactoryService(self.settings)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_gap1_visual_audit_v4_gate_and_unmeasured_parity(self) -> None:
        vspec = {
            "report_name": "Sales",
            "color_palette": ["#112233"],
            "pages": [
                {
                    "page_name": "Executive",
                    "slicers": [],
                    "visuals": [
                        {"visual_type": "card", "title": "Total Revenue", "blueprint": {"title": "Total Revenue", "databricks_widget": "counter"}}
                    ],
                }
            ],
        }
        target_dash = json.dumps(
            {
                "uiSettings": {"theme": {"visualizationColors": ["#112233"]}},
                "pages": [
                    {
                        "name": "exec",
                        "displayName": "Executive",
                        "pageType": "PAGE_TYPE_CANVAS",
                        "layout": [
                            {
                                "widget": {
                                    "name": "w1",
                                    "spec": {"version": 2, "widgetType": "counter", "frame": {"showTitle": True, "title": "Total Revenue"}},
                                },
                                "position": {"x": 0, "y": 0, "width": 2, "height": 3},
                            }
                        ],
                    }
                ],
            }
        )

        # No V4 parity checks -> not_measured, never 100
        no_parity = build_structural_visual_audit(
            report_name="Sales",
            source_visual_spec=vspec,
            target_serialized_dashboard=target_dash,
            parity_records=[],
        )
        self.assertFalse(no_parity["parity"]["measured"])
        self.assertEqual(no_parity["parity"]["status"], "not_measured")
        self.assertIsNone(no_parity["scores"]["data_parity"])

        # All V4 parity checks FAIL -> overall accuracy capped at 0, not 75%
        fail_rec = ValidationResultRecord(
            evidence_id="ev_fail_1",
            run_id="run_1",
            item_id="itm_1",
            asset_name="Sales",
            check_code="V4",
            check_name="KPI Parity",
            status=CheckStatus.FAIL,
            summary="Mismatch: 10 vs 100",
            executed_at=datetime.now(timezone.utc),
        )
        failed_parity = build_structural_visual_audit(
            report_name="Sales",
            source_visual_spec=vspec,
            target_serialized_dashboard=target_dash,
            parity_records=[fail_rec],
        )
        self.assertTrue(failed_parity["parity"]["measured"])
        self.assertEqual(failed_parity["parity"]["status"], "failed")
        self.assertEqual(failed_parity["scores"]["data_parity"], 0)
        self.assertEqual(failed_parity["overall_accuracy_score"], 0)

        # Zero matched page names -> pages_score == 0
        wrong_page_dash = json.dumps(
            {
                "pages": [{"name": "other", "displayName": "Completely Different", "pageType": "PAGE_TYPE_CANVAS", "layout": []}],
            }
        )
        wrong_pages = build_structural_visual_audit(
            report_name="Sales",
            source_visual_spec=vspec,
            target_serialized_dashboard=wrong_page_dash,
            parity_records=[],
        )
        self.assertEqual(wrong_pages["scores"]["pages"], 0)

    def test_gap2_recompute_and_promote_gate_with_override(self) -> None:
        pbip_root = Path(self.tmp.name) / "pbip"
        ws = pbip_root / "WS"
        model_dir = ws / "M.SemanticModel"
        rep_dir = ws / "R.Report"
        model_dir.mkdir(parents=True)
        rep_dir.mkdir(parents=True)
        (model_dir / "model.bim").write_text(
            json.dumps({"model": {"tables": [{"name": "Fact", "columns": [{"name": "Amount", "dataType": "double"}], "measures": [{"name": "Total", "expression": "SUM(Fact[Amount])"}]}]}}),
            encoding="utf-8",
        )
        (rep_dir / "definition.pbir").write_text(json.dumps({"datasetReference": {"byPath": {"path": "../M.SemanticModel"}}}), encoding="utf-8")
        (rep_dir / "report.json").write_text(json.dumps({"sections": [{"displayName": "Main", "visualContainers": []}]}), encoding="utf-8")

        acc = self.svc.save_account(
            account_id="",
            name="Git",
            plugin_id="fabric_git",
            auth_mode="local_path",
            config={"local_repo_path": str(pbip_root)},
            secrets={},
            actor="u@b.com",
            correlation_id="c0",
        )
        proj = self.svc.create_project(
            name="P",
            execution_mode=ExecutionMode.DIRECT_AUTOMATED,
            source_mode=SourceMode.FABRIC_GIT,
            selection_mode=SelectionMode.WORKSPACE,
            source_account_id=acc.account_id,
            source_workspace_id="WS",
            source_workspace_name="WS",
            target_catalog="cat",
            target_schema="sch",
            dim_date_table="prod_gold.common.dim_date",
            actor="u@b.com",
            correlation_id="c1",
        )
        mf = self.svc.freeze_manifest(proj.project_id, ["R"], "u@b.com", "c2")
        self.svc.approve_manifest(mf.manifest_id, mf.sha256, "cat", "sch", "a@b.com", "ok", "c3")
        run = self.svc.start_run(mf.manifest_id, "u@b.com", "idem_g2", "c4")
        rep_item = next(i for i in run.items if i.asset_type == "report")

        # Save a FAIL check and recompute
        self.svc._save_validation_results(
            [
                ValidationResultRecord(
                    evidence_id="ev_g2_fail",
                    run_id=run.run_id,
                    item_id=rep_item.item_id,
                    asset_name=rep_item.display_name,
                    check_code="V4",
                    check_name="Parity",
                    status=CheckStatus.FAIL,
                    summary="Mismatch",
                    executed_at=datetime.now(timezone.utc),
                )
            ]
        )
        self.svc._recompute_run_and_item_states(run.run_id)
        updated_run = self.svc.repo.get_run(run.run_id)
        assert updated_run is not None
        self.assertEqual(updated_run.state, RunState.COMPLETED_WITH_EXCEPTIONS)

        # Promote without override -> blocked 409
        with self.assertRaises(GovernanceError) as ctx:
            self.svc.promote_run(run.run_id, "u@b.com", "c5")
        self.assertEqual(ctx.exception.code, "PROMOTION_BLOCKED_BY_FAILED_CHECKS")

        # Override without reason -> 400
        with self.assertRaises(GovernanceError) as ctx2:
            self.svc.promote_run(run.run_id, "u@b.com", "c6", force_override=True, override_reason="  ")
        self.assertEqual(ctx2.exception.code, "OVERRIDE_REASON_REQUIRED")

        # Override with reason -> succeeds and records audit
        res = self.svc.promote_run(run.run_id, "u@b.com", "c7", force_override=True, override_reason="Accepted variance")
        self.assertTrue(res["exported_files"])

    def test_gap3_inactive_and_m2m_relationships_refused(self) -> None:
        rels = [
            {"fromTable": "Fact", "fromColumn": "DimID", "toTable": "Dim", "toColumn": "DimID", "isActive": True},
            {"fromTable": "Fact", "fromColumn": "AltDimID", "toTable": "AltDim", "toColumn": "DimID", "isActive": False},
            {"fromTable": "Fact", "fromColumn": "TagID", "toTable": "Tag", "toColumn": "TagID", "cardinality": "manyToMany"},
        ]
        active = filter_active_relationships(rels)
        self.assertEqual(len(active), 2)
        self.assertTrue(is_many_to_many_relationship(rels[2]))

        ledger = []
        from_sql, aliases = _build_join_sql(
            "Fact",
            ["Dim", "AltDim", "Tag"],
            rels,
            "cat",
            "sch",
            ["fact", "dim", "alt_dim", "tag"],
            {},
            drop_ledger=ledger,
            page_name="P1",
            visual_title="V1",
        )
        self.assertIn("dim", from_sql)
        self.assertNotIn("alt_dim", from_sql)
        self.assertNotIn("tag", from_sql)
        self.assertNotIn("AltDim", aliases)
        self.assertNotIn("Tag", aliases)
        self.assertTrue(any("many_to_many_relationship_refused" in d.reason for d in ledger))

    def test_gap4_dax_and_literal_typed_failures(self) -> None:
        sql_ytd, _, err_ytd = dax_to_sql_agg_checked("TOTALYTD(SUM(Sales[Rev]), Date[Date])", "t0", [("rev", "double")])
        self.assertEqual(sql_ytd, "CAST(NULL AS DOUBLE)")
        self.assertEqual(err_ytd, "dax_shape_unsupported")

        sql_calc, _, err_calc = dax_to_sql_agg_checked('CALCULATE(SUM(Sales[Rev]), Region[Code] = "US")', "t0", [("rev", "double")])
        self.assertEqual(sql_calc, "CAST(NULL AS DOUBLE)")
        self.assertIn(err_calc, ("calculate_filter_unsupported", "dax_shape_unsupported"))

        lit, lit_err = parse_literal_checked("datetime'2024-01-01T00:00:00'")
        self.assertIsNone(lit)
        self.assertEqual(lit_err, "filter_literal_unsupported")

    def test_gap5_target_folder_and_permissions_client(self) -> None:
        client = LiveDatabricksClient({"host": "adb.example.com"}, {"access_token": "dapi_token"})
        mock_http = MagicMock()
        mock_http.post.return_value = MagicMock(status_code=200, json=lambda: {"dashboard_id": "dash_123", "display_name": "Sales"})
        mock_http.patch.return_value = MagicMock(status_code=200, json=lambda: {})
        client._http = mock_http

        dep = client.deploy_lakeview_dashboard("Sales", "{}", "/sql/1.0/warehouses/wh1", parent_path="/Shared/TargetFolder")
        self.assertEqual(dep["dashboard_id"], "dash_123")
        # ensure_workspace_folder + create + publish
        self.assertGreaterEqual(mock_http.post.call_count, 2)
        ok_skip, msg_skip = client.set_dashboard_permissions("dash_123")
        self.assertTrue(ok_skip)
        self.assertIn("creator-only", msg_skip)
        mock_http.patch.assert_not_called()

        ok, msg = client.set_dashboard_permissions(
            "dash_123",
            [{"group_name": "hr_analysts", "permission_level": "CAN_READ"}],
        )
        self.assertTrue(ok)
        self.assertIn("ACL", msg)
        mock_http.patch.assert_called_once()

    def test_gap6_sql_smoke_test_blocks_bad_query(self) -> None:
        dbx = MagicMock()
        dbx._resolve_warehouse_http_path.return_value = "/sql/1.0/warehouses/wh1"
        dbx.execute_sql.side_effect = RuntimeError("COLUMN_NOT_FOUND")

        dash_json = json.dumps({"datasets": [{"name": "ds1", "displayName": "Bad DS", "queryLines": ["SELECT bad_col FROM cat.sch.tbl"]}]})
        status, summary = self.svc._smoke_test_dashboard_datasets(dbx, "/sql/1.0/warehouses/wh1", dash_json)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("Bad DS", summary)
        dbx.execute_sql.assert_called_once()
        self.assertIn("LIMIT 0", dbx.execute_sql.call_args.args[1])

    def test_gap7_and_gap9_drop_ledger_corrupt_pbit_and_vault(self) -> None:
        # Corrupt .pbit raises ValueError instead of returning empty Overview
        bad_pbit = Path(self.tmp.name) / "corrupt.pbit"
        bad_pbit.write_bytes(b"not-a-zip")
        with self.assertRaises(ValueError):
            compile_lvdash_from_pbit(bad_pbit, "Bad", "cat", "sch")

        # Drop ledger captures >6 pages, unsupported visuals, and >6 cards
        cards = [
            {
                "x": i * 100,
                "y": 0,
                "width": 100,
                "height": 80,
                "config": json.dumps(
                    {
                        "singleVisual": {
                            "visualType": "card",
                            "prototypeQuery": {
                                "From": [{"Name": "f", "Entity": "Fact"}],
                                "Select": [{"Measure": {"Expression": {"SourceRef": {"Source": "f"}}, "Property": "Total"}, "Name": "Fact.Total"}],
                            },
                        }
                    }
                ),
            }
            for i in range(7)
        ]
        cards.append(
            {
                "x": 0,
                "y": 100,
                "width": 400,
                "height": 200,
                "config": json.dumps({"singleVisual": {"visualType": "keyInfluencers"}}),
            }
        )
        sections = [{"displayName": f"Page {i + 1}", "visualContainers": cards if i == 0 else []} for i in range(7)]
        pbit = _make_pbit(
            Path(self.tmp.name) / "caps.pbit",
            {"model": {"tables": [{"name": "Fact", "columns": [{"name": "Amt", "dataType": "double"}], "measures": [{"name": "Total", "expression": "SUM(Fact[Amt])"}]}]}},
            {"sections": sections},
        )
        _, ledger = compile_lvdash_from_pbit(pbit, "Caps", "cat", "sch")
        reasons = {d["reason"] for d in ledger}
        self.assertIn("pages_truncated_cap_6", reasons)
        self.assertIn("cards_truncated_cap_6", reasons)
        self.assertIn("unsupported_visual_type:keyInfluencers", reasons)

        # Vault chmod warning & round-trip
        vault_dir = Path(self.tmp.name) / "vault"
        with patch.object(Path, "chmod", side_effect=OSError("win acl")), self.assertLogs("migration_factory.platform.vault", level="WARNING"):
            vault = SecretVault(vault_dir)
        ct = vault.encrypt_dict({"token": "sec-123"})
        self.assertEqual(vault.decrypt_dict(ct), {"token": "sec-123"})
        with self.assertRaises(VaultDecryptionError):
            vault.decrypt_dict("invalid-token")

    def test_untested_modules_smoke(self) -> None:
        # release_bundle
        yml = build_release_bundle_yaml("run_1", [("d1", "d1")], ["mv_sales"])
        self.assertIn("bi-migration-release-run_1", yml)
        self.assertIn("mv_sales", yml)

        # visual_blueprint
        self.assertEqual(page_order_key({"ordinal": 2}, 5), (2, 5))
        self.assertEqual(describe_format("$#,##0.0"), "currency $, 1 decimal(s), thousands separator")
        self.assertEqual(resolve_color({"solid": {"color": {"expr": {"Literal": {"Value": "'#abcdef'"}}}}}, [], "#000", "#fff"), "#ABCDEF")

        # pbir_adapter
        legacy = pbir_to_legacy_report_json(
            {
                "definition/pages/p1/page.json": {"name": "p1", "displayName": "Main", "width": 1280, "height": 720},
                "definition/pages/p1/visuals/v1/visual.json": {
                    "position": {"x": 10, "y": 10, "width": 200, "height": 100},
                    "visual": {"visualType": "card", "query": {"queryState": {}}},
                },
            }
        )
        assert legacy is not None
        self.assertEqual(legacy["sections"][0]["displayName"], "Main")

        # medallion_triage
        locs = parse_locations("cat.sch_a, cat.sch_b\ncat.sch_a")
        self.assertEqual(locs, ["cat.sch_a", "cat.sch_b"])
        tri = triage_report({"name": "R", "status": "ready", "tables": [{"pbi_table": "Fact", "status": "available"}]}, {"fact": ("cat.sch_a", [("id", "int")])}, True)
        self.assertEqual(tri["verdict"], "green")
        self.assertEqual(summarise_verdicts([tri])["green"], 1)

        # orchestrator
        iq = AgentMigratorIQ(self.svc)
        with self.assertRaises(GovernanceError):
            iq.propose("missing_proj", "u@b.com", "c1")

    def test_remaining_modules_extractors_security_qa_and_readiness_insights(self) -> None:
        from migration_factory.extractors.fabric_extractors import FabricGitExtractor
        from migration_factory.platform.readiness_insights import (
            remediation_impact,
            report_gap_keys,
            semantic_model_view,
        )
        from migration_factory.validation.security_qa import (
            build_security_checks,
            model_fingerprint,
            rls_roles,
        )

        # fabric_extractors
        git_root = Path(self.tmp.name) / "git_ext"
        m_dir = git_root / "WS1" / "Sales.SemanticModel"
        m_dir.mkdir(parents=True)
        bim = {
            "model": {
                "tables": [{"name": "Fact", "columns": [{"name": "Amt", "dataType": "double"}]}],
                "roles": [{"name": "RegionFilter", "tablePermissions": [{"name": "Fact", "filterExpression": "[Region] = \"US\""}]}],
            }
        }
        (m_dir / "model.bim").write_text(json.dumps(bim), encoding="utf-8")
        bundle = FabricGitExtractor(git_root).fetch_model("WS1", "Sales")
        self.assertEqual(bundle.model_id, "Sales")
        self.assertIn("Fact", [t["name"] for t in bundle.tmsl_bim["model"]["tables"]])

        # security_qa
        fp = model_fingerprint(bim)
        self.assertTrue(fp)
        roles = rls_roles(bim)
        self.assertEqual(roles[0]["name"], "RegionFilter")
        sec_checks = build_security_checks(
            roles=roles,
            roles_error="",
            uc_row_filters=[],
            grants=[],
            grants_error="",
            schema_fqn="cat.sch",
            embed_credentials=False,
            staged_fingerprint=fp,
            current_fingerprint=fp,
            drift_error="",
            signoff=None,
        )
        self.assertTrue(any(c["code"] == "RLS_ROLES" for c in sec_checks))

        # readiness_insights
        reps = [
            {
                "report_id": "r1",
                "report_name": "HR Report",
                "model_id": "m1",
                "model_name": "HR Model",
                "status": "missing_tables",
                "tables": [
                    {"pbi_table": "Employee", "status": "missing"},
                    {"pbi_table": "Fact", "status": "partial", "columns": [{"pbi_column": "Salary", "available": False}]},
                ],
            }
        ]
        self.assertTrue(report_gap_keys(reps[0]))
        self.assertEqual(len(semantic_model_view(reps)), 1)
        self.assertTrue(remediation_impact(reps))


if __name__ == "__main__":
    unittest.main()
