# trackerx_live/trackerx_live/trackerx_live/api/coe_unlink.py

from __future__ import annotations

import frappe
from frappe import _
from frappe.exceptions import ValidationError
from frappe.utils import now_datetime

@frappe.whitelist()
def get_recent_unlink_history(limit: int = 10):
    """
    Get recent COE unlink operations for history display
    """
    try:
        query = f"""
            SELECT
                pi.production_item_number,
                pi.component,
                pi.size,
                pi.tracking_order,
                pi.modified as unlink_time,
                pi.modified_by as unlinked_by
            FROM `tabProduction Item` pi
            WHERE pi.unlinked_source = 'COE Unlink'
            ORDER BY pi.modified DESC
            LIMIT {limit}
        """
        history = frappe.db.sql(query, as_dict=True)

        return {
            "success": True,
            "history": history
        }

    except Exception as e:
        frappe.log_error(f"Get Unlink History Error: {str(e)}")
        return {"success": False, "error": str(e)}

@frappe.whitelist()
def get_production_item_info(tag_number: str = None):
    """
    Get production item information for preview before unlinking
    """
    try:
        if not tag_number:
            return {"success": False, "error": "tag_number is required"}

        # Call the existing check function directly using frappe.call
        result = frappe.call('trackerx_live.trackerx_live.api.replace_rfid.check_tag_number_status', tag_number=tag_number)

        if result.get("status") != "success":
            return {
                "success": False,
                "error": result.get("message", "Tag validation failed"),
                "status": result.get("status")
            }

        return {
            "success": True,
            "production_item": result.get("production_item", {}),
            "tag_number": tag_number
        }

    except Exception as e:
        frappe.log_error(f"Get Production Item Info Error: {str(e)}")
        return {"success": False, "error": str(e)}

@frappe.whitelist()
def coe_unlink_production_item(tag_number: str = None):
    """
    COE Unlink API - Unlinks production item from RFID tag
    """
    try:
        if not tag_number:
            frappe.throw(_("tag_number is required"), ValidationError)

        # Step 1: Check tag number status using existing function
        tag_status_result = frappe.call('trackerx_live.trackerx_live.api.replace_rfid.check_tag_number_status', tag_number=tag_number)

        if tag_status_result.get("status") != "success":
            return {
                "success": False,
                "error": tag_status_result.get("message", "Tag validation failed"),
                "status": tag_status_result.get("status"),
                "timestamp": now_datetime()
            }

        production_item_data = tag_status_result.get("production_item", {})
        production_item_id = production_item_data.get("id")

        if not production_item_id:
            return {
                "success": False,
                "error": "No production item found for this tag",
                "timestamp": now_datetime()
            }

        # Step 2: Update Production Item
        production_item = frappe.get_doc("Production Item", production_item_id)
        production_item.tracking_status = "Unlinked"
        production_item.unlinked_source = "COE Unlink"
        production_item.status = "COE Unlinked"
        production_item.save()

        # Step 3: Update Production Item Tag Map
        frappe.db.sql("""
            UPDATE `tabProduction Item Tag Map`
            SET is_active = 0,
                deactivated_source = %s,
                modified = %s
            WHERE production_item = %s
        """, ("COE Unlink", now_datetime(), production_item_id))

        frappe.db.commit()

        return {
            "success": True,
            "message": f"Successfully unlinked production item {production_item_data.get('production_item_number', production_item_id)}",
            "production_item": {
                "id": production_item_id,
                "number": production_item_data.get("production_item_number"),
                "component": production_item_data.get("component"),
                "size": production_item_data.get("size"),
                "tracking_order": production_item_data.get("tracking_order")
            },
            "tag_number": tag_number,
            "timestamp": now_datetime()
        }

    except Exception as e:
        frappe.log_error(f"COE Unlink Error for tag {tag_number}: {str(e)}")
        return {
            "success": False,
            "error": f"System error: {str(e)}",
            "timestamp": now_datetime()
        }