# trackerx_live/trackerx_live/trackerx_live/api/coe_unlink.py

from __future__ import annotations

import frappe
from frappe import _
from frappe.exceptions import ValidationError
from frappe.utils import now_datetime
import json
import traceback

def log_error(method_name, error_message, tag_number=None, context=None):
    """Helper function to log errors with detailed context"""
    try:
        error_context = {
            "method": method_name,
            "error": error_message,
            "tag_number": tag_number,
            "user": frappe.session.user if hasattr(frappe, 'session') and frappe.session.user else "Unknown",
            "timestamp": now_datetime().isoformat(),
        }
        
        if context:
            error_context.update(context)
        
        # Log to Frappe error log
        frappe.log_error(
            title=f"COE Unlink Error - {method_name}",
            message=error_message,
            reference_doctype="Production Item" if tag_number else None,
            reference_name=tag_number if tag_number else None
        )
        
        # Also log to server console with context
        frappe.logger().error(f"COE Unlink [{method_name}] Error: {error_message}", exc_info=True)
        
        return error_context
        
    except Exception as e:
        # Fallback logging if error logging fails
        print(f"Error in error logging: {str(e)}")
        print(f"Original error: {error_message}")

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
        
        frappe.logger().debug(f"Loaded {len(history)} history records")
        
        return {
            "success": True,
            "history": history
        }

    except Exception as e:
        error_msg = f"Get Unlink History Error: {str(e)}"
        log_error("get_recent_unlink_history", error_msg, context={"limit": limit})
        return {"success": False, "error": error_msg, "traceback": traceback.format_exc()}

@frappe.whitelist()
def get_production_item_info(tag_number: str = None):
    """
    Get production item information for preview before unlinking
    """
    try:
        if not tag_number:
            error_msg = "tag_number is required"
            log_error("get_production_item_info", error_msg)
            return {"success": False, "error": error_msg}

        frappe.logger().info(f"Getting production item info for tag: {tag_number}")

        # Call the existing check function directly using frappe.call
        result = frappe.call('trackerx_live.trackerx_live.api.replace_rfid.check_tag_number_status', tag_number=tag_number)

        frappe.logger().debug(f"Tag check result for {tag_number}: {result.get('status')}")

        if result.get("status") != "success":
            error_msg = result.get("message", "Tag validation failed")
            log_error("get_production_item_info", error_msg, tag_number, {"status": result.get("status")})
            return {
                "success": False,
                "error": error_msg,
                "status": result.get("status")
            }

        production_item_data = result.get("production_item", {})
        production_item_id = production_item_data.get("id")
        
        if not production_item_id:
            error_msg = "No production item found"
            log_error("get_production_item_info", error_msg, tag_number)
            return {
                "success": False,
                "error": error_msg,
                "status": "no_item"
            }
        
        # Get tag type from Tracking Tag
        tag_type = frappe.db.get_value("Tracking Tag", tag_number, "tag_type")
        frappe.logger().debug(f"Tag {tag_number} type: {tag_type}")
        
        # Check if tag type is eligible for unlinking
        if tag_type and tag_type.upper() not in ["NFC", "RFID"]:
            error_msg = f"Tag type '{tag_type}' is not eligible for unlinking. Only NFC and RFID tags can be unlinked."
            log_error("get_production_item_info", error_msg, tag_number, {"tag_type": tag_type})
            return {
                "success": False,
                "error": error_msg,
                "status": "invalid_tag_type",
                "tag_type": tag_type
            }
        
        # Add tag_type to production_item_data
        production_item_data["tag_type"] = tag_type

        frappe.logger().info(f"Successfully retrieved production item {production_item_id} for tag {tag_number}")

        return {
            "success": True,
            "production_item": production_item_data,
            "tag_number": tag_number,
            "tag_type": tag_type
        }

    except Exception as e:
        error_msg = f"Get Production Item Info Error: {str(e)}"
        log_error("get_production_item_info", error_msg, tag_number)
        return {"success": False, "error": error_msg, "traceback": traceback.format_exc()}

@frappe.whitelist()
def coe_unlink_production_item(tag_number: str = None):
    """
    COE Unlink API - Unlinks production item from RFID tag (Single item)
    """
    try:
        if not tag_number:
            frappe.throw(_("tag_number is required"), ValidationError)

        frappe.logger().info(f"Starting COE unlink for tag: {tag_number}")

        # Step 1: Check tag number status using existing function
        tag_status_result = frappe.call('trackerx_live.trackerx_live.api.replace_rfid.check_tag_number_status', tag_number=tag_number)

        if tag_status_result.get("status") != "success":
            error_msg = tag_status_result.get("message", "Tag validation failed")
            log_error("coe_unlink_production_item", error_msg, tag_number, {"status": tag_status_result.get("status")})
            return {
                "success": False,
                "error": error_msg,
                "status": tag_status_result.get("status"),
                "timestamp": now_datetime()
            }

        production_item_data = tag_status_result.get("production_item", {})
        production_item_id = production_item_data.get("id")

        if not production_item_id:
            error_msg = "No production item found for this tag"
            log_error("coe_unlink_production_item", error_msg, tag_number)
            return {
                "success": False,
                "error": error_msg,
                "timestamp": now_datetime()
            }

        # Get tag type from Tracking Tag
        tag_type = frappe.db.get_value("Tracking Tag", tag_number, "tag_type")
        frappe.logger().debug(f"Tag {tag_number} type: {tag_type}")
        
        # Check if tag type is eligible for unlinking
        if tag_type and tag_type.upper() not in ["NFC", "RFID"]:
            error_msg = f"Tag type '{tag_type}' is not eligible for unlinking. Only NFC and RFID tags can be unlinked."
            log_error("coe_unlink_production_item", error_msg, tag_number, {"tag_type": tag_type})
            return {
                "success": False,
                "error": error_msg,
                "status": "invalid_tag_type",
                "timestamp": now_datetime()
            }

        frappe.logger().info(f"Updating Production Item {production_item_id} for tag {tag_number}")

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

        frappe.logger().info(f"Successfully unlinked production item {production_item_id} for tag {tag_number}")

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
        error_msg = f"COE Unlink Error: {str(e)}"
        log_error("coe_unlink_production_item", error_msg, tag_number)
        return {
            "success": False,
            "error": f"System error: {str(e)}",
            "traceback": traceback.format_exc(),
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
            error_msg = "No valid tag numbers provided"
            log_error("bulk_coe_unlink_production_items", error_msg)
            return {
                "success": False,
                "error": error_msg,
                "timestamp": now_datetime()
            }
        
        frappe.logger().info(f"Starting bulk COE unlink for {len(tag_list)} tags: {tag_list}")
        
        successful_unlinks = []
        failed_unlinks = []
        
        for tag_number in tag_list:
            try:
                frappe.logger().debug(f"Processing tag: {tag_number}")
                
                # Step 1: Check tag number status
                tag_status_result = frappe.call(
                    'trackerx_live.trackerx_live.api.replace_rfid.check_tag_number_status', 
                    tag_number=tag_number
                )
                
                if tag_status_result.get("status") != "success":
                    error_msg = tag_status_result.get("message", "Tag validation failed")
                    failed_unlinks.append({
                        "tag_number": tag_number,
                        "error": error_msg,
                        "status": tag_status_result.get("status")
                    })
                    frappe.logger().warning(f"Tag {tag_number} validation failed: {error_msg}")
                    continue
                
                production_item_data = tag_status_result.get("production_item", {})
                production_item_id = production_item_data.get("id")
                
                if not production_item_id:
                    error_msg = "No production item found for this tag"
                    failed_unlinks.append({
                        "tag_number": tag_number,
                        "error": error_msg
                    })
                    frappe.logger().warning(f"No production item found for tag {tag_number}")
                    continue
                
                # Get tag type from Tracking Tag
                tag_type = frappe.db.get_value("Tracking Tag", tag_number, "tag_type")
                frappe.logger().debug(f"Tag {tag_number} type: {tag_type}")
                
                # Check if tag type is eligible for unlinking
                if tag_type and tag_type.upper() not in ["NFC", "RFID"]:
                    error_msg = f"Tag type '{tag_type}' is not eligible for unlinking. Only NFC and RFID tags can be unlinked."
                    failed_unlinks.append({
                        "tag_number": tag_number,
                        "error": error_msg,
                        "status": "invalid_tag_type",
                        "tag_type": tag_type
                    })
                    frappe.logger().warning(f"Tag {tag_number} type {tag_type} not eligible")
                    continue
                
                frappe.logger().info(f"Updating Production Item {production_item_id} for tag {tag_number}")
                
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
                
                frappe.logger().info(f"Successfully processed tag {tag_number} - Item {production_item_id}")
                
            except Exception as e:
                error_msg = f"System error: {str(e)}"
                failed_unlinks.append({
                    "tag_number": tag_number,
                    "error": error_msg,
                    "traceback": traceback.format_exc()
                })
                log_error("bulk_coe_unlink_production_items", error_msg, tag_number)
                frappe.logger().error(f"Error processing tag {tag_number}: {error_msg}")
        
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
        frappe.logger().info(f"Bulk COE Unlink Operation Completed: {response}")
        
        if failed_unlinks:
            frappe.logger().warning(f"Bulk operation had {len(failed_unlinks)} failures: {failed_unlinks}")
        
        return response
        
    except Exception as e:
        error_msg = f"Bulk COE Unlink Error: {str(e)}"
        log_error("bulk_coe_unlink_production_items", error_msg, context={"tag_numbers": tag_numbers})
        return {
            "success": False,
            "error": f"System error: {str(e)}",
            "traceback": traceback.format_exc(),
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
        
        frappe.logger().info(f"Validating {len(tag_list)} tags: {tag_list}")
        
        # Get all tag types in a single query
        tag_types = {}
        tag_type_records = frappe.db.sql("""
            SELECT name, tag_type 
            FROM `tabTracking Tag` 
            WHERE name IN %s
        """, [tag_list], as_dict=True)
        
        for record in tag_type_records:
            tag_types[record.name] = record.tag_type
        
        frappe.logger().debug(f"Retrieved tag types: {tag_types}")
        
        validation_results = []
        
        for tag_number in tag_list:
            try:
                frappe.logger().debug(f"Validating tag: {tag_number}")
                
                # Check tag number status
                tag_status_result = frappe.call(
                    'trackerx_live.trackerx_live.api.replace_rfid.check_tag_number_status', 
                    tag_number=tag_number
                )
                
                if tag_status_result.get("status") == "success":
                    production_item_data = tag_status_result.get("production_item", {})
                    
                    # Get tag type from cached results
                    tag_type = tag_types.get(tag_number)
                    
                    # Check if tag type is eligible for unlinking
                    eligible = False
                    error_msg = None
                    
                    if tag_type and tag_type.upper() not in ["NFC", "RFID"]:
                        error_msg = f"Tag type '{tag_type}' is not eligible for unlinking. Only NFC and RFID tags can be unlinked."
                        frappe.logger().warning(f"Tag {tag_number} type {tag_type} not eligible")
                    else:
                        eligible = True
                        frappe.logger().debug(f"Tag {tag_number} is eligible")
                    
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
                    error_msg = tag_status_result.get("message", "Tag validation failed")
                    frappe.logger().warning(f"Tag {tag_number} validation failed: {error_msg}")
                    validation_results.append({
                        "tag_number": tag_number,
                        "success": False,
                        "error": error_msg,
                        "status": tag_status_result.get("status")
                    })
                    
            except Exception as e:
                error_msg = f"Validation error: {str(e)}"
                frappe.logger().error(f"Error validating tag {tag_number}: {error_msg}")
                validation_results.append({
                    "tag_number": tag_number,
                    "success": False,
                    "error": error_msg,
                    "traceback": traceback.format_exc()
                })
        
        # Count eligible tags (successful AND eligible)
        eligible_tags = len([r for r in validation_results if r.get("success") and r.get("eligible")])
        
        frappe.logger().info(f"Validation completed: {eligible_tags} eligible out of {len(tag_list)} tags")
        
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
        error_msg = f"Validate Multiple Tags Error: {str(e)}"
        log_error("validate_multiple_tags", error_msg, context={"tag_numbers": tag_numbers})
        return {"success": False, "error": error_msg, "traceback": traceback.format_exc()}