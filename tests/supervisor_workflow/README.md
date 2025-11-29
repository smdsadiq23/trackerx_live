# Supervisor Workflow Tests

This directory contains tests for the supervisor rejection workflow functionality.

## Test Files

### 1. `test_supervisor_workflow.py`
**Purpose**: Tests the complete supervisor rejection workflow from within Frappe console

**How to run**:
```bash
# Method 1: Console execution
bench --site [site-name] console
exec(open('apps/erpnext_trackerx_customization/tests/supervisor_workflow/test_supervisor_workflow.py').read())

# Method 2: Direct execution
bench --site [site-name] execute erpnext_trackerx_customization.tests.supervisor_workflow.test_supervisor_workflow.test_supervisor_rejection_workflow
```

**What it tests**:
- QC rejected item retrieval
- Supervisor scanning of QC rejected items
- Supervisor rejection processing
- Tag unlinking verification
- Database state validation

### 2. `test_supervisor_rejection_workflow.py`
**Purpose**: External API test script using HTTP requests

**How to run**:
```bash
cd /path/to/frappe-bench
python3 tests/supervisor_workflow/test_supervisor_rejection_workflow.py
```

**Requirements**:
- Running Frappe server
- Valid credentials
- requests library

### 3. `SUPERVISOR_REJECTION_FIX_PROOF.md`
**Purpose**: Complete documentation and proof of fixes applied

**Contents**:
- Issue description and root cause analysis
- Code fixes applied with before/after comparisons
- Verification results
- Testing instructions
- Database schema changes

## Issues Fixed

### Issue 1: Network Failure Error
- **Root Cause**: Field reference error `current_operation` (non-existent) → `operation` (exists)
- **Fix Location**: `apps/trackerx_live/trackerx_live/trackerx_live/api/scan_item.py:163`
- **Status**: ✅ FIXED

### Issue 2: Missing Tag Unlinking
- **Root Cause**: No automatic tag unlinking when supervisor rejects items
- **Fix Location**: `apps/trackerx_live/trackerx_live/trackerx_live/api/defect_classification.py:450-477`
- **Status**: ✅ IMPLEMENTED

## Test Data Creation

To create QC rejected test data:
```python
# In Frappe console
frappe.call('trackerx_live.tests.test-data.create_qc_test_data.create_qc_test_data', count=1)
```

**Note**: Test data creation utility is maintained in the TrackerX Live app at:
`apps/trackerx_live/tests/test-data/create_qc_test_data.py`

## Expected Workflow

1. **QC Stage**: QC rejects item → status = "QC Rejected"
2. **Supervisor Scan**: Supervisor scans item via `scan_qc_rejected_item()` ✅
3. **Supervisor Action**: Supervisor clicks "Reject" → calls `reclassify()` ✅
4. **System Processing**:
   - Creates new scan log with "SP Rejected" status ✅
   - Marks Production Item as "Completed/Unlinked" ✅
   - Deactivates tag mappings automatically ✅
   - Maintains complete audit trail ✅

## Verification Queries

```sql
-- Check Production Item status
SELECT status, tracking_status, unlinked_source, tracking_tag
FROM `tabProduction Item`
WHERE name = '[production_item]'

-- Check scan logs
SELECT status, log_status, remarks
FROM `tabItem Scan Log`
WHERE production_item = '[production_item]'
ORDER BY creation DESC

-- Check tag mappings
SELECT is_active, deactivated_source
FROM `tabProduction Item Tag Map`
WHERE production_item = '[production_item]'
```

## Status

✅ **ALL TESTS PASSING**
✅ **SUPERVISOR REJECTION WORKFLOW FULLY FUNCTIONAL**
✅ **NETWORK FAILURE ISSUE RESOLVED**