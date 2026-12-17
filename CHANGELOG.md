# Changelog
All notable changes to this project will be documented in this file.

The format is based on **Keep a Changelog**  
and this project adheres to **Semantic Versioning**.

## [Unreleased]
### Changed
- Documentation cleanup: removed duplicated/obsolete OHADA standards content and stale "NEW" markers in `docs/`.

## [1.0.5] - 2026-12-16
### Added
- `FinancialExtractor.warnings` and `FinancialStatement.warnings`: non-fatal extraction issues (missing optional note sheets, row-count mismatches, multi-year incoherence, coherence-check failures) are captured from logs and exposed as JSON-serializable strings.
- `examples/basic_extraction.py` now creates the output directory before writing the JSON file.

### Fixed
- `discover_financial_files` raises `ValueError` instead of bare `Exception`; invalid Excel files raise a clear `ValueError`.
- `_process_fiche_r1`/`_process_fiche_r2` no longer crash on malformed Fiche R1/R2 sheets; they log a warning and return empty metadata instead.
- Replaced `print()` calls in static plotting with logging; silent exception swallowing now logs at debug level.

## [1.0.4] - 2026-11-06
### Added
- Fiche R1 extraction (`FinancialExtractor._process_fiche_r1`) covering fiscal period, registry, activity, company identity and contact fields (`R1_FIELDS`).
- `CompanyMetadataExtractor.from_fiche_r1` and new `CompanyMetadata` fields populated from Fiche R1 (sigle, address, city, phone, email, postal code/box, activity label, importer code, fiscal year start/end).
- Note schemas for Fiche R1 and Notes 14, 15A, 15B, 20–27, 31, 32, 33 and 34.
- Mapping-style access on `FinancialStatement` (`keys`, `__getitem__`, `__contains__`, `__iter__`, `__len__`).

### Changed
- JSON formatter exports the new company metadata fields.
- Example outputs are no longer shipped in the source distribution.

## [0.1.2] - 2026-05-02
### Fixed
- Corrected PyPI project description by properly including README from docs/.
- Updated MANIFEST.in to include documentation files.

### Changed
- Improved README badge section for a more professional presentation.

## [0.1.1] - 2026-05-01
### Fixed
- Packaging metadata issues preventing PyPI description from rendering.

## [0.1.0] - 2026-04-30
### Added
- Initial stable release of the OHADA Financial Extractor.
