# trackerx_live/trackerx_live/api/scan_item.py

from __future__ import annotations

import json
import logging
import datetime

import frappe
from frappe import _

from trackerx_live.trackerx_live.utils.cell_operator_ws_util import (
    get_cell_operator_by_ws,
    validate_workstation_for_supported_operation,
)
from trackerx_live.trackerx_live.utils.trackerx_live_settings_util import TrackerXLiveSettings
from trackerx_live.trackerx_live.utils.sequence_of_operation import (
    SequenceOfOpeationUtil,
    ValidationResult,
)

# Site-scoped app logger → logs to sites/<site>/logs/trackerx_live.log
LOG = frappe.logger("trackerx_live", allow_site=True, file_count=20)
LOG.setLevel(logging.INFO)


def _now_iso():
    return datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc).isoformat()


@frappe.whitelist()
def scan_item(tags, workstation, scan_source="QC", remarks=None):
    try:
        # Normalize tags -> list[str]
        if isinstance(tags, str):
            try:
                tags = json.loads(tags) if tags.strip().startswith("[") else [tags]
            except Exception:
                tags = [tags]

        if not isinstance(tags, list) or not tags:
            frappe.throw("Please provide at least one tag_number", frappe.ValidationError)

        results = []

        # Workstation → operation, physical cell
        ws_info_list = get_cell_operator_by_ws(workstation)
        if not ws_info_list:
            frappe.throw(
                f"No operation/cell mapped for workstation {workstation}",
                frappe.ValidationError,
            )
        ws_info = ws_info_list[0]
        operation = ws_info["operation_name"]
        physical_cell = ws_info["cell_id"]

        # Settings (Single)
        try:
            tx_settings = frappe.get_single("TrackerX Live Settings")
            settings = {
                "strict_operation_flow": int(tx_settings.strict_operation_flow or 0),
                "auto_adjust_intermediate_operation": int(tx_settings.auto_adjust_intermediate_operation or 0),
            }
        except Exception:
            settings = {
                "strict_operation_flow": 0,
                "auto_adjust_intermediate_operation": 0,
            }

        for tag_number in tags:
            # --- Validate Tag existence and activation ---
            tag = frappe.get_all(
                "Tracking Tag",
                filters={"tag_number": tag_number},
                fields=["name"],
            )
            if not tag:
                frappe.throw(
                    "Invalid tag! This tag is not activated. Please use an activated tag. Contact your supervisor.",
                    frappe.ValidationError,
                )
            tag_id = tag[0]["name"]

            tag_map = frappe.db.get_value(
                "Production Item Tag Map",
                {"tracking_tag": tag_id, "is_active": True},
                ["name", "is_active", "production_item"],
                as_dict=True,
            )
            if not tag_map or not tag_map.is_active:
                frappe.throw(
                    "Invalid Tag! Tag already unlinked. Please use an activated tag. Contact your supervisor.",
                    frappe.ValidationError,
                )

            production_item_name = tag_map.production_item

            # ---------- SOP VALIDATION (single source of truth) ----------
            LOG.info({
                "event": "sequence_validate_start",
                "ts": _now_iso(),
                "tag_number": tag_number,
                "production_item": production_item_name,
                "workstation": workstation,
                "operation": operation,
                "physical_cell": physical_cell,
                "settings": settings,
            })

            verdict: ValidationResult = SequenceOfOpeationUtil.validate_scan(
                production_item=production_item_name,
                operation=operation,
                workstation=workstation,
                physical_cell=physical_cell,
                settings=settings,
            )

            if not verdict.is_allowed:
                # Persist a detailed error for UI visibility (Error Log)
                frappe.log_error(
                    message=json.dumps({
                        "event": "sop_block",
                        "ts": _now_iso(),
                        "tag_number": tag_number,
                        "production_item": production_item_name,
                        "workstation": workstation,
                        "operation": operation,
                        "physical_cell": physical_cell,
                        "code": verdict.code,
                        "message": verdict.message,
                        "expected_prev": verdict.expected_prev,
                        "last_op": verdict.last_op,
                    }, default=str),
                    title="TrackerX Live: SOP Blocked",
                )
                # Return user-friendly message
                msg = verdict.message or _("Scan not allowed at this step.")
                frappe.throw(msg, frappe.ValidationError)

            LOG.info({
                "event": "sequence_validate_pass",
                "ts": _now_iso(),
                "tag_number": tag_number,
                "production_item": production_item_name,
                "operation": operation,
                "workstation": workstation,
            })

            # ---------- Additional domain gates ----------
            production_item_doc = frappe.get_doc("Production Item", production_item_name)

            last_scan_log_doc = (
                frappe.get_doc("Item Scan Log", production_item_doc.last_scan_log)
                if production_item_doc.last_scan_log
                else None
            )
            is_defective_last = (
                last_scan_log_doc.status in ("QC Rework", "QC Rejected", "QC Recut") if last_scan_log_doc else False
            )
            is_rework_last = last_scan_log_doc.status in ("QC Rework",) if last_scan_log_doc else False

            if is_defective_last and not is_rework_last:
                frappe.throw(f"This Unit/Bundle is rejected by QC at {last_scan_log_doc.operation}")

            if production_item_doc.tracking_status == "Defective Unit Tagging" and not is_defective_last:
                frappe.throw(
                    "This is a Defective Unit tagged Item; it cannot be scanned unless it’s a rework.",
                    frappe.ValidationError,
                )

            # Validate workstation supports operation
            validate_workstation_for_supported_operation(
                workstation=workstation, operation=operation, api_source=scan_source
            )

            # ---------- Cancel existing logs for same op/ws (de-dup and avoid cancelling defective units). ----------
            existing_logs = frappe.get_all(
                "Item Scan Log",
                filters={
                    "production_item": production_item_name,
                    "operation": operation,
                    "workstation": workstation,
                    "log_status": ["!=", "Cancelled"],
                    "status": ["not in", ["QC Rework", "SP Rework"]],
                },
                fields=["name"],
            )

            LOG.info({
                "event": "cancellation_check",
                "ts": _now_iso(),
                "production_item": production_item_name,
                "operation": operation,
                "workstation": workstation,
                "found_logs": existing_logs,
            })        

            for log in existing_logs:
                frappe.db.set_value(
                    "Item Scan Log",
                    log["name"],
                    "log_status",
                    "Cancelled",
                    update_modified=False,
                )

            # ---------- Create new scan log (Draft by design) ----------
            production_item_bc_doc = frappe.get_doc(
                "Tracking Order Bundle Configuration", production_item_doc.bundle_configuration
            )
            operation_doc = frappe.get_doc("Operation", operation)
            operation_group_doc = frappe.get_doc("Operation Group", operation_doc.custom_operation_group)
            tracking_order_doc = frappe.get_doc("Tracking Order", production_item_doc.tracking_order)
            fg_item_doc = frappe.get_doc("Item", tracking_order_doc.item)
            style_master_doc = frappe.get_doc("Style Master", fg_item_doc.custom_style_master)
            physical_cell_doc = frappe.get_doc("Physical Cell", physical_cell)

            scan_log_doc = frappe.get_doc(
                {
                    "doctype": "Item Scan Log",
                    "production_item": production_item_name,
                    "operation": operation,
                    "workstation": workstation,
                    "physical_cell": physical_cell,
                    "scanned_by": frappe.session.user,
                    "scan_time": frappe.utils.now_datetime(),
                    "status": None,
                    "log_status": "Draft",
                    "log_type": "User Scanned",
                    "remarks": remarks or "",
                }
            )
            scan_log_doc.insert(ignore_permissions=True)

            # Fetch current status first to avoid unnecessary update
            current_status = frappe.db.get_value("Production Item", production_item_name, "status")

            fields_to_update = {
                "last_scan_log": scan_log_doc.name,
            }

            # Only set status if it's not already "In Production"
            if current_status != "In Production":
                fields_to_update["status"] = "In Production"

            # Update atomically
            frappe.db.set_value(
                "Production Item",
                production_item_name,
                fields_to_update,
                update_modified=False
            )            

            # ---------- BACKGROUND: create Skip-Adjusted logs if strict flow OFF ----------
            if not int(settings.get("strict_operation_flow", 0)):
                try:
                    frappe.enqueue(
                        "trackerx_live.trackerx_live.utils.skip_adjust_util.create_skip_adjusted_logs",
                        queue="short",
                        job_name=f"skip-adjust:{production_item_name}:{operation}",
                        timeout=120,
                        production_item_name=production_item_name,
                        current_operation=operation,
                        current_workstation=workstation,
                        current_physical_cell=physical_cell,
                        ts=scan_log_doc.scan_time,
                        user=frappe.session.user,
                    )
                except Exception:
                    frappe.log_error(frappe.get_traceback(), "Skip Adjusted enqueue (scan_item) failed")

            LOG.info({
                "event": "scan_log_created",
                "ts": _now_iso(),
                "scan_log_id": scan_log_doc.name,
                "production_item": production_item_name,
                "operation": operation,
                "workstation": workstation,
                "physical_cell": physical_cell,
                "scanned_by": frappe.session.user,
            })

            results.append(
                {
                    "message": "Item Scanned",
                    "scan_log_id": scan_log_doc.name,
                    "production_item_number": production_item_doc.production_item_number,
                    "tracking_order": production_item_doc.tracking_order,
                    "bundle_configuration": production_item_doc.bundle_configuration,
                    "component": production_item_doc.component,
                    "component_name": production_item_doc.component,
                    "size": production_item_doc.size,
                    "quantity": production_item_doc.quantity,
                    "physical_cell": production_item_doc.physical_cell,
                    "production_type": production_item_bc_doc.production_type,
                    "dut": "ON" if TrackerXLiveSettings.is_dut_on(production_item_doc.type) else "OFF",
                    "type": production_item_doc.type,
                    "operation": operation,
                    "operation_name": operation,
                    "operation_group": operation_group_doc.name if operation_group_doc else None,
                    "operation_group_name": operation_group_doc.group_name if operation_group_doc else None,
                    "operation_type": operation_doc.custom_operation_type if operation_doc else None,
                    "workstation": workstation,
                    "workstation_name": workstation,
                    "color": fg_item_doc.custom_colour_name,
                    "style": style_master_doc.style_name,
                    "season": fg_item_doc.custom_season,
                    "material": fg_item_doc.custom_material_composition,
                    "prev_operation_ids": [],
                    "prev_and_current_operation_ids": [operation],
                    "smv_in_secs": operation_doc.total_operation_time * 60,
                    "cell": physical_cell_doc.name,
                    "cell_no": physical_cell_doc.cell_number,
                    "cell_name": physical_cell_doc.cell_name,
                    "is_rework_scan": is_rework_last,
                    "prev_logged_defects": "",
                }
            )

        frappe.db.commit()
        return {"status": "completed", "code": 1200, "total_tags": len(tags), "data": results}

    except frappe.ValidationError as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "Scan Item API Error")
        frappe.local.response.http_status_code = 400
        return {"status": "error", "message": str(e)}
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "Scan Item API Error")
        frappe.local.response.http_status_code = 500
        return {"status": "error", "message": str(e)}
