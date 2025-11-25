# trackerx_live/trackerx_live/api/log_defect.py

from __future__ import annotations

import json
from typing import List, Dict, Any

import frappe
from frappe import _
from frappe.exceptions import ValidationError
from frappe.utils import now_datetime

from trackerx_live.trackerx_live.trackerx_live.utils.trackerx_live_settings_util import TrackerXLiveSettings  # keep your existing import path
from trackerx_live.trackerx_live.utils.sequence_of_operation import (
    SequenceOfOpeationUtil,
    ValidationResult,
)

@frappe.whitelist()
def log_defective_units(scan_id: str = None, defective_units=None, device_id: str = None):
    """
    Defect Logging Flow with Defect Type:
      - Accepts scan_id, defective_units (JSON or list), device_id (optional).
      - Handles Component (DUT OFF) and Unit (DUT ON) flows.
    """
    try:
        if not scan_id or defective_units is None:
            frappe.throw(_("Missing required parameters: scan_id, defective_units"), ValidationError)

        # Normalize defective_units -> list[dict]
        if isinstance(defective_units, str):
            defective_units = json.loads(defective_units)
        if not isinstance(defective_units, list):
            frappe.throw(_("defective_units must be a list"), ValidationError)

        # Parent scan + PI
        parent_scan = frappe.get_doc("Item Scan Log", scan_id)
        parent_prod_name = parent_scan.get("production_item")
        if not parent_prod_name:
            frappe.throw(_("Parent scan does not have a linked Production Item"), ValidationError)

        parent_prod = frappe.get_doc("Production Item", parent_prod_name)
        parent_bc = frappe.get_doc("Tracking Order Bundle Configuration", parent_prod.get("bundle_configuration"))

        # Settings (won’t block duplicates here; we update same parent/op/ws)
        try:
            tx = frappe.get_single("TrackerX Live Settings")
            settings = {
                "strict_operation_flow": int(tx.strict_operation_flow or 0),
                "auto_adjust_intermediate_operation": int(tx.auto_adjust_intermediate_operation or 0),
                "skip_duplicate_check": 1,
            }
            strict_off = not int(tx.strict_operation_flow or 0)
        except Exception:
            settings = {"strict_operation_flow": 0, "auto_adjust_intermediate_operation": 0, "skip_duplicate_check": 1}
            strict_off = True

        # Optional sanity check: ensure parent op is in route (don’t block)
        if parent_scan.operation and parent_scan.workstation:
            verdict: ValidationResult = SequenceOfOpeationUtil.validate_scan(
                production_item=parent_prod.name,
                operation=parent_scan.operation,
                workstation=parent_scan.workstation,
                physical_cell=parent_scan.physical_cell or parent_prod.get("physical_cell") or "",
                settings=settings,
            )
            if not verdict.is_allowed and verdict.code == "NOT_IN_ROUTE":
                parent_scan.add_comment(
                    "Comment",
                    _("Note: Operation {0} was not resolved in route during defect logging.").format(
                        parent_scan.operation
                    ),
                )

        # DUT/flow switches
        is_dut_on = (parent_bc.production_type == "Bundle") and TrackerXLiveSettings.is_dut_on(parent_prod.type)
        is_partial_bundle_allowed = (
            (parent_bc.production_type == "Bundle") and TrackerXLiveSettings.is_partial_bundle_enabled(parent_prod.type)
        )
        parent_scan.dut = "ON" if is_dut_on else "OFF"

        # Parent scan base updates (first unit decides the decision name)
        first_defect_type = (defective_units[0].get("defect_type") or "QC Rework").strip()

        # ---------------------------------
        # COMPONENT FLOW (DUT OFF)
        # ---------------------------------
        if not is_dut_on:
            parent_scan.status = first_defect_type
            parent_scan.logged_time = now_datetime()
            parent_scan.log_type = "User Scanned"
            parent_scan.log_status = "Completed"
            parent_scan.remarks = f"{len(defective_units)} defective units received (DUT OFF - component flow)"
            parent_scan.set("defect_list", [])

            # Attach defects to parent
            for unit in defective_units:
                unit_defect_type = (unit.get("defect_type") or "QC Rework").strip()
                for d in unit.get("defects", []):
                    defect_id = d.get("defectid")
                    if not defect_id:
                        continue
                    if frappe.db.exists("Tracking Order Defect Master", defect_id):
                        defect_doc = frappe.get_doc("Tracking Order Defect Master", defect_id)
                        parent_scan.append("defect_list", {
                            "defect": defect_doc.name,
                            "defect_type": unit_defect_type,
                            "defect_code": getattr(defect_doc, "defect_code", None),
                            "defect_description": getattr(defect_doc, "defect_description", None),
                            "severity": getattr(defect_doc, "severity", None),
                            "defect_category": getattr(defect_doc, "defect_category", None),
                        })
                    else:
                        parent_scan.append("defect_list", {
                            "defect": defect_id,
                            "defect_type": unit_defect_type,
                        })

            parent_scan.save(ignore_permissions=True)
            frappe.db.commit()
            return {
                "status": "success",
                "dut_enabled": False,
                "scan_log_id": parent_scan.name,
                "message": "Parent scan updated and defects attached (Component Flow).",
                "total_units": len(defective_units),
            }

        # ---------------------------------
        # UNIT FLOW (DUT ON)
        # ---------------------------------
        parent_scan.status = "DUT Parent Defect"
        parent_scan.logged_time = now_datetime()
        parent_scan.log_type = "User Scanned"
        parent_scan.log_status = "Completed"
        parent_scan.remarks = (
            f"DUT ON: defective units logged as separate child units; partial bundle: {is_partial_bundle_allowed}"
        )
        parent_scan.save(ignore_permissions=True)

        created: List[Dict[str, Any]] = []
        parent_number = parent_prod.get("production_item_number") or parent_prod.name

        # Gather existing children (for seq AND capacity checks)
        existing_children = frappe.get_all(
            "Production Item",
            filters={"production_item_number": ["like", f"{parent_number}-%"]},
            fields=["production_item_number"],
        )
        existing_suffix = [
            int(x["production_item_number"].split("-")[-1])
            for x in existing_children
            if "-" in x["production_item_number"] and x["production_item_number"].split("-")[-1].isdigit()
        ]
        seq = max(existing_suffix) + 1 if existing_suffix else 1

        # ---- HARD CAP: Don’t allow more defective units than the bundle quantity ----
        bundle_qty = int(parent_bc.bundle_quantity or 0)
        already_created_count = len(existing_children)
        requested_new = len(defective_units)
        remaining = max(0, bundle_qty - already_created_count)
        if requested_new > remaining:
            raise ValidationError(
                _(
                    "Only {rem} of {total} defective units can be created for bundle {parent} "
                    "(already created: {created}). You requested {req}."
                ).format(rem=remaining, total=bundle_qty, parent=parent_number, created=already_created_count, req=requested_new)
            )

        # Reuse/create a single-unit BC for the children
        prev_child_bc_id = frappe.db.get_value(
            "Tracking Order Bundle Configuration",
            {"parent_production_item": parent_prod.name},
            "name",
        )
        if prev_child_bc_id:
            child_bc = frappe.get_doc("Tracking Order Bundle Configuration", prev_child_bc_id)
        else:
            child_bc = frappe.get_doc({
                "doctype": "Tracking Order Bundle Configuration",
                "bc_name": parent_bc.get("bc_name") or parent_prod.get("bundle_configuration"),
                "size": parent_prod.get("size"),
                "bundle_quantity": 1,
                "number_of_bundles": parent_prod.get("quantity") or 1,
                "production_type": "Single Unit",
                "parent": parent_prod.get("tracking_order"),
                "parenttype": "Tracking Order",
                "parentfield": "bundle_configurations",
                "source": "Defective Unit Tagging",
                "work_order": getattr(parent_bc, "work_order", None),
                "sales_order": getattr(parent_bc, "sales_order", None),
                "shade": getattr(parent_bc, "shade", None),
                "parent_production_item": parent_prod.name,
            })
            child_bc.insert(ignore_permissions=True)
        child_bc_name = child_bc.name

        # background strict flag already in strict_off
        for unit in defective_units:
            unit_defect_type = (unit.get("defect_type") or "QC Rework").strip()

            # Ensure/auto-create a tag for each child unit
            tag_value = unit.get("tag") or unit.get("tag_number")
            if not tag_value:
                frappe.throw(_("Missing tag number for a defective unit; please provide a unit tag."), ValidationError)

            tag_name = frappe.db.get_value("Tracking Tag", {"tag_number": tag_value}, "name")
            if not tag_name:
                try:
                    tag_doc = frappe.get_doc({
                        "doctype": "Tracking Tag",
                        "tag_number": tag_value,
                        "tag_type": unit.get("tag_type") or "Unknown",
                        "status": "Active",
                        "activation_time": now_datetime(),
                        "last_used_on": now_datetime(),
                        "remarks": f"Auto-created from defective unit tagging for {parent_number}",
                        "activation_source": "App",
                    })
                    tag_doc.insert(ignore_permissions=True)
                    tag_name = tag_doc.name
                except frappe.DuplicateEntryError:
                    frappe.db.rollback()
                    tag_name = frappe.db.get_value("Tracking Tag", {"tag_number": tag_value}, "name")

            if not tag_name:
                frappe.throw(
                    _("Failed to find or create Tracking Tag for value: {0}").format(tag_value),
                    ValidationError,
                )

            # Allocate a unique child production_item_number
            child_prod_number = f"{parent_number}-{seq:03d}"
            while frappe.db.exists("Production Item", {"production_item_number": child_prod_number}):
                seq += 1
                child_prod_number = f"{parent_number}-{seq:03d}"

            new_prod_fields = {
                "doctype": "Production Item",
                "production_item_number": child_prod_number,
                "tracking_order": parent_prod.get("tracking_order"),
                "bundle_configuration": child_bc_name,
                "tracking_tag": tag_name,
                "component": parent_prod.get("component"),
                "device_id": unit.get("device_id") or device_id or parent_prod.get("device_id"),
                "size": parent_prod.get("size"),
                "quantity": 1,
                "status": "In Production",
                "current_operation": parent_prod.get("current_operation"),
                "next_operation": parent_prod.get("next_operation"),
                "current_workstation": parent_prod.get("current_workstation"),
                "next_workstation": parent_prod.get("next_workstation"),
                "source": "Defective Unit Tagging",
                "tracking_status": "Active" if is_partial_bundle_allowed else "Defective Unit Tagging",
                "unlinked_source": None,
                "type": parent_prod.get("type"),
                "physical_cell": "",
                "last_scan_log": None,
            }
            new_prod = frappe.get_doc(new_prod_fields)
            new_prod.insert(ignore_permissions=True)

            # Map the unit tag
            pi_tag_map = frappe.get_doc({
                "doctype": "Production Item Tag Map",
                "production_item": new_prod.name,
                "tracking_tag": tag_name,
                "linked_on": now_datetime(),
                "is_active": 1,
            })
            pi_tag_map.insert(ignore_permissions=True)

            # Create child scan with defects
            child_scan = frappe.get_doc({
                "doctype": "Item Scan Log",
                "production_item": new_prod.name,
                "status": unit_defect_type,
                "logged_time": now_datetime(),
                "log_status": "Completed",
                "log_type": "User Scanned",
                "remarks": f"Auto-created defective unit ({unit_defect_type})",
                "scanned_by": frappe.session.user,
                "scan_time": now_datetime(),
                "workstation": parent_scan.workstation,
                "operation": parent_scan.operation,
                "physical_cell": parent_scan.physical_cell,
            })
            child_scan.insert(ignore_permissions=True)

            # BACKGROUND: Skip-Adjusted back-fill when strict flow OFF (for the new child PI)
            if strict_off:
                try:
                    frappe.enqueue(
                        "trackerx_live.trackerx_live.utils.skip_adjust_util.create_skip_adjusted_logs",
                        queue="short",
                        job_name=f"skip-adjust:{new_prod.name}:{parent_scan.operation}",
                        timeout=120,
                        production_item_name=new_prod.name,
                        current_operation=parent_scan.operation,
                        current_workstation=parent_scan.workstation,
                        current_physical_cell=parent_scan.physical_cell,
                        ts=child_scan.scan_time,
                        user=frappe.session.user,
                    )
                except Exception:
                    frappe.log_error(frappe.get_traceback(), "Skip Adjusted enqueue (log_defect child) failed")

            new_prod.last_scan_log = child_scan.name
            new_prod.save(ignore_permissions=True)

            created.append({
                "production_item": new_prod.name,
                "production_item_number": new_prod.get("production_item_number"),
                "tracking_tag": tag_value,
                "device_id": unit.get("device_id") or device_id or parent_prod.get("device_id"),
                "item_scan_log": child_scan.name,
            })

            seq += 1

        if is_partial_bundle_allowed:
            # Reduce parent to good units and mark as Pass
            reduced_the_bundle_to_good_units_bundle(
                parent_scan=parent_scan,
                parent_prod=parent_prod,
                parent_bc=parent_bc,
                defective_units=defective_units,
                is_dut_on=is_dut_on,
                unit_child_prod_items=[frappe.get_doc("Production Item", x["production_item"]) for x in created],
            )

        frappe.db.commit()
        return {
            "status": "success",
            "dut_enabled": True,
            "parent_scan_log": parent_scan.name,
            "total_units": len(defective_units),
            "created_units": created,
            "message": "Unit flow executed successfully",
        }

    except frappe.ValidationError as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "log_defective_units() error")
        frappe.local.response.http_status_code = 400
        return {"status": "error", "message": str(e)}
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "log_defective_units() error")
        frappe.local.response.http_status_code = 500
        return {"status": "error", "message": str(e)}


def reduced_the_bundle_to_good_units_bundle(
    parent_scan,
    parent_prod,
    parent_bc,
    defective_units: List[Dict[str, Any]],
    is_dut_on: bool,
    unit_child_prod_items: List[Any],
):
    """
    Partial Bundle: create a reduced 'good-unit' parent and mark Pass,
    relink tags, log Switch, and unlink the original parent.
    """
    reduced_qty = (parent_bc.bundle_quantity or 0) - len(defective_units)
    mappings = frappe.get_all(
        "Production Item Tag Map",
        filters={"production_item": parent_prod.name, "is_active": True},
        fields=["name", "tracking_tag"],
    )

    if reduced_qty > 0:
        # Create reduced bundle config (good units)
        new_parent_bc = frappe.copy_doc(parent_bc)
        new_parent_bc.name = None
        new_parent_bc.bundle_quantity = reduced_qty
        new_parent_bc.number_of_bundles = 1
        new_parent_bc.production_type = "Bundle"
        new_parent_bc.parent_bundle_configuration = parent_bc.name
        new_parent_bc.source = "Partial Bundle"
        new_parent_bc.activation_status = "Completed"
        new_parent_bc.insert(ignore_permissions=True)

        # Create new parent PI for good units
        good_unit_parent_prod_item = frappe.copy_doc(parent_prod)
        good_unit_parent_prod_item.name = None
        good_unit_parent_prod_item.bundle_configuration = new_parent_bc.name
        good_unit_parent_prod_item.quantity = reduced_qty
        good_unit_parent_prod_item.source = "Partial Bundle"
        good_unit_parent_prod_item.tracking_status = ""
        good_unit_parent_prod_item.status = "In Production"
        good_unit_parent_prod_item.insert(ignore_permissions=True)

        # Re-link old parent's tags to the new good-unit parent PI
        for mapping in mappings:
            new_bundle_map = frappe.new_doc("Production Item Tag Map")
            new_bundle_map.production_item = good_unit_parent_prod_item.name
            new_bundle_map.tracking_tag = mapping.get("tracking_tag")
            new_bundle_map.linked_on = now_datetime()
            new_bundle_map.is_active = 1
            new_bundle_map.activated_source = "Partial Bundle"
            new_bundle_map.deactivated_source = None
            new_bundle_map.insert(ignore_permissions=True)

        # Mark the reduced good-unit parent as Pass at current op
        item_scan_log = frappe.new_doc("Item Scan Log")
        item_scan_log.production_item = good_unit_parent_prod_item.name
        item_scan_log.workstation = parent_scan.workstation
        item_scan_log.operation = parent_scan.operation
        item_scan_log.physical_cell = parent_scan.physical_cell
        item_scan_log.scanned_by = parent_scan.scanned_by
        item_scan_log.scan_time = parent_scan.scan_time
        item_scan_log.logged_time = now_datetime()
        item_scan_log.status = "Pass"
        item_scan_log.log_status = "Completed"
        item_scan_log.log_type = "User Scanned"
        item_scan_log.remarks = "Partial bundle reduced: good-unit parent"
        item_scan_log.production_item_type = parent_scan.production_item_type
        item_scan_log.dut = "ON" if is_dut_on else "OFF"
        item_scan_log.device_id = parent_scan.device_id
        item_scan_log.insert(ignore_permissions=True)

        # Switch Log
        all_child_items = [x.name for x in unit_child_prod_items] + [good_unit_parent_prod_item.name]
        switch_log = frappe.new_doc("Switch Log")
        switch_log.switch_type = "Partial Bundle"
        switch_log.from_production_items = [parent_prod.name]
        switch_log.to_production_items = all_child_items
        switch_log.switched_on = now_datetime()
        switch_log.switched_by = frappe.session.user
        switch_log.remarks = "Partial bundle reduction"
        switch_log.insert(ignore_permissions=True)

    # Deactivate old parent mapping(s) and mark parent as switched/unlinked
    parent_prod.status = "Switched"
    parent_prod.tracking_status = "Unlinked"
    parent_prod.save(ignore_permissions=True)

    for mapping in mappings:
        parent_prod_mapping = frappe.get_doc("Production Item Tag Map", mapping.name)
        parent_prod_mapping.is_active = 0
        parent_prod_mapping.deactivated_source = "Partial Bundle Unlink"
        parent_prod_mapping.save(ignore_permissions=True)


@frappe.whitelist()
def unit_scan(production_item_id: str = None, scan_id: str = None, unit_tag: str = None, existing_defective_units=None):
    """
    Preview/validation used by the DUT UI before submit.
    - Enforces bundle-capacity using DB children + local (unsaved) entries.
    - Ensures tag is permissible.
    - Returns the next proposed child number (PARENT-XXX).
    """
    try:
        if not scan_id or not unit_tag:
            frappe.throw(_("Required info missing"), ValidationError)

        if isinstance(existing_defective_units, str):
            try:
                existing_defective_units = json.loads(existing_defective_units)
            except Exception:
                existing_defective_units = []
        existing_local_count = len(existing_defective_units or [])

        parent_scan = frappe.get_doc("Item Scan Log", scan_id)
        if not parent_scan.production_item:
            frappe.throw(_("Scan is not linked to a Production Item"), ValidationError)

        parent_prod = frappe.get_doc("Production Item", parent_scan.production_item)
        parent_bc = frappe.get_doc("Tracking Order Bundle Configuration", parent_prod.bundle_configuration)

        # Tag sanity: allow new/unused tag; block if actively mapped elsewhere
        tag = frappe.db.get_value("Tracking Tag", {"tag_number": unit_tag}, ["name"], as_dict=True)
        if tag:
            active_map = frappe.db.get_value(
                "Production Item Tag Map",
                {"tracking_tag": tag.name, "is_active": 1},
                ["name", "production_item"],
                as_dict=True,
            )
            if active_map and active_map.production_item != parent_prod.name:
                return {"status": "error", "message": _("Tag is already mapped to another item")}

        parent_number = parent_prod.get("production_item_number") or parent_prod.name
        bundle_qty = int(parent_bc.bundle_quantity or 0)

        # Count DB children
        existing_children = frappe.get_all(
            "Production Item",
            filters={"production_item_number": ["like", f"{parent_number}-%"]},
            fields=["production_item_number"],
        )
        already_created = len(existing_children)

        remaining_capacity = max(0, bundle_qty - already_created - existing_local_count)
        if remaining_capacity <= 0:
            return {
                "status": "error",
                "message": _(
                    "No capacity left in this bundle. Bundle Qty: {q}, Already created: {c}, Pending (local): {l}"
                ).format(q=bundle_qty, c=already_created, l=existing_local_count),
            }

        # Propose next child number
        suffixes = []
        for r in existing_children:
            pin = r["production_item_number"]
            if "-" in pin:
                tail = pin.split("-")[-1]
                if tail.isdigit():
                    suffixes.append(int(tail))
        next_seq = (max(suffixes) + 1) if suffixes else 1
        proposed_number = f"{parent_number}-{next_seq:03d}"

        return {
            "status": "ok",
            "proposed_production_item_number": proposed_number,
            "remaining_capacity_after_this": remaining_capacity - 1,
            "bundle_quantity": bundle_qty,
            "already_created": already_created,
            "local_pending": existing_local_count,
        }

    except frappe.ValidationError as e:
        frappe.log_error(frappe.get_traceback(), "unit_scan() error")
        frappe.local.response.http_status_code = 400
        return {"status": "error", "message": str(e)}
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "unit_scan() error")
        frappe.local.response.http_status_code = 500
        return {"status": "error", "message": str(e)}


def is_partial_bundle_allowed():
    # Kept for compatibility; real logic is via TrackerXLiveSettings.is_partial_bundle_enabled(...)
    return True
