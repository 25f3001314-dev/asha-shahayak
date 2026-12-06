"""Public extensibility (marker `govint`): the example connector, the exported contracts and the
committed OpenAPI file. Synthetic data only."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

from asha_shahayak.connectors.base import InvalidFile
from asha_shahayak.db import models
from asha_shahayak.db.enums import ConnectorStatus, SourceMode
from asha_shahayak.government_integration.contracts import (
    REQUIRED_OPERATIONS, SCHEMAS, ResultStatus, execute_operation, missing_operations, supported_operations,
    validate_contract,
)
from asha_shahayak.government_integration.examples.example_state_connector import ExampleStateFileConnector
from asha_shahayak.government_integration.service import ConnectorService
from asha_shahayak.government_integration.synchronization import SyncEngine
from tests.test_database_foundation import make_claim, make_worker
from tests.test_government_integration import UP, box, cfg  # noqa: F401  (fixtures)

pytestmark = pytest.mark.govint

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = (ROOT / "docs" / "templates" / "example_state_payments.csv").read_bytes()


def test_the_example_connector_meets_the_interface_and_says_what_it_cannot_do():
    assert missing_operations(ExampleStateFileConnector) == []
    assert supported_operations(ExampleStateFileConnector) >= {"health_check", "validate_incoming_data", "synchronize"}
    connector = ExampleStateFileConnector(TEMPLATE)
    assert execute_operation(connector, "fetch_workers").status is ResultStatus.NOT_SUPPORTED
    assert execute_operation(connector, "health_check").ok
    assert len(execute_operation(connector, "validate_incoming_data").data) == 2
    assert connector.mode is SourceMode.FILE_IMPORT and "submit_authorized_records" not in REQUIRED_OPERATIONS


def test_the_example_connector_rejects_a_bad_file_whole():
    with pytest.raises(InvalidFile, match="status"):
        ExampleStateFileConnector(TEMPLATE.replace(b"paid", b"settled")).validate_incoming_data()
    with pytest.raises(InvalidFile, match="unknown columns: phone"):
        ExampleStateFileConnector(b"event_id,claim_number,status,occurred_at,phone\n").validate_incoming_data()
    assert not ExampleStateFileConnector(b"nonsense").health_check().ok


def test_the_example_connector_imports_through_the_engine_without_confirming_anything(db, cfg, box):
    worker = make_worker(db, asha_id="ASHA-EX-1")
    make_claim(db, worker, claim_number="CLM-EXAMPLE-1", approved_amount_paise=30000)
    row = ConnectorService(db, UP).create("example_state_payments_file", "Example", SourceMode.FILE_IMPORT,
                                          initial_status=ConnectorStatus.NOT_CONFIGURED)
    engine = SyncEngine(db, UP, box, cfg)
    result = engine.run(row, ExampleStateFileConnector(TEMPLATE), actor_identity="uploader")
    assert result.ok and result.created == 2
    again = engine.run(row, ExampleStateFileConnector(TEMPLATE), actor_identity="uploader")
    assert again.skipped_duplicate_file
    events = db.scalars(sa.select(models.PaymentEventLedger)).all()
    assert len(events) == 2 and {e.verification_result for e in events} == {"schema_valid"}  # not attested
    assert all(not e.is_synthetic and e.source_mode == "file_import" for e in events)
    assert db.scalar(sa.select(sa.func.count()).select_from(models.PaymentTransaction)) == 0


def test_exported_json_schemas_match_the_contracts_in_code():
    folder = ROOT / "docs" / "schemas"
    for name, schema in SCHEMAS.items():
        committed = json.loads((folder / f"{name}.schema.json").read_text(encoding="utf-8"))
        assert committed["properties"] == schema["properties"], f"re-run tools/export_contracts.py ({name})"
    valid = {"source": {"state_code": "UP", "source_system": "x", "source_mode": "mock", "external_id": "1"}}
    assert validate_contract("worker", valid) == []
    assert validate_contract("worker", {**valid, "phone": "9999999999"})  # unknown (personal) field refused


def test_the_committed_openapi_file_is_current():
    from asha_shahayak.api import app

    committed = json.loads((ROOT / "docs" / "openapi.json").read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(app.openapi())), "re-run tools/export_contracts.py"
    assert "/api/v1/integration/webhooks/{state_code}/{connector_code}" in committed["paths"]


def test_export_script_runs_clean(tmp_path):
    result = subprocess.run([sys.executable, "tools/export_contracts.py", "--out", str(tmp_path)],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "openapi.json").exists() and (tmp_path / "schemas" / "claim.schema.json").exists()


def test_the_report_names_only_tests_that_exist():
    import re

    report = (ROOT / "docs/integration/INTEGRATION_TEST_REPORT.md").read_text(encoding="utf-8")
    references = set(re.findall(r"`(tests/[a-z_]+\.py)::(\w+)`", report))
    assert len(references) > 50
    missing = [f"{path}::{name}" for path, name in sorted(references)
               if not re.search(rf"^(async )?def {name}\(", (ROOT / path).read_text(encoding="utf-8"), re.M)]
    assert missing == []
    areas = re.findall(r"^\| (\d+) \|", report, re.M)
    assert [int(a) for a in areas] == list(range(1, 26))
