"""
Test supervisor rejection workflow from within Frappe

Run with:
1. bench --site [site-name] console
2. exec(open('apps/trackerx_live/tests/supervisor_workflow/test_supervisor_workflow.py').read())

Or using bench execute:
bench --site [site-name] execute trackerx_live.tests.supervisor_workflow.test_supervisor_workflow.test_supervisor_rejection_workflow
"""

import frappe
from frappe.utils import now_datetime

def test_supervisor_rejection_workflow():
    """Test the complete supervisor rejection workflow"""

    print("\n" + "="*60)
    print("🚀 TESTING SUPERVISOR REJECTION WORKFLOW")
    print("="*60)

    try:
        # Step 1: Create test QC rejected data if needed
        print("\n📝 Step 1: Getting/Creating QC rejected test data...")

        # Check for existing QC rejected items
        existing_items = frappe.db.sql("""
            SELECT
                pi.name as production_item,
                pi.production_item_number,
                isl.name as scan_log_id,
                isl.status,
                tt.tag_number
            FROM `tabProduction Item` pi
            INNER JOIN `tabItem Scan Log` isl ON pi.last_scan_log = isl.name
            LEFT JOIN `tabProduction Item Tag Map` ptm ON ptm.production_item = pi.name AND ptm.is_active = 1
            LEFT JOIN `tabTracking Tag` tt ON tt.name = ptm.tracking_tag
            WHERE isl.status IN ('QC Rejected', 'QC Recut')
            AND isl.log_status = 'Completed'
            AND pi.status = 'In Production'
            LIMIT 1
        """, as_dict=True)

        if not existing_items:
            print("   ❌ No QC rejected items found. Please create test data first.")
            print("   💡 Run: frappe.call('trackerx_live.trackerx_live.trackerx_live.api.create_qc_test_data.create_qc_test_data', count=1)")
            return False

        test_item = existing_items[0]
        production_item_name = test_item["production_item"]
        tag_number = test_item["tag_number"]

        print(f"   ✅ Using QC rejected item: {production_item_name}")
        print(f"   🏷️  Tag: {tag_number}")
        print(f"   📊 Current status: {test_item['status']}")

        # Step 2: Test scan_qc_rejected_item function
        print("\n🔍 Step 2: Testing scan_qc_rejected_item...")

        scan_result = frappe.call(
            'trackerx_live.trackerx_live.trackerx_live.api.defect_classification.scan_qc_rejected_item',
            tag=tag_number
        )

        if not scan_result.get("success"):
            print(f"   ❌ Scan failed: {scan_result}")
            return False

        print("   ✅ Item scanned successfully by supervisor")
        scan_data = scan_result["data"]

        # Step 3: Get current state before rejection
        print("\n📊 Step 3: Recording current state...")

        pi_before = frappe.get_doc("Production Item", production_item_name)
        old_scan_log = frappe.get_doc("Item Scan Log", pi_before.last_scan_log)

        print(f"   📋 Before - PI Status: {pi_before.status}")
        print(f"   📋 Before - Tracking Status: {getattr(pi_before, 'tracking_status', 'N/A')}")
        print(f"   📋 Before - Last Scan Status: {old_scan_log.status}")
        print(f"   📋 Before - Last Scan Log Status: {old_scan_log.log_status}")

        # Check tag mapping before
        tag_maps_before = frappe.get_all(
            "Production Item Tag Map",
            filters={"production_item": production_item_name},
            fields=["name", "is_active", "deactivated_source", "tracking_tag"]
        )
        print(f"   🏷️  Before - Active tag maps: {len([t for t in tag_maps_before if t.is_active])}")

        # Step 4: Supervisor rejects the item
        print("\n🚫 Step 4: Testing supervisor rejection (reclassify to SP Rejected)...")

        defective_units = [{
            "status": "SP Rejected",
            "remarks": f"Test supervisor rejection - {now_datetime()}",
            "defects": scan_data.get("defects", [])
        }]

        reject_result = frappe.call(
            'trackerx_live.trackerx_live.trackerx_live.api.defect_classification.reclassify',
            production_item_name=production_item_name,
            defective_units=defective_units
        )

        if not reject_result.get("success"):
            print(f"   ❌ Rejection failed: {reject_result}")
            return False

        print("   ✅ Supervisor rejection successful!")
        print(f"   📝 New scan log: {reject_result['data']['new_scan_log']}")
        print(f"   📝 Old scan log marked: {reject_result['data']['old_scan_log']}")

        # Step 5: Verify the results
        print("\n✅ Step 5: Verifying results...")

        # Check Production Item after
        pi_after = frappe.get_doc("Production Item", production_item_name)
        new_scan_log = frappe.get_doc("Item Scan Log", pi_after.last_scan_log)
        old_scan_log_after = frappe.get_doc("Item Scan Log", old_scan_log.name)

        print(f"   📋 After - PI Status: {pi_after.status}")
        print(f"   📋 After - Tracking Status: {getattr(pi_after, 'tracking_status', 'N/A')}")
        print(f"   📋 After - Unlinked Source: {getattr(pi_after, 'unlinked_source', 'N/A')}")
        print(f"   📋 After - Tracking Tag: {getattr(pi_after, 'tracking_tag', 'N/A')}")
        print(f"   📋 After - New Scan Status: {new_scan_log.status}")
        print(f"   📋 After - New Scan Log Status: {new_scan_log.log_status}")
        print(f"   📋 After - Old Scan Log Status: {old_scan_log_after.log_status}")

        # Check tag mapping after
        tag_maps_after = frappe.get_all(
            "Production Item Tag Map",
            filters={"production_item": production_item_name},
            fields=["name", "is_active", "deactivated_source", "tracking_tag"]
        )
        active_maps_after = [t for t in tag_maps_after if t.is_active]
        inactive_maps = [t for t in tag_maps_after if not t.is_active]

        print(f"   🏷️  After - Active tag maps: {len(active_maps_after)}")
        print(f"   🏷️  After - Inactive tag maps: {len(inactive_maps)}")
        if inactive_maps:
            print(f"   🏷️  After - Deactivation source: {inactive_maps[0].deactivated_source}")

        # Step 6: Validate expectations
        print("\n🧪 Step 6: Validating expectations...")

        success = True

        # Check PI status
        if pi_after.status != "Completed":
            print(f"   ❌ Expected PI status 'Completed', got '{pi_after.status}'")
            success = False
        else:
            print("   ✅ PI status correctly set to 'Completed'")

        # Check tracking status
        if getattr(pi_after, 'tracking_status', None) != "Unlinked":
            print(f"   ❌ Expected tracking_status 'Unlinked', got '{getattr(pi_after, 'tracking_status', 'N/A')}'")
            success = False
        else:
            print("   ✅ Tracking status correctly set to 'Unlinked'")

        # Check unlinked source
        if getattr(pi_after, 'unlinked_source', None) != "SP Rejected":
            print(f"   ❌ Expected unlinked_source 'SP Rejected', got '{getattr(pi_after, 'unlinked_source', 'N/A')}'")
            success = False
        else:
            print("   ✅ Unlinked source correctly set to 'SP Rejected'")

        # Check new scan log
        if new_scan_log.status != "SP Rejected":
            print(f"   ❌ Expected new scan status 'SP Rejected', got '{new_scan_log.status}'")
            success = False
        else:
            print("   ✅ New scan log status correctly set to 'SP Rejected'")

        if new_scan_log.log_status != "Completed":
            print(f"   ❌ Expected new scan log_status 'Completed', got '{new_scan_log.log_status}'")
            success = False
        else:
            print("   ✅ New scan log_status correctly set to 'Completed'")

        # Check old scan log
        if old_scan_log_after.log_status != "SP Override":
            print(f"   ❌ Expected old scan log_status 'SP Override', got '{old_scan_log_after.log_status}'")
            success = False
        else:
            print("   ✅ Old scan log_status correctly set to 'SP Override'")

        # Check tag unlinking
        if len(active_maps_after) > 0:
            print(f"   ❌ Expected no active tag maps, got {len(active_maps_after)}")
            success = False
        else:
            print("   ✅ All tag maps correctly deactivated")

        if inactive_maps and inactive_maps[0].deactivated_source != "SP Rejected":
            print(f"   ❌ Expected deactivation source 'SP Rejected', got '{inactive_maps[0].deactivated_source}'")
            success = False
        else:
            print("   ✅ Tag map deactivation source correctly set")

        # Step 7: Final result
        print("\n" + "="*60)
        if success:
            print("🎉 ALL TESTS PASSED! SUPERVISOR REJECTION WORKFLOW IS WORKING CORRECTLY!")
            print("\n📋 Summary of Fixed Issues:")
            print("   ✅ Fixed field reference error (current_operation → operation)")
            print("   ✅ Added tag unlinking logic for SP Rejected items")
            print("   ✅ Network failure error resolved")
            print("   ✅ Production Item properly marked as Completed/Unlinked")
            print("   ✅ Tag mappings properly deactivated")
            print("   ✅ Proper scan log creation and status tracking")
        else:
            print("❌ SOME TESTS FAILED! Please check the issues above.")

        print("="*60)
        return success

    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "Supervisor Workflow Test Error")
        print(f"\n❌ Test failed with exception: {e}")
        print(f"Full traceback logged to Error Log")
        return False

# Auto-run the test
if __name__ == "__main__":
    test_supervisor_rejection_workflow()