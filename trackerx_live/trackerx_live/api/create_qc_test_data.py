"""
Create Test Data for QC Rejected Units API
"""

import frappe
from frappe.utils import now_datetime, today, add_days
import random

@frappe.whitelist()
def create_qc_test_data_simple():
    """
    Create minimal test data for QC Rejected Units API
    Uses existing data where possible and creates minimal new records
    """
    try:
        print("=== CREATING QC REJECTED UNITS TEST DATA ===")

        # First, check what existing data we have
        existing_production_items = frappe.get_all("Production Item",
            filters={"status": "In Production"},
            fields=["name", "last_scan_log"],
            limit=3)

        if not existing_production_items:
            print("❌ No existing production items found. Need to create from scratch.")
            return create_full_test_data()

        print(f"Found {len(existing_production_items)} existing production items")

        # Create QC rejected scan logs for existing items
        scan_logs = []
        updated_items = []

        for item in existing_production_items:
            scan_log = create_qc_rejected_scan_log(item["name"])
            if scan_log:
                scan_logs.append(scan_log)

                # Update production item's last_scan_log
                prod_item = frappe.get_doc("Production Item", item["name"])
                prod_item.last_scan_log = scan_log.name
                prod_item.save(ignore_permissions=True)
                updated_items.append(prod_item)

        frappe.db.commit()

        print(f"\n✅ Successfully created test data:")
        print(f"  - Updated {len(updated_items)} Production Items")
        print(f"  - Created {len(scan_logs)} QC Rejected Scan Logs")
        print(f"\nTest the API now:")
        print(f"GET /api/method/trackerx_live.trackerx_live.api.defect_classification.get_qc_rejected_units?view=list")

        return {
            "success": True,
            "message": f"Created {len(scan_logs)} QC rejected items for testing",
            "production_items": [item.name for item in updated_items],
            "scan_logs": [sl.name for sl in scan_logs]
        }

    except Exception as e:
        frappe.db.rollback()
        print(f"❌ Error creating test data: {str(e)}")
        import traceback
        traceback.print_exc()
        return {"error": str(e)}

def create_qc_rejected_scan_log(production_item_name):
    """Create a QC rejected scan log for a production item"""

    try:
        # Get the production item
        prod_item = frappe.get_doc("Production Item", production_item_name)

        # Sample defects with correct severity values
        defects_data = [
            {
                "defect": "Stitching Defect",
                "defect_type": "Construction",
                "defect_code": "STI-001",
                "defect_description": "Uneven stitching on seam",
                "severity": "High",
                "defect_category": "Quality"
            },
            {
                "defect": "Color Variation",
                "defect_type": "Appearance",
                "defect_code": "COL-002",
                "defect_description": "Color shade variation",
                "severity": "Low",
                "defect_category": "Appearance"
            },
            {
                "defect": "Fabric Hole",
                "defect_type": "Material",
                "defect_code": "FAB-003",
                "defect_description": "Small hole in fabric",
                "severity": "High",
                "defect_category": "Material"
            }
        ]

        # Use real data from database
        physical_cells = ["01", "Sewing Celling 1", "SEWCELL01", "Line 03"]
        qc_users = ["hari.qc@brighttex.com", "kavitha.qc@brighttex.com", "priya.qc@brighttex.com"]

        # Create Item Scan Log with QC Rejected status
        scan_log = frappe.get_doc({
            "doctype": "Item Scan Log",
            "production_item": production_item_name,
            "physical_cell": prod_item.physical_cell or random.choice(physical_cells),
            "operation": prod_item.current_operation or "Quality Check",
            "workstation": prod_item.current_workstation or f"QC-WS-{random.randint(1,3)}",
            "status": random.choice(["QC Rejected", "QC Recut"]),
            "scan_time": now_datetime(),
            "logged_time": now_datetime(),
            "scanned_by": random.choice(qc_users),
            "remarks": f"QC inspection failed - defects found in {production_item_name}",
            "log_status": "Completed",
            "log_type": "User Scanned",
            "production_item_type": "Unit",
            "dut": "ON",
            "device_id": prod_item.device_id or f"QC-DEVICE-{random.randint(1,5)}"
        })

        # Add 1-2 random defects
        num_defects = random.randint(1, 2)
        selected_defects = random.sample(defects_data, num_defects)

        for defect in selected_defects:
            scan_log.append("defect_list", defect)

        scan_log.insert(ignore_permissions=True)
        print(f"   ✅ Created QC rejected scan log: {scan_log.name} for {production_item_name}")
        return scan_log

    except Exception as e:
        print(f"   ❌ Failed to create scan log for {production_item_name}: {str(e)}")
        return None

def create_full_test_data():
    """Create complete test data from scratch (if no existing data)"""
    print("Creating full test data from scratch...")

    # This would be a more complex implementation
    # For now, return an error asking user to create basic production data first
    return {
        "error": "No existing Production Items found. Please create some Production Items first through the UI, then run this script."
    }