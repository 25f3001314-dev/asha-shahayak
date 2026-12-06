# Licence attribution

ASHA Sahayak is MIT licensed (`LICENSE`). This page records the third-party projects that were read
while designing the V3 government integration layer, what licence each carries according to its own
licence file, and how the material was used. **No code, schema, text or form definition from either
project was copied into this repository.**

| Project | Commit read | Licence (from the file in the clone) | Use |
|---|---|---|---|
| [ArgusoftOpen/medplat](https://github.com/ArgusoftOpen/medplat) (MEDPlat) | `753b790` | `LICENSE` is the **Eclipse Public License v2.0 (EPL-2.0)**. GitHub also reports EPL-2.0. The Digital Public Goods registry page says ECL-2.0. This conflict is recorded and only the owner can settle it | Read to learn what a health platform of this kind contains and to confirm that it publishes no PFMS, FAMS or ASHA payment integration. Code search only, nothing executed. No code reused |
| [NirvyaLabs/Krama-Core](https://github.com/NirvyaLabs/Krama-Core) | `5275999` | **Apache License 2.0** (`LICENSE` file) | Only its README and directory layout were read, as a pattern reference for health interoperability concerns (connector, retry, circuit breaker and health modules). ASHA Sahayak's own code was written independently |

## Consequences

* Because nothing was copied, neither licence's notice or source-availability obligations attach to
  this repository. EPL-2.0 is weak copyleft: copying any MEDPlat file would carry obligations that this
  project does not want, so none was copied.
* If any Krama-Core file is ever adapted, Apache-2.0 requires keeping its licence and copyright notice,
  marking changes, and carrying any NOTICE text. Add the entry here at that time.
* ASHA Sahayak's business logic (the ledger, status rules, reconciliation, timeline, state isolation)
  does not import or depend on either project or on any third-party health framework. Third-party
  *libraries* it does use (FastAPI, SQLAlchemy, Alembic, cryptography, httpx, PyJWT and others) are listed with
  hashes in `requirements.lock` under their own licences.
* No proprietary or restricted code was used. Government documents that could not be read are marked
  "not verified" in `docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md` and nothing relies on them.

The clones were kept outside the repository and are not committed.
