# trackerx_live/trackerx_live/trackerx_live/api/coe_unlink.py

from __future__ import annotations

import frappe
from frappe import _
from frappe.exceptions import ValidationError
from frappe.utils import now_datetime
import json

@frappe.whitelist()
def get_recent_unlink_history(limit: int = 10):
    """
    Get recent COE unlink operations for history display
    """
    try:
        # Simple query without batch_unlink_id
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

        production_item_data = result.get("production_item", {})
        production_item_id = production_item_data.get("id")
        
        if not production_item_id:
            return {
                "success": False,
                "error": "No production item found",
                "status": "no_item"
            }
        
        # Get tag type from Tracking Tag
        tag_type = frappe.db.get_value("Tracking Tag", {"name": tag_number}, "tag_type")
        
        # Check if tag type is eligible for unlinking
        if tag_type and tag_type.upper() not in ["NFC", "RFID"]:
            return {
                "success": False,
                "error": f"Tag type '{tag_type}' is not eligible for unlinking. Only NFC and RFID tags can be unlinked.",
                "status": "invalid_tag_type",
                "tag_type": tag_type
            }
        
        # Add tag_type to production_item_data
        production_item_data["tag_type"] = tag_type

        return {
            "success": True,
            "production_item": production_item_data,
            "tag_number": tag_number,
            "tag_type": tag_type
        }

    except Exception as e:
        frappe.log_error(f"Get Production Item Info Error: {str(e)}")
        return {"success": False, "error": str(e)}

@frappe.whitelist()
def coe_unlink_production_item(tag_number: str = None):
    """
    COE Unlink API - Unlinks production item from RFID tag (Single item)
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

        # Get tag type from Tracking Tag
        tag_type = frappe.db.get_value("Tracking Tag", {"name": tag_number}, "tag_type")
        
        # Check if tag type is eligible for unlinking
        if tag_type and tag_type.upper() not in ["NFC", "RFID"]:
            return {
                "success": False,
                "error": f"Tag type '{tag_type}' is not eligible for unlinking. Only NFC and RFID tags can be unlinked.",
                "status": "invalid_tag_type",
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
                "tracking_order": production_item_data.get("tracking_order"),
                "tag_type": tag_type
            },
            "tag_number": tag_number,
            "tag_type": tag_type,
            "timestamp": now_datetime()
        }

    except Exception as e:
        frappe.log_error(f"COE Unlink Error for tag {tag_number}: {str(e)}")
        return {
            "success": False,
            "error": f"System error: {str(e)}",
            "timestamp": now_datetime()
        }

@frappe.whitelist()
def bulk_coe_unlink_production_items(tag_numbers: str = None):
    """
    Bulk COE Unlink API - Unlinks multiple production items from RFID tags at once
    Supports comma-separated tag numbers
    """
    try:
        if not tag_numbers:
            frappe.throw(_("tag_numbers is required (comma-separated)"), ValidationError)
        
        # Parse comma-separated tag numbers
        if isinstance(tag_numbers, str):
            tag_list = [tag.strip() for tag in tag_numbers.split(',') if tag.strip()]
        else:
            tag_list = tag_numbers
        
        if not tag_list:
            return {
                "success": False,
                "error": "No valid tag numbers provided",
                "timestamp": now_datetime()
            }
        
        successful_unlinks = []
        failed_unlinks = []
        
        for tag_number in tag_list:
            try:
                # Step 1: Check tag number status
                tag_status_result = frappe.call(
                    'trackerx_live.trackerx_live.api.replace_rfid.check_tag_number_status', 
                    tag_number=tag_number
                )
                
                if tag_status_result.get("status") != "success":
                    failed_unlinks.append({
                        "tag_number": tag_number,
                        "error": tag_status_result.get("message", "Tag validation failed"),
                        "status": tag_status_result.get("status")
                    })
                    continue
                
                production_item_data = tag_status_result.get("production_item", {})
                production_item_id = production_item_data.get("id")
                
                if not production_item_id:
                    failed_unlinks.append({
                        "tag_number": tag_number,
                        "error": "No production item found for this tag"
                    })
                    continue
                
                # Get tag type from Tracking Tag
                tag_type = frappe.db.get_value("Tracking Tag", {"name": tag_number}, "tag_type")
                
                # Check if tag type is eligible for unlinking
                if tag_type and tag_type.upper() not in ["NFC", "RFID"]:
                    failed_unlinks.append({
                        "tag_number": tag_number,
                        "error": f"Tag type '{tag_type}' is not eligible for unlinking. Only NFC and RFID tags can be unlinked.",
                        "status": "invalid_tag_type",
                        "tag_type": tag_type
                    })
                    continue
                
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
                
                successful_unlinks.append({
                    "tag_number": tag_number,
                    "production_item_id": production_item_id,
                    "production_item_number": production_item_data.get("production_item_number"),
                    "component": production_item_data.get("component"),
                    "size": production_item_data.get("size"),
                    "tracking_order": production_item_data.get("tracking_order"),
                    "tag_type": tag_type
                })
                
            except Exception as e:
                frappe.log_error(f"Bulk COE Unlink Error for tag {tag_number}: {str(e)}")
                failed_unlinks.append({
                    "tag_number": tag_number,
                    "error": f"System error: {str(e)}"
                })
        
        # Commit all changes
        frappe.db.commit()
        
        # Prepare response
        response = {
            "success": True if successful_unlinks else False,
            "total_tags": len(tag_list),
            "successful_count": len(successful_unlinks),
            "failed_count": len(failed_unlinks),
            "unlinked_items": successful_unlinks,
            "failed_items": failed_unlinks,
            "timestamp": now_datetime()
        }
        
        # Log the bulk operation
        frappe.logger().info(f"Bulk COE Unlink Operation: {response}")
        
        return response
        
    except Exception as e:
        frappe.log_error(f"Bulk COE Unlink Error: {str(e)}")
        return {
            "success": False,
            "error": f"System error: {str(e)}",
            "timestamp": now_datetime()
        }

@frappe.whitelist()
def validate_multiple_tags(tag_numbers: str = None):
    """
    Validate multiple tags at once for preview
    Returns validation results for each tag
    """
    try:
        if not tag_numbers:
            return {"success": False, "error": "tag_numbers is required"}
        
        # Parse comma-separated tag numbers
        if isinstance(tag_numbers, str):
            tag_list = [tag.strip() for tag in tag_numbers.split(',') if tag.strip()]
        else:
            tag_list = tag_numbers
        
        if not tag_list:
            return {"success": False, "error": "No valid tag numbers provided"}
        
        validation_results = []
        
        for tag_number in tag_list:
            try:
                # Check tag number status
                tag_status_result = frappe.call(
                    'trackerx_live.trackerx_live.api.replace_rfid.check_tag_number_status', 
                    tag_number=tag_number
                )
                
                if tag_status_result.get("status") == "success":
                    production_item_data = tag_status_result.get("production_item", {})
                    production_item_id = production_item_data.get("id")
                    
                    # Get tag type from Tracking Tag
                    tag_type = frappe.db.get_value("Tracking Tag", {"name": tag_number}, "tag_type")
                    
                    # Check if tag type is eligible for unlinking
                    eligible = False
                    error_msg = None
                    
                    if tag_type and tag_type.upper() not in ["NFC", "RFID"]:
                        error_msg = f"Tag type '{tag_type}' is not eligible for unlinking. Only NFC and RFID tags can be unlinked."
                    else:
                        eligible = True
                    
                    # Add tag_type to production_item_data
                    production_item_data["tag_type"] = tag_type
                    
                    validation_results.append({
                        "tag_number": tag_number,
                        "success": True,
                        "production_item": production_item_data,
                        "message": tag_status_result.get("message", "Tag is valid"),
                        "eligible": eligible,
                        "error": error_msg if not eligible else None
                    })
                else:
                    validation_results.append({
                        "tag_number": tag_number,
                        "success": False,
                        "error": tag_status_result.get("message", "Tag validation failed"),
                        "status": tag_status_result.get("status")
                    })
                    
            except Exception as e:
                validation_results.append({
                    "tag_number": tag_number,
                    "success": False,
                    "error": f"Validation error: {str(e)}"
                })
        
        # Count eligible tags (successful AND eligible)
        eligible_tags = len([r for r in validation_results if r.get("success") and r.get("eligible")])
        
        return {
            "success": True,
            "total_tags": len(tag_list),
            "valid_tags": len([r for r in validation_results if r.get("success")]),
            "eligible_tags": eligible_tags,
            "invalid_tags": len([r for r in validation_results if not r.get("success")]),
            "results": validation_results,
            "timestamp": now_datetime()
        }
        
    except Exception as e:
        frappe.log_error(f"Validate Multiple Tags Error: {str(e)}")
        return {"success": False, "error": str(e)}