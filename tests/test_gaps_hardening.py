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

    def test_task1_v6_compile_persists_drop_ledger_and_compile_drops(self) -> None:
        pbip_root = Path(self.tmp.name) / "pbip_t1"
        ws = pbip_root / "ws_1"
        m_dir = ws / "m_1.SemanticModel"
        r_dir = ws / "rpt_1.Report"
        m_dir.mkdir(parents=True)
        r_dir.mkdir(parents=True)
        (m_dir / "model.bim").write_text(
            json.dumps(
                {
                    "model": {
                        "tables": [
                            {
                                "name": "t1",
                                "columns": [
                                    {"name": "c1", "dataType": "double"},
                                    {"name": "c2", "dataType": "dateTime"},
                                ],
                                "measures": [
                                    {"name": "m_bad", "expression": "TOTALYTD(SUM(t1[c1]), t1[c2])"},
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        (r_dir / "definition.pbir").write_text(
            json.dumps({"datasetReference": {"byPath": {"path": "../m_1.SemanticModel"}}}),
            encoding="utf-8",
        )
        (r_dir / "report.json").write_text(
            json.dumps(
                {
                    "sections": [
                        {
                            "displayName": "p1",
                            "visualContainers": [
                                {
                                    "x": 0,
                                    "y": 0,
                                    "width": 200,
                                    "height": 100,
                                    "config": json.dumps(
                                        {
                                            "singleVisual": {
                                                "visualType": "card",
                                                "prototypeQuery": {
                                                    "From": [{"Name": "a", "Entity": "t1"}],
                                                    "Select": [
                                                        {
                                                            "Measure": {
                                                                "Expression": {"SourceRef": {"Source": "a"}},
                                                                "Property": "m_bad",
                                                            },
                                                            "Name": "t1.m_bad",
                                                        }
                                                    ],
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

        acc = self.svc.save_account(
            account_id="",
            name="src_1",
            plugin_id="fabric_git",
            auth_mode="local_path",
            config={"local_repo_path": str(pbip_root)},
            secrets={},
            actor="user_1",
            correlation_id="cor_1",
        )
        proj = self.svc.create_project(
            name="prj_1",
            execution_mode=ExecutionMode.DIRECT_AUTOMATED,
            source_mode=SourceMode.FABRIC_GIT,
            selection_mode=SelectionMode.WORKSPACE,
            source_account_id=acc.account_id,
            source_workspace_id="ws_1",
            source_workspace_name="ws_1",
            target_catalog="cat_a",
            target_schema="sch_a",
            dim_date_table="cat_a.sch_b.dim_1",
            actor="user_1",
            correlation_id="cor_2",
        )
        mf = self.svc.freeze_manifest(proj.project_id, ["rpt_1"], "user_1", "cor_3")
        self.svc.approve_manifest(mf.manifest_id, mf.sha256, "cat_a", "sch_a", "user_2", "ok", "cor_4")
        run = self.svc.start_run(mf.manifest_id, "user_1", "idem_t1", "cor_5")

        ev_list = self.svc.repo.list_validation_results(run.run_id)
        v6_recs = [e for e in ev_list if e.check_code == "V6_COMPILE"]
        self.assertEqual(len(v6_recs), 1)
        rec = v6_recs[0]
        self.assertEqual(rec.status, CheckStatus.FAIL)
        self.assertEqual(len(rec.diffs), 1)
        self.assertEqual(rec.diffs[0]["reason"], "dax_shape_unsupported")
        self.assertIn("dax_shape_unsupported", rec.summary)

        audit = build_structural_visual_audit(
            report_name="rpt_1",
            source_visual_spec={"pages": []},
            target_serialized_dashboard=None,
            parity_records=ev_list,
        )
        self.assertEqual(len(audit["compile_drops"]), 1)
        self.assertEqual(audit["compile_drops"][0]["reason"], "dax_shape_unsupported")

    def test_task3_divide_support_and_nested_cases(self) -> None:
        cols = [("c1", "double"), ("c2", "double"), ("c3", "string")]

        # 1. Two-argument DIVIDE over two SUM aggregations
        sql2, _, err2 = dax_to_sql_agg_checked("DIVIDE(SUM(t1[c1]), SUM(t1[c2]))", "t0", cols)
        self.assertIsNone(err2)
        self.assertEqual(sql2, "SUM(t0.`c1`) / NULLIF(SUM(t0.`c2`), 0)")

        # 2. Three-argument DIVIDE with a literal alternate
        sql3, _, err3 = dax_to_sql_agg_checked("DIVIDE(SUM(t1[c1]), SUM(t1[c2]), 0)", "t0", cols)
        self.assertIsNone(err3)
        self.assertEqual(sql3, "COALESCE(SUM(t0.`c1`) / NULLIF(SUM(t0.`c2`), 0), 0)")

        # 3. DIVIDE with unsupported denominator still returns NULL + reason code
        sql_bad, _, err_bad = dax_to_sql_agg_checked(
            "DIVIDE(SUM(t1[c1]), TOTALYTD(SUM(t1[c2]), t1[c3]))", "t0", cols
        )
        self.assertEqual(sql_bad, "CAST(NULL AS DOUBLE)")
        self.assertEqual(err_bad, "dax_shape_unsupported")

        # 4. Nested DIVIDE(SUM(a), SUM(b)) inside CALCULATE with no filter arguments
        sql_calc, _, err_calc = dax_to_sql_agg_checked(
            "CALCULATE(DIVIDE(SUM(t1[c1]), SUM(t1[c2])))", "t0", cols
        )
        self.assertIsNone(err_calc)
        self.assertEqual(sql_calc, "SUM(t0.`c1`) / NULLIF(SUM(t0.`c2`), 0)")

    def test_task1_pbix_missing_measure_expression_not_count_star(self) -> None:
        from migration_factory.packager.compiler_core import dax_to_sql_agg_checked

        sql_m, alias_m, err_m = dax_to_sql_agg_checked("", "t0", [("c1", "double")], measure_name="m1")
        self.assertEqual(sql_m, "CAST(NULL AS DOUBLE)")
        self.assertEqual(alias_m, "m1")
        self.assertEqual(err_m, "measure_expression_unavailable")

        sql_col, alias_col, err_col = dax_to_sql_agg_checked("", "t0", [("c1", "double")])
        self.assertEqual(sql_col, "COUNT(*)")
        self.assertEqual(alias_col, "row_count")
        self.assertIsNone(err_col)

    def test_task2_pbix_model_reader_fallback_and_unreadable_ledger(self) -> None:
        import pandas as pd
        from migration_factory.packager.metric_view_builder import build_metric_view_from_pbit
        from migration_factory.packager.pbix_model_reader import read_pbix_model

        # 1. File without DataModel member -> returns None and logs semantic_model_not_readable
        no_dm_pbix = Path(self.tmp.name) / "no_dm.pbix"
        with zipfile.ZipFile(no_dm_pbix, "w") as zf:
            zf.writestr("Report/Layout", json.dumps({"sections": [{"displayName": "p1", "visualContainers": []}]}).encode("utf-16-le"))
        self.assertIsNone(read_pbix_model(no_dm_pbix))
        _, ledger_no_dm = compile_lvdash_from_pbit(no_dm_pbix, "rpt_1", "cat_a", "sch_a")
        self.assertIn("semantic_model_not_readable", {d["reason"] for d in ledger_no_dm})

        # 2. .pbix with binary DataModel member -> read_pbix_model populates relationships & measures
        pbix_path = Path(self.tmp.name) / "model_1.pbix"
        layout_doc = {
            "sections": [
                {
                    "displayName": "p1",
                    "visualContainers": [
                        {
                            "x": 0,
                            "y": 0,
                            "width": 400,
                            "height": 250,
                            "config": json.dumps(
                                {
                                    "singleVisual": {
                                        "visualType": "barChart",
                                        "prototypeQuery": {
                                            "From": [{"Name": "a", "Entity": "t1"}, {"Name": "b", "Entity": "t2"}],
                                            "Select": [
                                                {"Column": {"Expression": {"SourceRef": {"Source": "b"}}, "Property": "c2"}, "Name": "t2.c2"},
                                                {"Measure": {"Expression": {"SourceRef": {"Source": "a"}}, "Property": "m1"}, "Name": "t1.m1"},
                                            ],
                                        },
                                    }
                                }
                            ),
                        }
                    ],
                }
            ]
        }
        with zipfile.ZipFile(pbix_path, "w") as zf:
            zf.writestr("DataModel", b"binary-abf-placeholder")
            zf.writestr("Report/Layout", json.dumps(layout_doc).encode("utf-16-le"))

        fake_ray = MagicMock()
        fake_ray.tables = ["t1", "t2"]
        fake_ray.schema = pd.DataFrame(
            [
                {"TableName": "t1", "ColumnName": "k1", "PandasDataType": "int64"},
                {"TableName": "t1", "ColumnName": "c1", "PandasDataType": "float64"},
                {"TableName": "t2", "ColumnName": "k1", "PandasDataType": "int64"},
                {"TableName": "t2", "ColumnName": "c2", "PandasDataType": "object"},
            ]
        )
        fake_ray.dax_measures = pd.DataFrame(
            [{"TableName": "t1", "Name": "m1", "Expression": "SUM(t1[c1])"}]
        )
        fake_ray.relationships = pd.DataFrame(
            [
                {
                    "FromTableName": "t1",
                    "FromColumnName": "k1",
                    "ToTableName": "t2",
                    "ToColumnName": "k1",
                    "IsActive": True,
                    "Cardinality": "ManyToOne",
                    "CrossFilteringBehavior": "OneDirection",
                }
            ]
        )

        with patch("migration_factory.packager.pbix_model_reader.PBIXRay", return_value=fake_ray):
            model_node = read_pbix_model(pbix_path)
            assert model_node is not None
            self.assertTrue(model_node["relationships"])
            self.assertTrue(any(t["measures"] for t in model_node["tables"]))

            mv_spec = build_metric_view_from_pbit(
                view_base_name="mv_1",
                target_catalog="cat_a",
                target_schema="sch_a",
                pbit_path=pbix_path,
            )
            assert mv_spec is not None
            self.assertGreaterEqual(mv_spec.measure_count, 1)
            self.assertGreaterEqual(mv_spec.join_count, 1)

            lvdash_str, _ = compile_lvdash_from_pbit(pbix_path, "rpt_1", "cat_a", "sch_a")
            lvdash_doc = json.loads(lvdash_str)
            sql_all = "\n".join(lvdash_doc["datasets"][0]["queryLines"])
            self.assertIn("SUM(t0.`c1`)", sql_all)
            self.assertIn("LEFT JOIN `cat_a`.`sch_a`.`t2`", sql_all)

    def test_task3_empty_compile_scores_zero_not_compiled(self) -> None:
        empty_dash = json.dumps(
            {
                "datasets": [],
                "pages": [{"name": "p0", "displayName": "Overview", "pageType": "PAGE_TYPE_CANVAS", "layout": []}],
            }
        )
        empty_audit = build_structural_visual_audit(
            report_name="rpt_empty",
            source_visual_spec={"pages": []},
            target_serialized_dashboard=empty_dash,
            parity_records=[],
        )
        self.assertEqual(empty_audit["overall_accuracy_score"], 0)
        self.assertEqual(empty_audit["status"], "not_compiled")

        non_empty_spec = {
            "pages": [
                {
                    "page_name": "p1",
                    "slicers": [],
                    "visuals": [{"visual_type": "card", "title": "m1", "blueprint": {"title": "m1", "databricks_widget": "counter"}}],
                }
            ],
            "color_palette": ["#112233"],
        }
        non_empty_dash = json.dumps(
            {
                "datasets": [{"name": "ds1", "displayName": "m1", "queryLines": ["SELECT 1"]}],
                "uiSettings": {"theme": {"visualizationColors": ["#112233"]}},
                "pages": [
                    {
                        "name": "p1",
                        "displayName": "p1",
                        "pageType": "PAGE_TYPE_CANVAS",
                        "layout": [
                            {
                                "widget": {"name": "w1", "spec": {"version": 2, "widgetType": "counter", "frame": {"showTitle": True, "title": "m1"}}},
                                "position": {"x": 0, "y": 0, "width": 2, "height": 3},
                            }
                        ],
                    }
                ],
            }
        )
        ok_audit = build_structural_visual_audit(
            report_name="rpt_ok",
            source_visual_spec=non_empty_spec,
            target_serialized_dashboard=non_empty_dash,
            parity_records=[],
        )
        self.assertEqual(ok_audit["status"], "compiled")
        self.assertEqual(ok_audit["overall_accuracy_score"], 100)


if __name__ == "__main__":
    unittest.main()
