"""
Main OHADA Financial Data Extractor

Handles Excel file parsing and financial data extraction according to
OHADA accounting standards.
"""

import contextlib
import contextvars
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from zipfile import BadZipFile

import numpy as np
import openpyxl
from dateutil.relativedelta import relativedelta
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.worksheet import Worksheet

from .schemas import (
    FILE_EXTENSIONS,
    OHADA_NOTES,
    OHADA_STATEMENTS,
    OTHER_ACCOUNTS,
    R1_FIELDS,
)
from .statement import FinancialStatement

logger = logging.getLogger(__name__)


# Context variable binding the extractor whose warnings lists should receive
# log records while an extraction is running. ``None`` outside extraction,
# so warnings emitted at other times are not collected.
_warnings_capture: contextvars.ContextVar = contextvars.ContextVar("ohada_extractor_warnings", default=None)


class _ExtractionLogHandler(logging.Handler):
    """
    Routes WARNING+ records from the ohada_extractor package into the
    warnings lists of the extractor bound by the active extraction
    (see ``_warnings_capture``).

    Each record produces:
    - a human-readable string in ``extractor.warnings``
    - a structured dict in ``extractor.warning_records`` with a stable
      ``code``, ``severity``, ``message`` and ``details``. Call sites pass
      ``extra={"warning_code": ..., "warning_details": {...}}`` to
      ``logger.warning``; uncoded records get ``GENERIC_WARNING``.

    A single shared instance is used: extractors never attach their own
    handlers, so long-lived processes cannot accumulate handlers (and the
    extractors they reference) on the package logger.
    """

    def emit(self, record: logging.LogRecord) -> None:
        extractor = _warnings_capture.get()
        if extractor is None:
            return
        try:
            extractor.warnings.append(f"{record.levelname}: {record.getMessage()}")
            extractor.warning_records.append(
                {
                    "code": getattr(record, "warning_code", None) or "GENERIC_WARNING",
                    "severity": record.levelname.lower(),
                    "message": record.getMessage(),
                    "details": getattr(record, "warning_details", None) or {},
                }
            )
        except Exception:
            self.handleError(record)


_EXTRACTION_LOG_HANDLER = _ExtractionLogHandler(level=logging.WARNING)


class FinancialExtractor:
    """
    Extract financial data from OHADA-compliant Excel financial statements.

    Supports:
    - Balance sheets (Bil-an Paysage) with Gross/Amortization/Net tracking
    - Income statements (Compte de Résultat)
    - Cash flow statements (Tableau des Flux de Trésorerie)
    - Multi-year consolidation
    - JSON export
    """

    # ---------------------------------------------------------
    # 1. INITIALIZATION
    # ---------------------------------------------------------
    def __init__(self):
        self._workbook: Optional[openpyxl.Workbook] = None
        self._raw_data: dict = {}
        self.warnings: List[str] = []
        self.warning_records: List[Dict[str, Any]] = []
        # addHandler deduplicates: the shared handler is attached once
        logging.getLogger("ohada_extractor").addHandler(_EXTRACTION_LOG_HANDLER)

    @contextlib.contextmanager
    def _capture_warnings(self):
        """Bind this extractor's warnings lists for the duration of the block."""
        token = _warnings_capture.set(self)
        try:
            yield
        finally:
            _warnings_capture.reset(token)

    # ---------------------------------------------------------
    # 2. PUBLIC API (Top-level methods)
    # ---------------------------------------------------------
    @staticmethod
    def discover_financial_files(
        directory, extension=".xlsx", min_files=2, max_files=100, include_subdirectories=False
    ) -> list:
        """
        Reads all files of a specified type in a directory.
        """
        if directory is None:
            raise ValueError("The directory path cannot be None.")

        if not isinstance(directory, str):
            raise ValueError("The directory path must be a string.")

        if not os.path.isdir(directory):
            raise ValueError(f"The path '{directory}' is not a valid directory.")

        if extension.lower() not in FILE_EXTENSIONS:
            raise ValueError(f"Unsupported file extension '{extension}'. Supported extensions are: {FILE_EXTENSIONS}")

        list_of_files = []

        for root, _dirs, files in os.walk(directory):
            if not include_subdirectories and root != directory:
                continue
            for file in files:
                if file.lower().endswith(extension.lower()):
                    full_path = os.path.join(root, file)
                    list_of_files.append(full_path)

        if len(list_of_files) < min_files:
            logger.error(f" Less than {min_files} files found.")
            raise ValueError(f"There are less than {min_files} files of type '{extension}' in the directory.")
        elif len(list_of_files) > max_files:
            logger.error(f" More than {max_files} files found.")
            raise ValueError(f"There are more than {max_files} files of type '{extension}' in the directory.")

        logger.info(f"{len(list_of_files)} files found:")
        list_of_files.sort()
        for file in list_of_files:
            logger.info(f"  - {file}")

        return list_of_files

    def extract_from_excel(
        self,
        file_path: Union[str, Path],
        validate_coherence: bool = False,
    ) -> "FinancialStatement":
        """
        Extract financial data from a single OHADA Excel file.

        Args:
            file_path: Path to the Excel file
            validate_coherence: If True, run OHADA coherence validation after extraction

        Returns:
            FinancialStatement object with extracted data

        Raises:
            FileNotFoundError: If file doesn't exist
            ValueError: If required sheets are missing
        """
        self.warnings.clear()
        self.warning_records.clear()
        with self._capture_warnings():
            return self._extract_single(file_path, validate_coherence=validate_coherence)

    def _extract_single(
        self,
        file_path: Union[str, Path],
        validate_coherence: bool = False,
    ) -> "FinancialStatement":
        """
        Internal extraction for one file. Does not reset ``self.warnings``;
        the returned statement only carries the warnings emitted during
        this call.
        """
        warnings_start = len(self.warnings)
        records_start = len(self.warning_records)
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        # Reset state for this specific execution thread
        self._raw_data = {}
        try:
            self._workbook = openpyxl.load_workbook(file_path, data_only=True)
        except (InvalidFileException, BadZipFile) as e:
            raise ValueError(f"Not a valid Excel file: {file_path}") from e
        self._validate_sheets()
        self._extract_all_statements()
        self._extract_all_notes()

        # Extract periods from headers
        periods = self._extract_periods()

        from .statement import FinancialStatement

        statement = FinancialStatement(
            _asset_data=self._raw_data.get("assets"),
            _liability_data=self._raw_data.get("liabilities"),
            _income_data=self._raw_data.get("income"),
            _cashflow_data=self._raw_data.get("cashflow"),
            _other_data=self._raw_data.get("other"),
            notes=self._raw_data.get("notes"),
            periods=periods,
            file_path=str(file_path),
        )

        if validate_coherence:
            statement.validate_coherence(raise_on_error=True)

        statement.warnings = list(self.warnings[warnings_start:])
        statement.warning_details = list(self.warning_records[records_start:])
        return statement

    def extract_over_period(
        self,
        file_list: List[Union[str, Path]],
        validate_coherence: bool = False,
    ) -> "FinancialStatement":
        """
        Extract and consolidate financial data from multiple files across years.

        Args:
            file_list: List of Excel file paths
            validate_coherence: If True, run OHADA coherence validation after consolidation

        Returns:
            Consolidated FinancialStatement
        """
        if len(file_list) < 2:
            raise ValueError("Minimum 2 files required for period analysis")

        self.warnings.clear()
        self.warning_records.clear()
        with self._capture_warnings():
            return self._consolidate_over_period(file_list, validate_coherence=validate_coherence)

    def _consolidate_over_period(
        self,
        file_list: List[Union[str, Path]],
        validate_coherence: bool = False,
    ) -> "FinancialStatement":
        """Multi-file consolidation body; runs inside the caller's warning capture."""
        statements = []

        # Extract each file individually
        for file_path in file_list:
            statements.append(self._extract_single(file_path))

        # Initialize combined arrays using the first statement
        first = statements[0]
        combined_asset = np.hstack(
            (
                np.insert(first._asset_data.copy()[:, [0, -1]], [1], [np.nan, np.nan], axis=1),
                first._asset_data.copy()[:, 1:-1],
            )
        )
        combined_liabilities = np.hstack(
            (
                first._liability_data.copy()[:, [0, -1]],
                first._liability_data.copy()[:, 1:-1],
            )
        )
        combined_income = np.hstack((first._income_data.copy()[:, [0, -1]], first._income_data.copy()[:, 1:-1]))
        combined_cashflow = np.hstack(
            (
                first._cashflow_data.copy()[:, [0, -1]],
                first._cashflow_data.copy()[:, 1:-1],
            )
        )
        combined_other = np.hstack((first._other_data.copy()[:, [0, -1]], first._other_data.copy()[:, 1:-1]))
        combined_notes = first.notes

        # Merge subsequent years
        for stmt in statements[1:]:
            combined_asset = self._merge_period_data(
                combined_asset,
                stmt._asset_data,
                combined_col=combined_asset.shape[1] - 1,
                new_col=4,
                label="asset",
            )

            combined_liabilities = self._merge_period_data(
                combined_liabilities,
                stmt._liability_data,
                combined_col=combined_liabilities.shape[1] - 1,
                new_col=2,
                label="liabilities",
            )

            combined_income = self._merge_period_data(
                combined_income,
                stmt._income_data,
                combined_col=combined_income.shape[1] - 1,
                new_col=2,
                label="income",
            )

            combined_cashflow = self._merge_period_data(
                combined_cashflow,
                stmt._cashflow_data,
                combined_col=combined_cashflow.shape[1] - 1,
                new_col=2,
                label="cashflow",
            )

            combined_other = self._merge_period_data(
                combined_other,
                stmt._other_data,
                combined_col=combined_other.shape[1] - 1,
                new_col=2,
                label="other",
            )

            combined_notes = self._merge_notes(combined_notes, stmt.notes)

        # Build periods list (sorted by year)
        periods = [stmt.periods[0] for stmt in statements]
        periods.insert(0, first.periods[1])

        # Replace None value with 0
        for tmp_data in [
            combined_asset,
            combined_liabilities,
            combined_income,
            combined_cashflow,
            combined_other,
        ]:
            tmp_data[np.where(tmp_data == None)] = 0

        # Return a proper FinancialStatement
        statement = FinancialStatement(
            _asset_data=combined_asset,
            _liability_data=combined_liabilities,
            _income_data=combined_income,
            _cashflow_data=combined_cashflow,
            _other_data=combined_other,
            notes=combined_notes,
            periods=periods,
            file_path=";".join(str(p) for p in file_list),
        )

        if validate_coherence:
            statement.validate_coherence(raise_on_error=True)

        statement.warnings = list(self.warnings)
        statement.warning_details = list(self.warning_records)
        return statement

    def extract_from_directory(
        self,
        directory: str,
        extension: str = ".xlsx",
        min_files: int = 1,
        max_files: int = 100,
        include_subdirectories: bool = False,
        validate_coherence: bool = False,
    ) -> "FinancialStatement":
        """
        High-level method:
        Extract financial data from all OHADA Excel files in a directory.

        - If 1 file → extract_from_excel
        - If 2+ files → extract_over_period (multi-year consolidation)

        Args:
            directory (str): Path to directory containing Excel files.
            extension (str): File extension to filter (default: .xlsx)
            min_files (int): Minimum number of files required.
            max_files (int): Maximum number of files allowed.
            include_subdirectories (bool): Whether to scan subfolders.
            validate_coherence (bool): Whether to validate coherence after extraction.

        Returns:
            FinancialStatement
        """

        # 1. Get list of files
        file_list = self.discover_financial_files(
            directory=directory,
            extension=extension,
            min_files=min_files,
            max_files=max_files,
            include_subdirectories=include_subdirectories,
        )

        # 2. Sort files by year (important for multi-year consolidation)
        def extract_year_from_filename(path):
            # Try to detect a year in the filename
            name = os.path.basename(path)
            for token in name.replace("-", "_").split("_"):
                if token.isdigit() and len(token) == 4:
                    return int(token)
            return 0  # fallback

        file_list.sort(key=extract_year_from_filename)

        # 3. Single file → simple extraction
        if len(file_list) == 1:
            return self.extract_from_excel(file_list[0], validate_coherence=validate_coherence)

        # 4. Multi-year → consolidated extraction
        return self.extract_over_period(file_list, validate_coherence=validate_coherence)

    # ---------------------------------------------------------
    # 3. CORE EXTRACTION PIPELINE
    # ---------------------------------------------------------
    def _validate_sheets(self):
        """Check that required sheets exist in workbook."""

        if not self._workbook:
            raise ValueError("No active workbook loaded.")

        workbook_sheets = {" ".join(s.split()).lower() for s in self._workbook.sheetnames}
        required_sheets = {stmt.sheet_name.lower() for stmt in OHADA_STATEMENTS.values()}
        missing = required_sheets - workbook_sheets
        if missing:
            raise ValueError(f"Missing required sheets: {missing}")
        logger.info("Workbook validated: all required sheets present")

    def _extract_all_statements(self):
        """Extract data from all financial statement sheets."""
        for key, stmt_config in OHADA_STATEMENTS.items():
            sheet = self._get_sheet(stmt_config.sheet_name)
            if sheet:
                data = self._extract_sheet_data(
                    sheet,
                    stmt_config.start_account,
                    stmt_config.end_account,
                    stmt_config.account_count,
                    stmt_config.columns_idx,
                    stmt_config.lines_idx,
                )
                if key == "other_last_years":
                    data[:, 0] = [item[1] for item in OTHER_ACCOUNTS]

                self._raw_data[key.split("_")[0]] = data

    def _get_sheet(self, sheet_name: str) -> Optional[Worksheet]:
        """Get worksheet by normalized name."""
        if not self._workbook:
            return None

        for ws in self._workbook.worksheets:
            if " ".join(ws.title.split()).lower() == sheet_name.lower():
                return ws
        return None

    def _extract_sheet_data(
        self,
        sheet: Worksheet,
        start_code: str,
        end_code: str,
        length: int,
        columns: tuple[int, ...],
        lines: tuple[int, ...],
        strict: bool = True,
        pre_process: bool = False,
    ) -> np.ndarray | tuple[np.ndarray, np.ndarray]:
        """
        Extract financial data from sheet between start and end codes.

        Args:
            sheet: Worksheet to extract from
            start_code: Starting account code (e.g., 'AD')
            end_code: Ending account code (e.g., 'BZ')
            length: Expected number of rows
            columns (tuple[int, ...], optional): the column indices to extract. if not provides, all columns will be
            extracts. Defaults to None.
            lines (tuple[int, ...], optional): The row indices to extract. if not provides, all rows will be extracts.
                        Defaults to None.
            strict (bool): If True, the function will make sure that the table extracted has exactly the same number of
                        rows as the number of rows specified in parameter length
            pre_process (bool): If True, the function will pre-process the data and return both raw data
                        and pre-processed data.

        Returns:
            NumPy array with extracted data
        """
        raw_data = []
        start = False
        liability_column_idx = 7

        for row in sheet.iter_rows(values_only=True):
            if row[0] is None and end_code not in [str(val).upper() for val in row[1:]]:
                # if all(val is None or val == '' for val in row):
                continue

            # Check if we've found the start code
            if start_code.upper() in str(row).strip().upper():
                if start_code == "CA" and row[liability_column_idx] is not None:
                    if row[liability_column_idx].strip().upper() == start_code.upper():
                        start = True
                    elif start:
                        pass
                    else:
                        continue
                    raw_data.append(row[liability_column_idx:])
                else:
                    if row[0].strip().upper() == start_code.upper():
                        start = True
                    elif start:
                        pass
                    else:
                        continue
                    raw_data.append(row)
            # Check if we've found the end code
            elif str(end_code).upper() in [str(val).strip().upper() for val in row]:
                if start_code == "CA":
                    if start and str(end_code).upper() == str(row[liability_column_idx]).strip().upper():
                        raw_data.append(row[liability_column_idx:])
                        break
                else:
                    if start and (
                        str(end_code).upper() == str(row[0]).strip().upper()
                        or str(end_code).upper() == str(row[1:]).strip().upper()
                    ):
                        raw_data.append(row)
                        break
            # Extract data between start and end
            elif start:
                if start_code == "CA":
                    if row[liability_column_idx] is None:
                        continue
                    else:
                        raw_data.append(row[liability_column_idx:])
                else:
                    raw_data.append(row)

        if (strict and len(raw_data) == length) or (strict is False and len(raw_data) <= length):
            if columns is None:
                if lines is None:
                    return np.array(raw_data)
                else:
                    if not pre_process:
                        return np.array(raw_data)[lines, :]
                    else:
                        return np.array(raw_data), np.array(raw_data)[:, lines]
            else:
                if lines is None:
                    if not pre_process:
                        return np.array(raw_data)[:, columns]
                    else:
                        return np.array(raw_data), np.array(raw_data)[:, columns]
                else:
                    if not pre_process:
                        return np.array(raw_data)[np.ix_(lines, columns)]
                    else:
                        return (
                            np.array(raw_data),
                            np.array(raw_data)[np.ix_(lines, columns)],
                        )
        else:
            logger.warning(
                f"Expected {length} rows, got {len(raw_data)} "
                f"for range {start_code}-{end_code} in sheet '{sheet.title}'",
                extra={
                    "warning_code": "ROW_COUNT_MISMATCH",
                    "warning_details": {
                        "expected_rows": length,
                        "actual_rows": len(raw_data),
                        "account_range": f"{start_code}-{end_code}",
                        "sheet": sheet.title,
                    },
                },
            )
            return np.array(raw_data)

    def _extract_periods(self) -> List[str]:
        """Extract period dates from first available sheet."""
        for ws in self._workbook.worksheets:
            if ws.title.strip().lower() == "fiche r1":
                # Look for dates in header row (usually row 13 Fiche R1)
                cell = ws.cell(row=13, column=6)
                # Check if the cell has a value
                if cell.value:
                    # If the value is a date, format it and return
                    if isinstance(cell.value, datetime):
                        return [
                            cell.value.strftime("%Y-%m-%d"),
                            (cell.value - relativedelta(years=1)).strftime("%Y-%m-%d"),
                        ]  # Return as a string in YYYY-MM-DD format

                    # If the value is a string and can be converted to a date
                    try:
                        parsed_date = datetime.strptime(cell.value, "%Y-%m-%d")  # Adjust format if needed
                        return [
                            str(cell.value),  # Current string value
                            (parsed_date - relativedelta(years=1)).strftime("%Y-%m-%d"),  # Date one year before
                        ]
                    except ValueError:
                        # Handle case where string can't be parsed as date
                        logger.debug(f"Could not parse period date {cell.value!r} in 'Fiche R1'")
                        continue
        # Calculate the last day of the previous year
        last_day_last_year = datetime(datetime.now().year - 1, 12, 31)
        return [
            last_day_last_year.strftime("%Y-%m-%d"),
            (last_day_last_year - relativedelta(years=1)).strftime("%Y-%m-%d"),
        ]  # Return formatted last day of last year

    # ---------------------------------------------------------
    # 4. NOTES EXTRACTION SUBSYSTEM
    # ---------------------------------------------------------
    def _extract_all_notes(self):
        """
        Extract all OHADA notes (annexes) defined in OHADA_NOTES.
        Handles:
        - optional sheets (skips missing ones)
        - special sheets (Fiche R2, NOTE 5, NOTE 30)
        - raw + preprocessed extraction
        - multi-key notes (e.g., Fiche R2)
        """
        self._raw_data["notes"] = {}

        # Normalize sheet names for lookup
        sheet_map = {ws.title.strip().lower(): ws for ws in self._workbook.worksheets}

        for _note_id, cfg in OHADA_NOTES.items():
            sheet_key = cfg.sheet_name.lower().strip()

            # Skip missing sheets (notes are optional)
            if sheet_key not in sheet_map:
                logger.warning(
                    f"Note sheet '{cfg.sheet_name}' not found — skipping.",
                    extra={
                        "warning_code": "NOTE_SHEET_MISSING",
                        "warning_details": {"sheet": cfg.sheet_name, "note": _note_id},
                    },
                )
                continue

            sheet = sheet_map[sheet_key]

            # ---------------------------------------------------------
            # SPECIAL NOTES (custom logic)
            # ---------------------------------------------------------
            if cfg.is_special:

                # Extract raw data only
                raw_value = self._extract_sheet_data(
                    sheet,
                    cfg.start_marker,
                    cfg.end_marker,
                    cfg.expected_rows,
                    cfg.columns_idx,
                    cfg.lines_idx,
                    strict=False,
                    pre_process=False,
                )

                # FICHE R1 special processing
                if cfg.sheet_name == "Fiche R1":
                    preprocess_value = self._process_fiche_r1(raw_value)

                # FICHE R2 special processing
                elif cfg.sheet_name == "Fiche R2":
                    preprocess_value = tuple(self._process_fiche_r2(raw_value))

                # NOTE 5 / NOTE 30 special preprocessing
                elif cfg.preprocess_rules:
                    preprocess_value = self._preprocess_note_data(
                        np.squeeze(raw_value),
                        columns=cfg.preprocess_rules.get("columns"),
                        refs=cfg.preprocess_rules.get("refs"),
                    )

                else:
                    preprocess_value = None

            # ---------------------------------------------------------
            # STANDARD NOTES (raw + preprocessed)
            # ---------------------------------------------------------
            else:
                raw_value, preprocess_value = self._extract_sheet_data(
                    sheet,
                    cfg.start_marker,
                    cfg.end_marker,
                    cfg.expected_rows,
                    cfg.columns_idx,
                    cfg.lines_idx,
                    strict=True,
                    pre_process=True,
                )

            # ---------------------------------------------------------
            # STORE RESULTS
            # ---------------------------------------------------------
            if isinstance(cfg.keys, str):
                # Single note
                self._raw_data["notes"][cfg.keys] = {
                    "name": cfg.names,
                    "raw_value": raw_value,
                    "preprocess_value": preprocess_value,
                }

            else:
                # Multi-key note (e.g., Fiche R2)
                for i, key in enumerate(cfg.keys):
                    self._raw_data["notes"][key] = {
                        "name": cfg.names[i],
                        "raw_value": raw_value,
                        "preprocess_value": preprocess_value[i],
                    }

    # ---------------------------------------------------------
    # 5. NOTES HELPER METHODS
    # ---------------------------------------------------------
    def _preprocess_note_data(self, data, rows=None, columns=None, refs=None):
        """
        Preprocess note data by extracting specific rows/columns or filtering by reference labels.
        Converts None to 0 and returns a numeric numpy array.
        """
        # Replace None with 0
        data = np.where(data == None, 0, data)

        # Case 1: reference-based extraction
        if refs is not None:
            ref_indices = np.isin(data[:, 0], refs).nonzero()[0]
            if len(ref_indices) > 0:
                extracted = data[ref_indices]
                if columns is not None:
                    extracted = extracted[:, columns]
                else:
                    extracted = extracted[:, 1:]
                return extracted.astype(float)
            return np.array([])

        # Case 2: row slicing
        if rows is not None:
            data = data[rows]

        # Case 3: column slicing
        if columns is not None:
            data = data[:, columns]
        else:
            data = data[:, 1:]

        return data

    def _process_fiche_r2(self, raw_data):
        """
        Process Fiche R2 data into structured blocks:
        - Identification
        - Revenue breakdown
        """
        # Replace None with 0
        data = np.array([tuple(0 if x is None else x for x in row) for row in raw_data])

        # Expected layout: at least 6 rows and 16 columns
        if data.ndim != 2 or data.shape[0] < 6 or data.shape[1] < 16:
            logger.warning(
                f"Fiche R2 has unexpected shape {data.shape} — company metadata may be incomplete.",
                extra={
                    "warning_code": "FICHE_R2_UNEXPECTED_SHAPE",
                    "warning_details": {"shape": list(data.shape)},
                },
            )
            return np.empty((0, 2)), np.empty((0, 2))

        # Block A: legal form, HQ, number of establishments
        a = self._convert_array(np.insert(data[np.ix_((0, 2, 3), (0, 5, 6, 7))], 1, 0, axis=1))

        # Block B: tax regime, establishments abroad
        b = self._convert_array(np.insert(data[np.ix_((1, 4), (0, 5, 6))], (1, 2), 0, axis=1))

        # Block C: first year of operation
        c = self._convert_array(data[np.ix_([5], (0, 5, 6, 7, 8, 9))])

        # Block D: ownership structure
        d = data[np.ix_((0, 1, 2), (11, 15))]

        stacked = np.vstack((a, b, c, d))

        # Revenue breakdown
        e = data[7:, (0, 5, 6, 7, 8, 9, 10, 14, 15)]
        income_breakdown = np.hstack((self._convert_array(e[:, :-2]), e[:, -2:]))

        return stacked, income_breakdown

    def _process_fiche_r1(self, raw_data, as_array: bool = True):
        """
        Process Fiche R1 data into structured blocks
        """
        data = np.array(raw_data, dtype=object)
        result = {}

        # Fiche R1 layout expects rows ZA..ZI (indices 0-8)
        if data.ndim != 2 or data.shape[0] < 9:
            logger.warning(
                f"Fiche R1 has insufficient rows ({data.shape[0] if data.ndim == 2 else 0}, "
                f"expected at least 9) — company metadata may be incomplete.",
                extra={
                    "warning_code": "FICHE_R1_INSUFFICIENT_ROWS",
                    "warning_details": {
                        "rows": data.shape[0] if data.ndim == 2 else 0,
                        "expected_rows": 9,
                    },
                },
            )
            if as_array:
                return np.array([[f, None] for f in R1_FIELDS], dtype=object)
            return result

        # Helper: collect non-None values of a given type from a row
        def row_values(
            row,
            types=(str, int, float, datetime),
            exclude_prefixes=("ZA", "ZB", "ZC", "ZD", "ZE", "ZF", "ZG", "ZH", "ZI"),
        ):
            vals = []
            for cell in row:
                if cell is None:
                    continue
                if isinstance(cell, str) and cell.strip().startswith(exclude_prefixes):
                    continue
                if isinstance(cell, types):
                    vals.append(cell)
            return vals

        # --- ZA: EXERCICE COMPTABLE (two periods in the same row) ---
        za_row = data[0]
        # Find all date pairs in the row
        all_matches = []
        for cell in za_row:
            if isinstance(cell, str):
                all_matches.extend(re.findall(r"\d{2}/\d{2}/\d{4}", cell))

        # First match = current period, second = next period
        if len(all_matches) >= 1:
            result["za_du"] = datetime.strptime(all_matches[0], "%d/%m/%Y")
        if len(all_matches) >= 2:
            result["za_au"] = datetime.strptime(all_matches[1], "%d/%m/%Y")

        # --- ZB: DATE D'ARRETE (datetime) ---
        zb_vals = []
        for c in data[1]:
            if isinstance(c, datetime):
                zb_vals.append(c)
            elif isinstance(c, str) and re.fullmatch(r"\d{2}/\d{2}/\d{4}", c.strip()):
                zb_vals.append(datetime.strptime(c.strip(), "%d/%m/%Y"))

        if zb_vals:
            result["zb_arrete"] = zb_vals[0]

        # --- ZC: EXERCICE PRECEDANT ---
        zc_row = data[2]
        # datetime object in the row
        for cell in zc_row:
            if isinstance(cell, datetime):
                result["zc_exercice_precedant"] = cell
            elif isinstance(cell, str) and re.fullmatch(r"\d{2}/\d{2}/\d{4}", cell.strip()):
                result["zc_exercice_precedant"] = datetime.strptime(cell.strip(), "%d/%m/%Y")
        # duration (int)
        for cell in zc_row:
            if isinstance(cell, (int, np.integer)) and cell != 0:
                result["zc_duree_mois"] = int(cell)
                break

        # --- ZD: Greffe / N° Registre / N° Répertoire (strings) ---
        zd_vals = [c for c in data[3] if isinstance(c, str) and c.strip()]
        zd_labels = {"ZD", "Greffe", "N° Registre du commerce", "N° Répertoire des entités"}
        zd_vals = [c for c in zd_vals if c.strip() not in zd_labels]
        if zd_vals:
            result["zd_greffe"] = zd_vals[0]
        if len(zd_vals) > 1:
            result["zd_registre"] = zd_vals[1]
        if len(zd_vals) > 2:
            result["zd_repertoire"] = zd_vals[2]

        # --- ZE: caisse / code importateur / code activité ---
        ze_vals = [c for c in data[4] if isinstance(c, str) and c.strip()]
        ze_labels = {"ZE", "N° de caisse sociale", "N° Code Importateur", "Code activité principale"}
        ze_vals = [c for c in ze_vals if c.strip() not in ze_labels]
        if ze_vals:
            result["ze_caisse"] = ze_vals[0]
        if len(ze_vals) > 1:
            result["ze_code_importateur"] = ze_vals[1]
        if len(ze_vals) > 2:
            result["ze_code_activite"] = ze_vals[2]

        # --- ZF: entreprise ---
        zf_vals = [c for c in data[5] if isinstance(c, str) and c.strip()]
        zf_labels = {"ZF", "Désignation de l'entreprise", "Sigle"}
        zf_vals = [c for c in zf_vals if c.strip() not in zf_labels]
        if zf_vals:
            result["zf_entreprise"] = zf_vals[0]
        if len(zf_vals) > 1:
            result["zf_sigle"] = zf_vals[1]

        # --- ZG: téléphone / email / code / BP / ville ---
        zg_vals = [
            (str(int(c)) if isinstance(c, float) and c == int(c) else str(c).strip())
            for c in data[6]
            if (isinstance(c, str) and c.strip()) or isinstance(c, (int, float))
        ]
        zg_labels = {"ZG", "N° de Téléphone", "Email", "Code", "BP", "Ville"}
        zg_vals = [c for c in zg_vals if c.strip() not in zg_labels]
        if zg_vals:
            result["zg_telephone"] = zg_vals[0]
        if len(zg_vals) > 1:
            result["zg_email"] = zg_vals[1]
        if len(zg_vals) > 2:
            result["zg_code"] = zg_vals[2]
        if len(zg_vals) > 3:
            result["zg_bp"] = zg_vals[3]
        if len(zg_vals) > 4:
            result["zg_ville"] = zg_vals[4]

        # --- ZH: adresse ---
        zh_vals = [c for c in data[7] if isinstance(c, str) and c.strip()]
        zh_labels = {"ZH", "Adresse géographique complète (Immeuble, Rue, Quartier, Ville,Pays)"}
        zh_vals = [c for c in zh_vals if c.strip() not in zh_labels]
        if zh_vals:
            result["zh_adresse"] = zh_vals[0]

        # --- ZI: activité ---
        zi_vals = [c for c in data[8] if isinstance(c, str) and c.strip()]
        zi_labels = {"ZI", "Désignation précise de l'activité principale exercée par l'entreprise"}
        zi_vals = [c for c in zi_vals if c.strip() not in zi_labels]
        if zi_vals:
            result["zi_activite"] = zi_vals[0]

        if as_array:
            return np.array([[f, result.get(f)] for f in R1_FIELDS], dtype=object)

        return result

    # ---------------------------------------------------------
    # 6. MULTI-YEAR CONSOLIDATION
    # ---------------------------------------------------------
    @staticmethod
    def _check_data_coherence(finStatY: np.ndarray, finStatLY: np.ndarray, i: int, j: int) -> bool:
        """
        Checks whether the financial data for a given column is consistent
        between the current year and the previous year.
        Checks whether the financial data for a given column is consistent between
        the current year and the previous year.

        Args:
            finStatY (np.ndarray): Financial statements for the current year.
            finStatLY (np.ndarray): Financial statements for the previous year.
            i (int): Column index in `finStatY` to validate.
            j (int): Column index in `finStatLY` to validate.

        Returns:
            bool: True if the values in column `i` of the current year are identical
            to the values in column `j` of the previous year.
            False otherwise.
        """
        # finStatY[finStatY[:, i] == None, i] = 0
        # finStatLY[finStatLY[:, j] == None, j] = 0

        # if np.array_equal(finStatY[:, i], finStatLY[:, j]):
        #     return True
        # else:
        #     return False
        col_y = np.where(finStatY[:, i] == None, 0, finStatY[:, i])
        col_ly = np.where(finStatLY[:, j] == None, 0, finStatLY[:, j])
        return bool(np.array_equal(col_y, col_ly))

    @staticmethod
    def _merge_period_data(
        combined: np.ndarray,
        new_data: np.ndarray,
        combined_col: int,
        new_col: int,
        label: str,
    ) -> np.ndarray:
        """
        Merge multi-year financial data with coherence checking.

        Args:
            combined: Existing consolidated data
            new_data: Newly extracted data for the next year
            combined_col: Column index in `combined` to compare
            new_col: Column index in `new_data` to compare
            label: Name of the statement (for logging)

        Returns:
            Updated combined array (or unchanged if incoherent)
        """
        if FinancialExtractor._check_data_coherence(combined, new_data, combined_col, new_col):
            return np.hstack((combined, new_data[:, 1:-1]))
        else:
            logger.warning(
                f"Incoherence found in {label} data between years.",
                extra={
                    "warning_code": "PERIOD_DATA_INCOHERENCE",
                    "warning_details": {"statement": label},
                },
            )
            return combined

    @staticmethod
    def _merge_notes(notes1: dict, notes2: dict) -> dict:
        """
        Merge notes across years.
        - Keeps notes even if missing in one year
        - Handles raw_value and preprocess_value
        - Avoids duplicating the first column of raw_value
        - Handles tuple preprocess values (e.g., Fiche R2)
        """
        result = {}

        all_keys = set(notes1.keys()) | set(notes2.keys())

        for key in all_keys:
            n1 = notes1.get(key)
            n2 = notes2.get(key)

            # Case 1: note exists only in year 1
            if n1 is not None and n2 is None:
                result[key] = n1
                continue

            # Case 2: note exists only in year 2
            if n1 is None and n2 is not None:
                result[key] = n2
                continue

            # Case 3: note exists in both years → merge
            raw1 = n1["raw_value"]
            raw2 = n2["raw_value"]

            # Handle tuple preprocess values (Fiche R2)
            pre1 = n1["preprocess_value"]
            pre2 = n2["preprocess_value"]

            # Merge raw_value (avoid duplicating first column)
            merged_raw = np.hstack((raw1, raw2[:, 1:]))

            # Merge preprocess_value
            if isinstance(pre1, tuple):
                # Fiche R2 case: merge each element separately
                merged_pre = tuple(
                    (np.hstack((pre1[i], pre2[i][:, 1:])) if isinstance(pre1[i], np.ndarray) else pre1[i])
                    for i in range(len(pre1))
                )
            else:
                merged_pre = np.hstack((pre1, pre2))

            result[key] = {
                "name": n1["name"],
                "raw_value": merged_raw,
                "preprocess_value": merged_pre,
            }

        return result

    # ---------------------------------------------------------
    # 7. LOW-LEVEL UTILITIES
    # ---------------------------------------------------------
    def _is_nested_tuple(self, data) -> bool:
        if isinstance(data, tuple):
            for element in data:
                if isinstance(element, tuple) or self._is_nested_tuple(element):
                    return True
        return False

    def _convert_array(self, data: np.ndarray) -> np.ndarray:
        """
        Convert a numpy array containing strings/integers into a 2-column array:
        - Column 0: original first column
        - Column 1: concatenation of remaining columns (as strings)
        """
        result = np.empty((data.shape[0], 2), dtype="object")

        # First column unchanged
        result[:, 0] = data[:, 0]

        # Combine remaining columns into a single string
        for i in range(data.shape[0]):
            result[i, 1] = "".join(map(str, data[i, 1:]))

        return result
