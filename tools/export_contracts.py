"""Write the OpenAPI document and the JSON schemas of the canonical contracts.

    .venv/bin/python tools/export_contracts.py            # writes docs/openapi.json and docs/schemas/
    .venv/bin/python tools/export_contracts.py --out DIR  # somewhere else

The files are generated, never edited by hand. A test fails when the committed copies are out of date.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "docs")
    out = parser.parse_args().out

    from asha_shahayak.api import app
    from asha_shahayak.government_integration.contracts import SCHEMAS

    out.mkdir(parents=True, exist_ok=True)
    (out / "schemas").mkdir(exist_ok=True)
    (out / "openapi.json").write_text(json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for name, schema in SCHEMAS.items():
        document = {"$schema": "https://json-schema.org/draft/2020-12/schema",
                    "title": f"ASHA Sahayak canonical {name} contract", **schema}
        (out / "schemas" / f"{name}.schema.json").write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out / 'openapi.json'} and {len(SCHEMAS)} schemas in {out / 'schemas'}")


if __name__ == "__main__":
    main()
