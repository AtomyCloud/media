# AtomyCloud media

Media assets for brands, categories, objects, backgrounds, animations, design and mockups. The first collection serves Atomy Cloud W² Tools (ACWT). **The ACWT selection is empty pending review.** No permission to use artwork follows from access to this repository.

## Where files belong

| Path | Purpose |
| --- | --- |
| [assets/brands/](assets/brands/) | One subject per brand slug |
| [assets/categories/](assets/categories/) | Full ancestor path followed by the category slug |
| [assets/objects/](assets/objects/) | Group and subject slug for reusable artwork |
| [rights/](rights/) | Public evidence, reviewer decisions, exact approved file hashes and dates |
| [LICENSES/](LICENSES/) | Complete license texts referenced by public rights records |
| [schema/v1/](schema/v1/) | Machine-readable rules for source records, collection, withdrawals and output |
| [collections/acwt.json](collections/acwt.json) | Explicit choice of subject IDs and file IDs for ACWT |
| [collections/withdrawn.json](collections/withdrawn.json) | Retired subject IDs, rights IDs and hashes that cannot be reused |
| [tools/catalog.py](tools/catalog.py) | Local validation and deterministic export |

Read [CONTRIBUTING.md](CONTRIBUTING.md) **before uploading any files**, including an original or a pull request. Never publish private letters, identifiers from a shop, customer uploads, scraped images or an unresolved submission. Contact the repository owner privately for evidence review. Use public issues only for references already safe to publish.

## Validate locally

Run from the root of a trusted checkout using Git and Python 3.12. Dependencies belong only to the authoring environment. ACWT and WordPress do not need them.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements.txt
.venv/bin/python -I -B tools/catalog.py
.venv/bin/python -I -B tests/test_catalog.py -v
```

Validation covers all managed records, including unselected files. Tests generate tiny synthetic pixel files and fictional records in temporary directories. They grant no rights and are never an input to a release. To inspect an untrusted data submission, use trusted tooling from the base checkout and pass `--root /path/to/candidate --previous collections/withdrawn.json`. Review tool and workflow changes separately. The [workflow](.github/workflows/validate.yml) uses the base branch validator on pull requests. A maintainer must first establish the trusted tooling on the default branch and configure branch protections and review requirements in GitHub.

## Prepare a candidate after approval

From a clean checkout of the exact reviewed commit, choose a new directory outside the checkout.

```sh
git rev-parse HEAD
.venv/bin/python -I -B tools/catalog.py --export ../acwt-media-candidate
```

An empty selection validates and cannot be exported. A nonempty export produces a candidate `media-lock.json` and a sibling `media/` containing `catalog-v1.json`, reviewed variants, applicable license texts and `NOTICE.txt`. No source originals or internal review fields ship. A separate ACWT reviewer compares the full commit, selected bytes, notices and catalog SHA-256 before accepting the lock in the marketplace repository. The exporter never updates that repository. Re-run the check at release time, including the current withdrawal register. A passing build verifies consistency, never legal authorization.
