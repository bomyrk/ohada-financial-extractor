# OHADA Financial Extractor

Extract and normalize financial data from OHADA-compliant Excel financial statements.


<p align="center">

  <!-- Version PyPI -->
  <a href="https://pypi.org/project/ohada-financial-extractor/">
    <img src="https://img.shields.io/pypi/v/ohada-financial-extractor?color=4c1&label=PyPI%20Version" alt="PyPI Version">
  </a>

  <!-- Python versions -->
  <a href="https://www.python.org/downloads/">
    <img src="https://img.shields.io/pypi/pyversions/ohada-financial-extractor?label=Python&color=306998" alt="Python Versions">
  </a>

  <!-- Build Status -->
  <a href="https://github.com/bomyrk/ohada-financial-extractor/actions/workflows/ci.yml">
    <img src="https://github.com/bomyrk/ohada-financial-extractor/actions/workflows/ci.yml/badge.svg" alt="CI Status">
  </a>

  <!-- Downloads -->
  <a href="https://pypistats.org/packages/ohada-financial-extractor">
    <img src="https://img.shields.io/pypi/dm/ohada-financial-extractor?label=Downloads&color=blue" alt="Downloads">
  </a>

  <!-- License -->
  <a href="https://opensource.org/licenses/MIT">
    <img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="MIT License">
  </a>

</p>




## Overview


This library automates financial data extraction from Excel files following **OHADA** (Organization for the Harmonization of African Business Law) accounting standards, used by 18 African countries.


### What It Does



- **Extracts** Balance Sheets (Bilan Paysage), Income Statements (Compte de Résultat), and Cash Flow Statements (Tableau des Flux de Trésorerie)

- **Normalizes** data with Gross/Amortization/Net decomposition for fixed assets

- **Consolidates** multi-year financial data

- **Exports** to JSON for downstream analysis



### Why It Matters



Financial institutions across OHADA zone countries spend significant time:

- ✗ Manually retyping financial statement data

- ✗ Restructuring Excel files line-by-line

- ✗ Validating data integrity across years



This library eliminates those bottlenecks:

- ✓ Automated extraction from standard Excel formats

- ✓ Structured JSON output

- ✓ Multi-year period aggregation

- ✓ Data validation checks



## Quick Start



### Installation


You can install the OHADA Financial Extractor directly from PyPI:
```bash

pip install ohada-financial-extractor
```
Basic Usage

```python
from ohada_extractor import FinancialExtractor
from ohada_extractor.formatters import OHADAJSONFormatter
import json

# Extract from Excel
extractor = FinancialExtractor()
statement = extractor.extract_from_excel('financial_statement.xlsx')

# Convert to structured OHADA JSON (convenience method)
json_output = statement.to_ohada_json(indent=2)

# Or get the structured dictionary directly
ohada_dict = statement.to_ohada_dict()

# Use or save
data = json.loads(json_output)
print(f"Total Assets: {data['balance_sheet']['assets'][-1]}")
```
### **Supported Statements**

**Balance Sheet Asset (Bilan Paysage)**
- **29 accounts** (AD-BZ)
- Tracks: Gross, Amortization, Net values
- Assets split: Fixed assets, Current assets, Cash

**Balance Sheet Liability (Bilan Paysage)**
- **28 accounts** (CA-DZ)
- Tracks: Net values
- Liabilities split: Equity, Long-Term Debt, Current Liabilities, Short Term Debt

**Income Statement (Compte de Résultat)**
- **42 accounts** (TA-XI)
- Revenue, expenses, tax, net income
- Tracks: Operating, financial, and extraordinary results

**Cash Flow Statement (Tableau des Flux de Trésorerie)**
- **25 accounts** (ZA-ZH)
- Operating, investing, financing activities
- Beginning and ending cash positions

### **Metadata Extraction**

The extractor now automatically parses company metadata from DSF notes and headers, including:

- Legal form
- Fiscal regime
- Country (headquater)
- Year of creation
- Currency
- etc.

Metadata is available immediately after extraction:
````python
from ohada_extractor.core.extractor import FinancialExtractor
from ohada_extractor.core.metadata_extractor import CompanyMetadataExtractor

# Initialize extractor
extractor = FinancialExtractor()
    
# Extract data
statement = extractor.extract_from_excel("financial_statement.xlsx")

print("\n--- Building company metadata from statement ---")
statement.metadata = CompanyMetadataExtractor.extract_from_statement(statement)

metadata = statement.metadata

print(metadata.currency)
print(metadata.legal_form)
print(metadata.regime_fiscal)

````
Metadata is fully JSON‑serializable and can be exported:
````python
metadata_dict = metadata.to_dict()
````
This enables automated KYC, and regulatory reporting workflow.

### **Notes Extraction**

The extractor now includes an OHADA annex engine covering 35 Notes (Annexes) plus Fiches R1 and R2 — 37 sheets in total — parsing structured and unstructured notes such as:
- Fiche R2 — Company identity
- Note 31 — Repartition du résultat et autres elements sur les dernières années
- Accounting policies
- Commitments & guarantees
- Tax regime
- Share capital information
- Workforce details

Notes are extracted automatically:
````python
statement = extractor.extract_from_excel("financial_statement.xlsx")

# Retrieve by key
note = statement.get_note("note3a")

# Retrieve by human-readable name
note = statement.get_note_by_name("IMMOBILISATION BRUTE")

````
Each note includes:
- name
- raw_value
- preprocess_value

Notes can be exported to JSON for auditing or BI tools.

### **Warnings and Errors**

Extraction distinguishes fatal errors from non-fatal issues:

- **Fatal errors** raise typed exceptions: `FileNotFoundError` (missing file), `ValueError` (invalid Excel file, missing required sheets, bad arguments).
- **Non-fatal issues** (missing optional note sheets, row-count mismatches, incoherent multi-year data, failed coherence checks) are collected as strings and exposed on both the extractor and the result:

````python
statement = extractor.extract_from_excel("financial_statement.xlsx")

extractor.warnings   # all warnings emitted during extraction
statement.warnings   # warnings specific to this statement
````

Warnings are included in `to_dict()` / `to_json_string()` output, so frontends can display them alongside the data. For deeper validation, `statement.build_coherence_report().to_dict()` returns per-check pass/fail details with actual/expected/difference values.

### **DataFrame Export (NEW)**

The extractor now includes a **DataFrame export module** for OHADA financial statements.

- Purpose: 
converts the internal xarray model into pandas DataFrames for time-series / panel analysis, plugging directly into the Python data-science stack (pandas, statsmodels, scikit-learn).

- The signature and parameters:
  - statement: one of 'asset', 'liability', 'income', 'cashflow', 'other'; if None, returns a dict of DataFrames for all statements.
  - tidy: True → long format with columns [Reference, Label, annee, value]; False → wide format with account index and year columns.
  - value_type: for assets only, one of 'Gross', 'Amortissement', 'Net' (default 'Net'); ignored for other statements.
  - reset_index: True resets the MultiIndex (Label, Reference) to columns; False keeps it as the index for hierarchical operations.
  - Note that the annee column is a proper datetime and sorted monotonically increasing, so the output is directly usable as a time series.

**Static DataFrame Export**

Export the financial statement to a pandas DataFrame:

````python
from ohada_extractor import FinancialExtractor  
  
extractor = FinancialExtractor()  
statement = extractor.extract_from_excel("financial_statement.xlsx")  
  
# All statements as a dict of tidy (long) DataFrames  
dfs = statement.to_dataframe()  
  
# Single statement in tidy format: columns [Reference, Label, annee, value]  
income_df = statement.to_dataframe("income")  
  
# Wide format (accounts as rows, years as columns) for time-series ops  
income_wide = statement.to_dataframe("income", tidy=False)  
yoy_growth = income_wide.select_dtypes("number").pct_change(axis=1)  
  
# Assets with Gross values instead of Net  
assets_gross = statement.to_dataframe("asset", value_type="Gross")  
  
# Preserve the (Label, Reference) MultiIndex for hierarchical operations  
income_hier = statement.to_dataframe("income", tidy=False, reset_index=False)

````

### **Features**
- ✅ Multi-file period aggregation (2+ years)
- ✅ Automatic data validation
- ✅ JSON-serializable output
- ✅ Account code standardization (OHADA)
- ✅ Gross/Amort/Net decomposition for assets
- ✅ Support for 18 OHADA zone countries
- ✅ Pandas DataFrame export (tidy/long & wide formats) for time-series analysis


### **📊 Visualization Layer (NEW)**

The library now includes a **visualization module** for OHADA financial statements.

**Static 4×2 Overview Dashboard**

Grouped, stacked, waterfall, and cashflow charts in a single figure:

````python
from ohada_extractor.visualization import plot_overview_dashboard_clean
plot_overview_dashboard_clean(statement)
````

**Dynamic Tabbed Dashboard**

Interactive dashboard with tabs for:
- Assets
- Liabilities
- Income
- Cashflow

````python
from ohada_extractor.visualization import plot_ohada_tabs_dynamic
plot_ohada_tabs_dynamic(statement)
````

**Streamlit Integration**

A ready‑to‑use Streamlit app is included:

````bash
streamlit run examples/example_visualization_streamlit.py
````
This enables instant deployment of dashboards for analysts, auditors, and credit officers.

### **Documentation**
- OHADA Standards — Account codes and structures for 18 countries
- Output Schema — JSON output format specification
- Examples — Sample extraction workflows

### **Example Output**

```json
{
  "extraction_metadata": {
    "periods": ["2023-12-31", "2024-12-31"],
    "statement_types": ["balance_sheet_assets", "income_statement", "cashflow", "notes"]
  },
  "balance_sheet": {
    "assets": [
      {
        "reference": "AD",
        "label": "Immobilisations incorporelles",
        "gross": 100000.0,
        "amort": 50000.0,
        "net": 50000.0,
        "gross1": 110000.0,
        "amort1": 55000.0,
        "net1": 55000.0
      }
    ]
  }
}
```


### **📁 Examples (New)**
The repository now includes a full *examples/* directory:

````Code
examples/
    example_metadata_extraction.py
    example_notes_usage.py
    example_visualization_streamlit.py
````
**Metadata Example**

Shows how to extract and export company metadata.

**Notes Example**

Demonstrates how to retrieve raw and processed OHADA notes.

**Visualization Example**

Runs static dashboards, dynamic dashboards, and a Streamlit UI.

These examples make onboarding fast for banks, auditors, fintechs, and researchers.


### **TESTING**

```python
python -m pytest tests/

# Use or save
data = json.loads(json_output)
print(f"Total Assets: {data['balance_sheet']['assets'][-1]}")
```

### **Use Cases**
1. Credit Processing
Accelerate loan analysis for SMEs by automating financial statement data entry.

2. Portfolio Management
Consolidate financials from multiple companies for real-time portfolio analytics.

3. Regulatory Reporting
Standardized extraction for compliance with OHADA zone banking regulations.

4. Financial Analytics
Feed cleaned, structured data into analytics and forecasting models.

### **OHADA Zone Coverage**

Supported in: Benin, Burkina Faso, Cameroon, Central African Republic, Chad, 
Comoros, Congo (DR), Congo, Côte d'Ivoire, Equatorial Guinea, Gabon, Guinea, 
Guinea-Bissau, Mali, Niger, Senegal, Togo.

**Contribution**

Contributions welcome! Areas for expansion:

- PDF extraction support
- Additional statement types
- Data validation rules repository
- Performance optimizations

License
MIT License — see LICENSE

###  Citation

If you use this library in your research or production system, please cite:

**Kamguia Wabo, L. B.** (2026). *OHADA Financial Extractor*. B.K. Research & Analytics. 
Retrieved from [https://github.com/bomyrk/ohada-financial-extractor](https://github.com/bomyrk/ohada-financial-extractor)

```
@software{ohada_extractor_2026,
  title={OHADA Financial Extractor},
  author={Kamguia Wabo, L. Bomyr},
  year={2026},
  url={https://github.com/bomyrk/ohada-financial-extractor}
}
```

### Author

Kamguia Wabo, L. B. \
B.K. Research & Analytics\
[bomyr.kamguia@bkresearchandanalytics.com](mailto:bomyr.kamguia@bkresearchandanalytics.com)

---
*Democratizing financial data extraction for African financial institutions.*