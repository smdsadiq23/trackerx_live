# trackerx_live/trackerx_live/api/switch_tag.py

from __future__ import annotations

import frappe
from frappe import _
from frappe.exceptions import ValidationError
from frappe.utils import now_datetime

from trackerx_live.trackerx_live.utils.cell_operator_ws_util import (
    get_cell_operator_by_ws,
    validate_workstation_for_supported_operation,
)


@frappe.whitelist()
def switch_tag(
    current_tag_number: str,
    new_tag_number: str,
    new_tag_type: str,
    workstation: str,
    device_id: str = None,
):
    """
    Switch (reassign) an actively linked tag from its current Production Item to the same PI with a different tag.
    Admin-style action:
      - No SOP checks.
      - Creates an Item Scan Log with status 'Tag Switched' (kept for traceability).
    """
    try:
        # Validate mandatory fields
        if not current_tag_number or not new_tag_number or not new_tag_type:
            frappe.throw(_("Fields required: current_tag_number, new_tag_number, new_tag_type"), ValidationError)

        # Resolve current tag
        current_tag = frappe.db.get_value(
            "Tracking Tag",
            {"tag_number": current_tag_number},
            ["name"],
            as_dict=True,
        )
        if not current_tag:
            frappe.throw(_("No Tracking Tag found for number {0}").format(current_tag_number), ValidationError)
        current_tag_id = current_tag.name

        # Find active mapping for current tag
        current_mapping = frappe.db.get_value(
            "Production Item Tag Map",
            {"tracking_tag": current_tag_id, "is_active": 1},
            ["name", "production_item"],
            as_dict=True,
        )
        if not current_mapping:
            frappe.throw(_("No active mapping found for tag {0}").format(current_tag_number), ValidationError)

        production_item = current_mapping.production_item
        current_mapping_name = current_mapping.name

        # Fetch PI (for fields used below)
        production_item_doc = frappe.get_doc("Production Item", production_item)
        current_operation = production_item_doc.current_operation

        # If PI current_operation is not set, fall back to workstation map
        if not current_operation and workstation:
            ws_info = get_cell_operator_by_ws(workstation) or []
            if ws_info:
                current_operation = ws_info[0].get("operation_name")

        # Validate workstation supports operation (if we have an operation resolved)
        if current_operation:
            validate_workstation_for_supported_operation(
                workstation=workstation, operation=current_operation, api_source="Switch"
            )

        # Get or create new tag (search by tag_number; enforce tag_type if provided)
        new_tag_row = frappe.db.get_value(
            "Tracking Tag",
            {"tag_number": new_tag_number},
            ["name", "tag_type", "status"],
            as_dict=True,
        )
        if new_tag_row:
            new_tag_id = new_tag_row.name
            # If existing tag_type differs, update to requested type (optional; keep data consistent)
            if new_tag_type and new_tag_row.tag_type != new_tag_type:
                frappe.db.set_value("Tracking Tag", new_tag_id, "tag_type", new_tag_type)
            # Ensure it's active
            if (new_tag_row.status or "").lower() == "inactive":
                frappe.db.set_value(
                    "Tracking Tag",
                    new_tag_id,
                    {"status": "Active", "activation_time": now_datetime(), "activation_source": "Tag Switch"},
                )
        else:
            new_tag_doc = frappe.get_doc({
                "doctype": "Tracking Tag",
                "tag_number": new_tag_number,
                "tag_type": new_tag_type,
                "status": "Active",
                "activation_time": now_datetime(),
                "activation_source": "Tag Switch",
            })
            new_tag_doc.insert(ignore_permissions=True)
            new_tag_id = new_tag_doc.name

        # Prevent switching to a tag that is already actively mapped elsewhere
        exists_active_new = frappe.db.exists(
            "Production Item Tag Map", {"tracking_tag": new_tag_id, "is_active": 1}
        )
        if exists_active_new:
            frappe.throw(_("New tag is already actively linked to a Production Item."), ValidationError)

        # Deactivate current mapping
        frappe.db.set_value(
            "Production Item Tag Map",
            current_mapping_name,
            {"is_active": 0, "deactivated_source": "Tag Switch", "linked_on": now_datetime()},
        )

        # Create new mapping to the same PI
        new_mapping = frappe.get_doc({
            "doctype": "Production Item Tag Map",
            "production_item": production_item,
            "tracking_tag": new_tag_id,
            "linked_on": now_datetime(),
            "activated_source": "Tag Switch",
            "is_active": 1,
        })
        new_mapping.insert(ignore_permissions=True)

        # Update PI current tracking_tag pointer
        frappe.db.set_value("Production Item", production_item, "tracking_tag", new_tag_id)

        # Log in Item Scan Log (traceability)
        item_scan_log = frappe.get_doc({
            "doctype": "Item Scan Log",
            "production_item": production_item,
            "workstation": workstation,
            "operation": current_operation,
            "physical_cell": production_item_doc.physical_cell,
            "scanned_by": frappe.session.user,
            "scan_time": now_datetime(),
            "logged_time": now_datetime(),
            "status": "Tag Switched",
            "log_status": "Completed",
            "log_type": "User Scanned",
            "remarks": f"Tag switched from {current_tag_number} to {new_tag_number}",
        })
        item_scan_log.insert(ignore_permissions=True)

        # Switch Log (auditing)
        switch_log = frappe.get_doc({
            "doctype": "Switch Log",
            "switch_type": "Tag to Tag",
            "from_production_items": production_item,
            "to_production_items": production_item,
            "switched_on": now_datetime(),
            "switched_by": frappe.session.user,
            "remarks": f"Tag switched from {current_tag_number} to {new_tag_number}",
        })
        switch_log.insert(ignore_permissions=True)

        frappe.db.commit()
        return {
            "status": "success",
            "message": _("Tag switched from {0} to {1}").format(current_tag_number, new_tag_number),
            "production_item": production_item,
            "old_mapping": current_mapping_name,
            "new_mapping": new_mapping.name,
            "item_scan_log": item_scan_log.name,
            "switch_log": switch_log.name,
        }

    except frappe.ValidationError as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "switch_tag() error")
        frappe.local.response.http_status_code = 400
        return {"status": "error", "message": str(e)}
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "switch_tag() error")
        frappe.local.response.http_status_code = 500
        return {"status": "error", "message": str(e)}
