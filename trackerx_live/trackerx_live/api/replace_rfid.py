# trackerx_live/trackerx_live/api/replace_rfid.py

from __future__ import annotations

import frappe
from frappe import _
from frappe.exceptions import ValidationError
from frappe.utils import now_datetime


@frappe.whitelist()
def check_tag_number_status(tag_number: str = None):
    try:
        if not tag_number:
            frappe.throw(_("tag_number is required"), ValidationError)

        # STEP 1: Fetch Tracking Tag record
        tracking_tag = frappe.db.get_value(
            "Tracking Tag",
            {"tag_number": tag_number},
            ["name", "status"],
            as_dict=True,
        )

        if not tracking_tag:
            return {"status": "not_found", "message": _("Tag number not found in system")}

        tag_status = (tracking_tag.status or "").lower()
        if tag_status == "inactive":
            return {"status": "inactive", "message": _("This tag is inactive")}

        # STEP 2: Check if active Production Item Tag Map exists for this tag
        tag_map = frappe.db.get_value(
            "Production Item Tag Map",
            {"tracking_tag": tracking_tag.name},
            ["name", "is_active", "production_item"],
            as_dict=True,
        )

        if not tag_map:
            return {
                "status": "not_found",
                "message": _("No Production Item Tag Map found for this tag"),
                "tracking_tag": tracking_tag.name,
            }

        if not int(tag_map.is_active or 0):
            return {
                "status": "inactive",
                "message": _("Production Item Tag Map is inactive"),
                "tracking_tag": tracking_tag.name,
            }

        # STEP 3: Get Production Item linked in the Tag Map
        production_item = frappe.db.get_value(
            "Production Item",
            {"name": tag_map.production_item},
            [
                "name",
                "production_item_number",
                "tracking_order",
                "bundle_configuration",
                "component",
                "device_id",
                "tracking_tag",
                "size",
                "quantity",
                "status",
                "current_operation",
                "next_operation",
                "current_workstation",
            ],
            as_dict=True,
        )

        if not production_item:
            return {
                "status": "no_production_item",
                "message": _("No Production Item found for this tag"),
                "tracking_tag": tracking_tag.name,
            }

        # STEP 4: Return full JSON
        return {
            "status": "success",
            "tracking_tag": tracking_tag.name,
            "production_item": {
                "id": production_item.name,
                "production_item_number": production_item.production_item_number,
                "tracking_order": production_item.tracking_order,
                "bundle_configuration": production_item.bundle_configuration,
                "tracking_tag": production_item.tracking_tag,
                "component": production_item.component,
                "device_id": production_item.device_id,
                "quantity": production_item.quantity,
                "status": production_item.status,
                "current_operation": production_item.current_operation,
                "next_operation": production_item.next_operation,
                "current_workstation": production_item.current_workstation,
            },
        }

    except frappe.ValidationError as e:
        frappe.local.response.http_status_code = 400
        return {"status": "error", "message": str(e)}
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "check_tag_number_status() error")
        frappe.local.response.http_status_code = 500
        return {"status": "error", "message": str(e)}


@frappe.whitelist()
def replace_rfid_tag(old_tag_number: str = None, new_tag_number: str = None):
    """
    Replace an active tag mapped to a Production Item with a new tag.
    Admin/maintenance action:
      - No SOP/sequence checks.
      - No Item Scan Log creation.
    """
    try:
        if not old_tag_number or not new_tag_number:
            frappe.throw(_("old_tag_number and new_tag_number both are required"), ValidationError)

        if old_tag_number == new_tag_number:
            frappe.throw(_("Old and new tag numbers must be different"), ValidationError)

        # ------------------ STEP 1: Validate OLD Tag ------------------
        old_tag = frappe.db.get_value(
            "Tracking Tag",
            {"tag_number": old_tag_number},
            ["name", "status"],
            as_dict=True,
        )
        if not old_tag:
            frappe.throw(_("Old Tag not found in system"), ValidationError)

        # ------------------ STEP 2: Validate OLD Tag Map ------------------
        old_tag_map = frappe.db.get_value(
            "Production Item Tag Map",
            {"tracking_tag": old_tag.name, "is_active": 1},
            ["name", "production_item"],
            as_dict=True,
        )
        if not old_tag_map:
            frappe.throw(_("Old Tag has no active mapping in Production Item Tag Map"), ValidationError)

        # ------------------ STEP 3: Fetch Production Item ------------------
        production_item = frappe.db.get_value(
            "Production Item",
            {"name": old_tag_map.production_item},
            [
                "name",
                "production_item_number",
                "tracking_order",
                "bundle_configuration",
                "component",
                "device_id",
                "tracking_tag",
                "size",
                "quantity",
                "status",
                "current_operation",
                "next_operation",
                "current_workstation",
            ],
            as_dict=True,
        )
        if not production_item:
            frappe.throw(_("No Production Item found for this Tag"), ValidationError)

        # ------------------ STEP 4: Validate/Create NEW Tag ------------------
        # Look up by tag_number only (type-independent; tag_number should be unique)
        new_tag = frappe.db.get_value(
            "Tracking Tag",
            {"tag_number": new_tag_number},
            ["name", "status"],
            as_dict=True,
        )

        if new_tag:
            # Ensure the new tag is NOT actively mapped to any PI
            production_item_map = frappe.db.get_value(
                "Production Item Tag Map",
                {"tracking_tag": new_tag["name"], "is_active": 1},
                ["name", "is_active", "production_item"],
                as_dict=True,
            )
            if production_item_map:
                return {
                    "status": "active",
                    "prodution_item_tag_map": production_item_map.name,
                    "message": _("We cannot replace this tag; it is already linked."),
                }

            # If tag exists but is inactive, we can activate it automatically
            if (new_tag.get("status") or "").lower() == "inactive":
                frappe.db.set_value(
                    "Tracking Tag",
                    new_tag["name"],
                    {
                        "status": "Active",
                        "activation_source": "Faulty Tag Replacement",
                        "activation_time": now_datetime(),
                    },
                )
        else:
            # Create New Tag (default as Active)
            new_tag_doc = frappe.get_doc({
                "doctype": "Tracking Tag",
                "tag_number": new_tag_number,
                "tag_type": "RFID",
                "status": "Active",
                "activation_source": "Faulty Tag Replacement",
                "activation_time": now_datetime(),
            })
            new_tag_doc.insert(ignore_permissions=True)
            new_tag = {"name": new_tag_doc.name, "status": "Active"}

        # ------------------ STEP 6: Deactivate OLD Mapping ------------------
        frappe.db.set_value(
            "Production Item Tag Map",
            old_tag_map.name,
            {
                "is_active": 0,
                "deactivated_source": "Faulty Tag Replacement",
                "linked_on": now_datetime(),
                "activated_source": None,
            },
        )

        # ------------------ STEP 7: Create NEW Tag Mapping ------------------
        new_map = frappe.get_doc({
            "doctype": "Production Item Tag Map",
            "production_item": production_item.name,
            "tracking_tag": new_tag["name"],
            "activated_source": "Faulty Tag Replacement",
            "is_active": 1,
            "linked_on": now_datetime(),
        })
        new_map.insert(ignore_permissions=True)

        # ------------------ STEP 8: Update Production Item ------------------
        frappe.db.set_value("Production Item", production_item.name, "tracking_tag", new_tag["name"])

        # ------------------ STEP 9: Deactivate OLD Tag (optional, if you follow “one life per tag”) ------------------
        # If you prefer not to inactivate the old physical tag record, comment the block below.
        frappe.db.set_value(
            "Tracking Tag",
            old_tag["name"],
            {
                "status": "Inactive",
                "activation_source": "Faulty Tag Replacement",
                "activation_time": now_datetime(),
            },
        )

        # Audit note on PI
        frappe.get_doc({
            "doctype": "Comment",
            "comment_type": "Info",
            "reference_doctype": "Production Item",
            "reference_name": production_item.name,
            "content": f"Tag replaced: {old_tag_number} → {new_tag_number}",
        }).insert(ignore_permissions=True)

        frappe.db.commit()
        return {
            "status": "success",
            "message": _("RFID Tag replaced successfully"),
            "old_tag": old_tag.name,
            "new_tag": new_tag["name"],
            "prodution_item_tag_map": new_map.name,
            "production_item": production_item.name,
        }

    except frappe.ValidationError as e:
        frappe.db.rollback()
        frappe.local.response.http_status_code = 400
        return {"status": "error", "message": str(e)}
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "replace_rfid_tag() error")
        frappe.local.response.http_status_code = 500
        return {"status": "error", "message": str(e)}
