from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
from google.protobuf.timestamp_pb2 import Timestamp as ProtoTimestamp

from migration_factory.config import FactorySettings
from migration_factory.models import (
    ApprovalRecord,
    BatchRecord,
    CheckStatus,
    ManifestRecord,
    ManifestState,
    MigrationItemRecord,
    MigrationProject,
    MigrationRunRecord,
    ReadinessState,
    RunState,
    SelectionMode,
    SourceMode,
    TableMappingRule,
    ValidationResultRecord,
)
from migration_factory.platform.delta_history import (
    READINESS_TABLE,
    ROWS_PER_STATEMENT,
    SCAN_TABLE,
    VALIDATION_TABLE,
    DeltaHistorySink,
    sql_string,
)
from migration_factory.platform.lakebase import (
    LakebaseCredentialProvider,
    connection_class,
    connection_target,
    to_pyformat,
    upsert_sql,
)
from migration_factory.platform.repository import ConflictError, FactoryRepository

PG_DSN = os.getenv("MIGRATION_FACTORY_TEST_PG_DSN", "")
NOW = datetime(2026, 12, 21, 9, 30, tzinfo=timezone.utc)


class SqlTranslationTest(unittest.TestCase):
    def test_placeholders_outside_literals_become_pyformat(self) -> None:
        self.assertEqual(
            to_pyformat("SELECT * FROM t WHERE a = ? AND b = '?' AND \"c?\" = ? AND d LIKE '5%'"),
            "SELECT * FROM t WHERE a = %s AND b = '?' AND \"c?\" = %s AND d LIKE '5%%'",
        )
        self.assertEqual(to_pyformat("SELECT 'it''s ?', ?"), "SELECT 'it''s ?', %s")

    def test_upsert_updates_every_non_key_column(self) -> None:
        self.assertEqual(
            upsert_sql("report_override", ("project_id", "report_id", "retired"), ("project_id", "report_id")),
            "INSERT INTO report_override (project_id, report_id, retired) VALUES (?, ?, ?) "
            "ON CONFLICT (project_id, report_id) DO UPDATE SET retired = excluded.retired",
        )


class FakeWorkspace:
    def __init__(self, token: str = "tok-1", lifetime: timedelta = timedelta(hours=1)) -> None:
        self.calls: list[dict[str, Any]] = []
        self.token = token
        self.lifetime = lifetime
        self.postgres = SimpleNamespace(generate_database_credential=self._autoscaling)
        self.database = SimpleNamespace(generate_database_credential=self._provisioned)
        self.clock = NOW

    def _autoscaling(self, endpoint: str) -> Any:
        self.calls.append({"endpoint": endpoint})
        expire = ProtoTimestamp()
        expire.FromDatetime(self.clock + self.lifetime)
        return SimpleNamespace(token=f"{self.token}-{len(self.calls)}", expire_time=expire)

    def _provisioned(self, *, request_id: str, instance_names: list[str]) -> Any:
        self.calls.append({"request_id": request_id, "instance_names": instance_names})
        return SimpleNamespace(token=f"{self.token}-{len(self.calls)}", expiration_time=(self.clock + self.lifetime).isoformat())


class LakebaseConnectionTest(unittest.TestCase):
    def test_autoscaling_token_is_reused_until_five_minutes_before_expiry(self) -> None:
        ws = FakeWorkspace()
        provider = LakebaseCredentialProvider(endpoint="projects/p/branches/b/endpoints/e", workspace_client=ws, now=lambda: ws.clock)
        self.assertEqual(provider.token(), "tok-1-1")
        ws.clock = NOW + timedelta(minutes=54)
        self.assertEqual(provider.token(), "tok-1-1")
        ws.clock = NOW + timedelta(minutes=55)
        self.assertEqual(provider.token(), "tok-1-2")
        self.assertEqual(ws.calls, [{"endpoint": "projects/p/branches/b/endpoints/e"}] * 2)

    def test_provisioned_token_sends_instance_name_and_fresh_request_id(self) -> None:
        ws = FakeWorkspace()
        provider = LakebaseCredentialProvider(instance_name="factory-db", workspace_client=ws, now=lambda: ws.clock)
        provider.token()
        ws.clock = NOW + timedelta(hours=2)
        provider.token()
        self.assertEqual([c["instance_names"] for c in ws.calls], [["factory-db"], ["factory-db"]])
        self.assertNotEqual(ws.calls[0]["request_id"], ws.calls[1]["request_id"])
        uuid.UUID(ws.calls[0]["request_id"])

    def test_exactly_one_credential_source_is_required(self) -> None:
        with self.assertRaises(ValueError):
            LakebaseCredentialProvider()
        with self.assertRaises(ValueError):
            LakebaseCredentialProvider(endpoint="projects/p/branches/b/endpoints/e", instance_name="db")

    def test_app_resource_variables_build_the_conninfo(self) -> None:
        settings = FactorySettings(storage_backend="lakebase", lakebase_endpoint="projects/p/branches/b/endpoints/e")
        conninfo, provider = connection_target(
            settings,
            {"PGHOST": "ep.database.cloud.databricks.com", "PGDATABASE": "databricks_postgres", "PGUSER": "sp-client-id", "PGSSLMODE": "require", "PGAPPNAME": "mf-app"},
            workspace_client=FakeWorkspace(),
        )
        self.assertEqual(
            psycopg.conninfo.conninfo_to_dict(conninfo),
            {
                "host": "ep.database.cloud.databricks.com",
                "port": "5432",
                "dbname": "databricks_postgres",
                "user": "sp-client-id",
                "sslmode": "require",
                "application_name": "mf-app",
            },
        )
        self.assertIsNotNone(provider)

    def test_dsn_wins_over_app_resource_variables(self) -> None:
        settings = FactorySettings(storage_backend="lakebase", database_url="postgresql://u:p@h/db")
        conninfo, provider = connection_target(settings, {"PGHOST": "ignored", "PGDATABASE": "x", "PGUSER": "y"})
        self.assertEqual(conninfo, "postgresql://u:p@h/db")
        self.assertIsNone(provider)

    def test_missing_connection_details_are_reported(self) -> None:
        with self.assertRaisesRegex(ValueError, "PGHOST"):
            connection_target(FactorySettings(storage_backend="lakebase", lakebase_endpoint="e"), {})
        with self.assertRaisesRegex(ValueError, "LAKEBASE_ENDPOINT"):
            connection_target(FactorySettings(storage_backend="lakebase"), {"PGHOST": "h", "PGDATABASE": "d", "PGUSER": "u"})

    @unittest.skipUnless(PG_DSN, "MIGRATION_FACTORY_TEST_PG_DSN not set")
    def test_minted_token_is_sent_as_the_postgres_password(self) -> None:
        params = psycopg.conninfo.conninfo_to_dict(PG_DSN)
        password = str(params.pop("password"))
        ws = FakeWorkspace()
        ws.postgres = SimpleNamespace(
            generate_database_credential=lambda endpoint: SimpleNamespace(token=password, expire_time=None)
        )
        provider = LakebaseCredentialProvider(endpoint="projects/p/branches/b/endpoints/e", workspace_client=ws)
        with connection_class(provider).connect(psycopg.conninfo.make_conninfo(**params)) as conn:
            self.assertEqual(conn.execute("SELECT 1").fetchone(), (1,))
        bad = LakebaseCredentialProvider(endpoint="projects/p/branches/b/endpoints/e", workspace_client=FakeWorkspace(token="wrong"))
        with self.assertRaises(psycopg.OperationalError):
            connection_class(bad).connect(psycopg.conninfo.make_conninfo(**params))


class RepositoryContract:
    repo: FactoryRepository

    def make_repo(self) -> FactoryRepository:
        raise NotImplementedError

    def _project(self, project_id: str = "prj_1", created_at: datetime = NOW) -> MigrationProject:
        return MigrationProject(
            project_id=project_id,
            name="Finance",
            source_mode=SourceMode.FABRIC_GIT,
            selection_mode=SelectionMode.MULTIPLE,
            target_catalog="cat",
            target_schema="sch",
            silver_locations=["cat.silver"],
            created_by="op@x.com",
            created_at=created_at,
        )

    def test_schema_init_is_idempotent(self) -> None:
        self.repo.create_project(self._project())
        second = self.make_repo()
        try:
            self.assertEqual([p.project_id for p in second.list_projects()], ["prj_1"])
        finally:
            second.close()

    def test_accounts_upsert_keeps_ciphertext_when_blank(self) -> None:
        self.repo.save_account_row("acc_1", "A", "databricks", "pat", {"host": "h"}, "cipher", "op")
        self.repo.save_account_row("acc_1", "A2", "databricks", "pat", {"host": "h2"}, "", "op")
        row = self.repo.get_account_row("acc_1")
        assert row is not None
        self.assertEqual((row["name"], row["config_json"], row["secrets_ciphertext"]), ("A2", '{"host": "h2"}', "cipher"))
        self.repo.update_account_test("acc_1", "connected", "ok 100%")
        self.assertEqual([r["last_test_message"] for r in self.repo.list_account_rows("databricks")], ["ok 100%"])
        self.repo.delete_account_row("acc_1")
        self.assertEqual(self.repo.list_account_rows(), [])

    def test_project_config_mappings_and_payloads_round_trip(self) -> None:
        self.repo.create_project(self._project())
        self.repo.create_project(self._project("prj_2", NOW + timedelta(minutes=1)))
        updated = self.repo.update_project_config("prj_1", target_schema="gold", bronze_locations=["cat.bronze"])
        assert updated is not None
        self.assertEqual((updated.target_schema, updated.bronze_locations, updated.silver_locations, updated.version), ("gold", ["cat.bronze"], ["cat.silver"], 2))
        self.assertEqual([p.project_id for p in self.repo.list_projects()], ["prj_2", "prj_1"])

        rule = TableMappingRule(source_model_id="m1", pbi_table="Sales", uc_catalog="c", uc_schema="s", uc_table="sales")
        self.repo.save_mappings("prj_1", [rule])
        self.repo.save_mappings("prj_1", [rule.model_copy(update={"uc_table": "fact_sales"})])
        self.assertEqual([m.uc_table for m in self.repo.get_mappings("prj_1")], ["fact_sales"])
        self.repo.delete_mapping("prj_1", "m1", "Sales")
        self.assertEqual(self.repo.get_mappings("prj_1"), [])

        self.repo.save_availability("prj_1", {"scope": "schema"})
        self.repo.save_availability("prj_1", {"scope": "catalog"})
        self.assertEqual(self.repo.get_availability("prj_1"), {"scope": "catalog"})
        self.repo.save_usage("prj_1", {"views": 1})
        self.repo.save_usage("prj_1", {"views": 2})
        self.assertEqual(self.repo.get_usage("prj_1"), {"views": 2})
        self.repo.save_gold_build({"plan_id": "gb_1", "project_id": "prj_1", "state": "draft"})
        self.repo.save_gold_build({"plan_id": "gb_1", "project_id": "prj_1", "state": "built"})
        self.assertEqual(self.repo.get_gold_build("gb_1"), {"plan_id": "gb_1", "project_id": "prj_1", "state": "built"})
        self.assertEqual(len(self.repo.list_gold_builds("prj_1")), 1)

        self.repo.set_report_override("prj_1", "r1", retired=True)
        self.repo.set_report_override("prj_1", "r1", gold_view_resolved=True)
        self.assertEqual(self.repo.get_report_overrides("prj_1"), {"r1": {"retired": True, "gold_view_resolved": True}})

    def test_run_lifecycle_and_project_delete(self) -> None:
        self.repo.create_project(self._project())
        manifest = ManifestRecord(
            manifest_id="man_1", project_id="prj_1", selection_mode=SelectionMode.MULTIPLE, target_catalog="cat", target_schema="sch",
            model_ids=["m1"], report_ids=["r1"], canonical_json="{}", sha256="a" * 64, state=ManifestState.DRAFT,
            created_by="op", created_at=NOW,
        )
        self.repo.save_manifest(manifest)
        frozen = self.repo.update_manifest_state("man_1", ManifestState.FROZEN, 1)
        self.assertEqual((frozen.state, frozen.version), (ManifestState.FROZEN, 2))
        with self.assertRaises(ConflictError):
            self.repo.update_manifest_state("man_1", ManifestState.APPROVED, 1)
        self.assertEqual([m.manifest_id for m in self.repo.list_manifests("prj_1")], ["man_1"])

        self.repo.save_approval(ApprovalRecord(
            approval_id="apr_1", manifest_id="man_1", manifest_sha256="a" * 64, target_catalog="cat", target_schema="sch",
            decision="approved", approver="boss", decided_at=NOW, expires_at=NOW + timedelta(days=7),
        ))
        latest = self.repo.get_latest_approval("man_1")
        assert latest is not None
        self.assertEqual((latest.approver, latest.expires_at), ("boss", NOW + timedelta(days=7)))

        run = MigrationRunRecord(run_id="run_1", project_id="prj_1", manifest_id="man_1", state=RunState.QUEUED, created_at=NOW, updated_at=NOW)
        self.repo.save_run(run, outbox_topic="runs", idempotency_key="idem-1")
        self.repo.update_run("run_1", RunState.WAVE2_STAGING, 2)
        batch = BatchRecord(batch_id="b1", run_id="run_1", wave=1, batch_no=1, volume_path="/v", generated_prompt="p", state="staged", item_ids=["i1"])
        self.repo.save_batch(batch)
        self.repo.save_batch(batch.model_copy(update={"generated_prompt": "p2"}))
        self.repo.update_batch_state("b1", "done")
        item = MigrationItemRecord(
            item_id="i1", run_id="run_1", batch_id="b1", asset_type="report", source_id="r1", display_name="Sales",
            readiness_state=ReadinessState.READY, state="staged", updated_at=NOW,
        )
        self.repo.save_item(item)
        self.repo.save_item(item.model_copy(update={"state": "migrated", "attempt": 2}))
        got = self.repo.get_run("run_1")
        assert got is not None
        self.assertEqual((got.state, got.current_wave, got.version), (RunState.WAVE2_STAGING, 2, 2))
        self.assertEqual([(b.generated_prompt, b.state, b.version) for b in got.batches], [("p2", "done", 2)])
        self.assertEqual([(i.state, i.attempt) for i in got.items], [("migrated", 2)])
        self.assertEqual([r.run_id for r in self.repo.list_runs("prj_1")], ["run_1"])

        self.repo.save_validation_results([ValidationResultRecord(
            evidence_id="ev_1", run_id="run_1", item_id="i1", asset_name="Sales", check_code="V1", check_name="Rows",
            status=CheckStatus.FAIL, summary="Rows differ by 5%", diffs=[{"k": 1}], executed_at=NOW,
        )])
        self.repo.accept_validation_exception("ev_1", "boss", "known 'gap'")
        [ev] = self.repo.list_validation_results("run_1")
        self.assertEqual((ev.status, ev.summary, ev.diffs), (CheckStatus.PASS, "Rows differ by 5% [Accepted by boss: known 'gap']", [{"k": 1}]))

        snap = self.repo.save_rollback_snapshot(run_id="run_1", item_id="i1", asset_type="dashboard", display_name="Sales", target_object_id="d1", action_taken="created", previous_payload="{}")
        self.repo.mark_snapshot_rolled_back(snap.snapshot_id)
        [snap_row] = self.repo.list_rollback_snapshots("run_1", include_payload=True)
        self.assertEqual((snap_row["rolled_back"], snap_row["previous_payload"]), (True, "{}"))

        self.repo.delete_batches_for_wave("run_1", 1)
        got = self.repo.get_run("run_1")
        assert got is not None
        self.assertEqual((got.batches, got.items), ([], []))
        self.assertEqual(self.repo.delete_project("prj_1"), ["run_1"])
        self.assertIsNone(self.repo.get_run("run_1"))
        self.assertIsNone(self.repo.get_manifest("man_1"))
        self.assertIsNone(self.repo.get_project("prj_1"))

    def test_outbox_ignores_duplicate_idempotency_key(self) -> None:
        for n in (1, 2):
            run = MigrationRunRecord(run_id=f"run_{n}", project_id="prj_1", manifest_id=f"man_{n}", state=RunState.QUEUED, created_at=NOW, updated_at=NOW)
            self.repo.save_run(run, outbox_topic="runs", idempotency_key="same-key")
        self.assertEqual(len(self.repo.list_runs()), 2)

    def test_audit_is_newest_first_and_limited(self) -> None:
        for n in range(3):
            self.repo.append_audit("op", f"ACT_{n}", "project", "prj_1", "corr", {"n": n})
        self.assertEqual([e.action for e in self.repo.list_audit(limit=2)], ["ACT_2", "ACT_1"])


class SqliteRepositoryTest(RepositoryContract, unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.make_repo()

    def make_repo(self) -> FactoryRepository:
        return FactoryRepository(str(Path(self.tmp.name) / "factory.db"))

    def tearDown(self) -> None:
        self.repo.close()
        self.tmp.cleanup()

    def test_sqlite_is_used_when_settings_choose_it(self) -> None:
        repo = FactoryRepository(str(Path(self.tmp.name) / "other.db"), settings=FactorySettings(storage_backend="sqlite"))
        self.assertEqual(repo.backend, "sqlite")


@unittest.skipUnless(PG_DSN, "MIGRATION_FACTORY_TEST_PG_DSN not set")
class PostgresRepositoryTest(RepositoryContract, unittest.TestCase):
    def setUp(self) -> None:
        self.schema = f"mf_test_{uuid.uuid4().hex[:12]}"
        self.settings = FactorySettings(storage_backend="lakebase", database_url=PG_DSN, lakebase_schema=self.schema)
        self.repo = self.make_repo()

    def make_repo(self) -> FactoryRepository:
        return FactoryRepository("unused.db", settings=self.settings)

    def tearDown(self) -> None:
        self.repo.close()
        with psycopg.connect(PG_DSN, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE")

    def test_tables_live_in_the_configured_schema(self) -> None:
        self.assertEqual(self.repo.backend, "lakebase")
        with psycopg.connect(PG_DSN) as conn:
            tables = {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (self.schema,))}
            seq_identity = conn.execute(
                "SELECT is_identity FROM information_schema.columns WHERE table_schema = %s AND table_name = 'audit_event' AND column_name = 'seq'",
                (self.schema,),
            ).fetchone()
        self.assertIn("migration_project", tables)
        self.assertEqual(len(tables), 17)
        self.assertEqual(seq_identity, ("YES",))

    def test_missing_project_columns_are_added_to_an_older_table(self) -> None:
        self.repo.close()
        with psycopg.connect(PG_DSN, autocommit=True) as conn:
            conn.execute(f"ALTER TABLE {self.schema}.migration_project DROP COLUMN agent_model_endpoint")
        self.repo = self.make_repo()
        self.repo.create_project(self._project())
        project = self.repo.get_project("prj_1")
        assert project is not None
        self.assertEqual(project.agent_model_endpoint, "")

    def test_invalid_schema_name_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            FactoryRepository("unused.db", settings=FactorySettings(storage_backend="lakebase", database_url=PG_DSN, lakebase_schema="x; DROP"))


class RecordingExecutor:
    def __init__(self, fail_on: str = "") -> None:
        self.statements: list[str] = []
        self.fail_on = fail_on

    def execute_sql(self, warehouse_http_path: str, statement: str, catalog: str = "", schema: str = "") -> list[dict[str, Any]]:
        self.statements.append(statement)
        if self.fail_on and self.fail_on in statement:
            raise RuntimeError("PERMISSION_DENIED: no MODIFY")
        return []


class DeltaHistorySinkTest(unittest.TestCase):
    def test_string_literals_escape_quotes_backslashes_and_control_characters(self) -> None:
        self.assertEqual(sql_string("O'Brien \\ C:\\new\n\tend"), "'O\\'Brien \\\\ C:\\\\new\\n\\tend'")
        self.assertEqual(sql_string("x' ); DROP TABLE t; --"), "'x\\' ); DROP TABLE t; --'")

    def test_tables_are_created_once_then_rows_are_appended(self) -> None:
        ex = RecordingExecutor()
        sink = DeltaHistorySink(ex, "/sql/1.0/warehouses/abc", "main.mf_history")
        self.assertIsNone(sink.record_scan("prj_1", "data_availability", "schema", {"note": "it's"}, scanned_at=NOW))
        self.assertIsNone(sink.record_readiness(
            "prj_1",
            [{"report_id": "r1", "report_name": "Q4 'Sales'", "status": "missing_columns", "missing_tables": 0, "missing_columns": 3}],
            scanned_at=NOW,
        ))
        self.assertEqual(
            ex.statements[:4],
            [
                "CREATE SCHEMA IF NOT EXISTS `main`.`mf_history`",
                "CREATE TABLE IF NOT EXISTS `main`.`mf_history`.`migration_scan_history` (`project_id` STRING, `run_kind` STRING, "
                "`scanned_at` TIMESTAMP, `scope` STRING, `payload_json` STRING) USING DELTA",
                "CREATE TABLE IF NOT EXISTS `main`.`mf_history`.`migration_readiness_history` (`project_id` STRING, `report_id` STRING, "
                "`report_name` STRING, `readiness_state` STRING, `missing_tables` INT, `missing_columns` INT, `scanned_at` TIMESTAMP) USING DELTA",
                "CREATE TABLE IF NOT EXISTS `main`.`mf_history`.`migration_validation_history` (`evidence_id` STRING, `run_id` STRING, "
                "`item_id` STRING, `asset_name` STRING, `check_code` STRING, `status` STRING, `summary` STRING, `executed_at` TIMESTAMP) USING DELTA",
            ],
        )
        self.assertEqual(
            ex.statements[4:],
            [
                f"INSERT INTO `main`.`mf_history`.`{SCAN_TABLE}` (`project_id`, `run_kind`, `scanned_at`, `scope`, `payload_json`) VALUES "
                "('prj_1', 'data_availability', TIMESTAMP '2026-12-21 09:30:00.000000Z', 'schema', '{\"note\": \"it\\'s\"}')",
                f"INSERT INTO `main`.`mf_history`.`{READINESS_TABLE}` (`project_id`, `report_id`, `report_name`, `readiness_state`, "
                "`missing_tables`, `missing_columns`, `scanned_at`) VALUES "
                "('prj_1', 'r1', 'Q4 \\'Sales\\'', 'missing_columns', 0, 3, TIMESTAMP '2026-12-21 09:30:00.000000Z')",
            ],
        )

    def test_validation_records_are_chunked(self) -> None:
        ex = RecordingExecutor()
        sink = DeltaHistorySink(ex, "/sql/1.0/warehouses/abc", "main.mf_history")
        records = [
            ValidationResultRecord(
                evidence_id=f"ev_{n}", run_id="run_1", item_id="i1", asset_name="Sales", check_code="V1", check_name="Rows",
                status=CheckStatus.PASS, summary="ok", executed_at=NOW,
            )
            for n in range(ROWS_PER_STATEMENT + 1)
        ]
        self.assertIsNone(sink.record_validation(records))
        inserts = [s for s in ex.statements if s.startswith("INSERT")]
        self.assertEqual(len(inserts), 2)
        self.assertTrue(inserts[1].endswith(f"('ev_{ROWS_PER_STATEMENT}', 'run_1', 'i1', 'Sales', 'V1', 'pass', 'ok', TIMESTAMP '2026-12-21 09:30:00.000000Z')"))
        self.assertIn(VALIDATION_TABLE, inserts[0])

    def test_failures_are_returned_not_raised(self) -> None:
        ex = RecordingExecutor(fail_on="INSERT")
        sink = DeltaHistorySink(ex, "/sql/1.0/warehouses/abc", "main.mf_history")
        self.assertEqual(sink.record_scan("prj_1", "readiness", "schema", {}), "RuntimeError: PERMISSION_DENIED: no MODIFY")
        self.assertEqual(sink.last_error, "RuntimeError: PERMISSION_DENIED: no MODIFY")
        self.assertIsNotNone(sink.record_validation([SimpleNamespace(evidence_id="e")]))
        self.assertIsNone(sink.record_readiness("prj_1", []))

    def test_target_must_be_catalog_dot_schema(self) -> None:
        with self.assertRaises(ValueError):
            DeltaHistorySink(RecordingExecutor(), "/sql/1.0/warehouses/abc", "main")


if __name__ == "__main__":
    unittest.main()
