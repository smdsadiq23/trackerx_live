# trackerx_live/trackerx_live/api/count.py

import json
import frappe
from frappe import _
from frappe.utils import now_datetime
from frappe.exceptions import ValidationError

from trackerx_live.trackerx_live.utils.sequence_of_operation import SequenceOfOpeationUtil
from trackerx_live.trackerx_live.utils.cell_operator_ws_util import (
    validate_workstation_for_supported_operation,
    get_cell_operator_by_ws,
)
from trackerx_live.trackerx_live.api.counted_info import get_counted_info
from trackerx_live.trackerx_live.utils.production_completion_util import (
    check_and_complete_production_item,
)


@frappe.whitelist()
def count_tags(tag_numbers, ws_name):
    try:
        if not ws_name:
            frappe.throw(_("No mapping found for workstation: {0}").format(ws_name), ValidationError)

        # normalize tags
        if isinstance(tag_numbers, str):
            try:
                tag_numbers = json.loads(tag_numbers)
            except Exception:
                tag_numbers = [tag_numbers]
        if not isinstance(tag_numbers, list) or not tag_numbers:
            frappe.throw(_("tag_numbers must be a non-empty list"), ValidationError)

        created_logs, errors = [], []
        current_components_map, all_scanned_units_info = {}, []
        current_unit_count = 0

        ws_info_list = get_cell_operator_by_ws(ws_name)
        if not ws_info_list:
            frappe.throw(_(f"No operation/cell mapped for workstation {ws_name}"), ValidationError)
        ws_info = ws_info_list[0]
        current_operation = ws_info["operation_name"]
        physical_cell = ws_info["cell_id"]
        current_workstation = ws_info["workstation"]

        # settings (for strict flag)
        try:
            tx = frappe.get_single("TrackerX Live Settings")
            strict_off = not int(tx.strict_operation_flow or 0)
        except Exception:
            strict_off = True

        for tag_number in tag_numbers:
            tag = frappe.get_all("Tracking Tag", filters={"tag_number": tag_number}, fields=["name"])
            if not tag:
                errors.append({"tag": tag_number, "reason": "TAG_NOT_FOUND", "message": "Tag not found"})
                continue
            tag_id = tag[0]["name"]

            # --- FIX: Prefer the ACTIVE tag map for this tag ---
            tag_map_list = frappe.get_all(
                "Production Item Tag Map",
                filters={"tracking_tag": tag_id, "is_active": 1},
                fields=["name", "is_active", "production_item"],
                order_by="creation desc",
                limit_page_length=1,
            )

            if not tag_map_list:
                # Fallback: take the latest map even if inactive
                fallback_list = frappe.get_all(
                    "Production Item Tag Map",
                    filters={"tracking_tag": tag_id},
                    fields=["name", "is_active", "production_item"],
                    order_by="creation desc",
                    limit_page_length=1,
                )
                if not fallback_list:
                    errors.append({"tag": tag_number, "reason": "TAG_NOT_LINKED", "message": "Tag not linked"})
                    continue
                tag_map = fallback_list[0]
            else:
                tag_map = tag_map_list[0]

            if not tag_map.is_active:
                errors.append({"tag": tag_number, "reason": "TAG_INACTIVE", "message": "Tag is deactivated"})
                continue

            # STRICT SOP: block out-of-route
            sop = SequenceOfOpeationUtil.can_this_item_scan_in_this_operation(
                production_item=tag_map.production_item,
                workstation=current_workstation,
                operation=current_operation,
                physical_cell=physical_cell,
            )
            if not sop.get("is_allowed"):
                errors.append({
                    "tag": tag_number,
                    "reason": sop.get("reason") or "SOP_BLOCK",
                    "message": sop.get("message") or "Scan not allowed at this operation",
                    "expected_prev": sop.get("expected_prev"),
                    "old_logs": sop.get("old_logs"),
                })
                continue

            production_item_doc = frappe.get_doc("Production Item", tag_map.production_item)

            validate_workstation_for_supported_operation(
                workstation=current_workstation, operation=current_operation, api_source="Count"
            )

            # cancel prior non-cancelled logs for same (PI, op, ws)
            existing_logs = frappe.get_all(
                "Item Scan Log",
                filters={
                    "production_item": production_item_doc.name,
                    "operation": current_operation,
                    "workstation": current_workstation,
                    "log_status": ["!=", "Cancelled"],
                },
                fields=["name"],
            )
            for log in existing_logs:
                frappe.db.set_value("Item Scan Log", log["name"], "log_status", "Cancelled", update_modified=False)

            # insert new "Counted"
            now_ts = now_datetime()
            new_scan_log = frappe.new_doc("Item Scan Log")
            new_scan_log.production_item = production_item_doc.name
            new_scan_log.operation = current_operation
            new_scan_log.workstation = current_workstation
            new_scan_log.physical_cell = physical_cell
            new_scan_log.scanned_by = frappe.session.user
            new_scan_log.scan_time = now_ts
            new_scan_log.logged_time = now_ts
            new_scan_log.status = "Counted"
            new_scan_log.log_status = "Completed"
            new_scan_log.log_type = "User Scanned"
            new_scan_log.production_item_type = production_item_doc.type
            new_scan_log.insert()

            # -----------------------------------------------------------------------
            # Race-condition guard: cancel any sibling logs that also raced through
            # the SOP check and were inserted concurrently. Whichever request wins
            # the post-insert cancel owns the final Completed log.
            # -----------------------------------------------------------------------
            sibling_logs = frappe.get_all(
                "Item Scan Log",
                filters={
                    "production_item": production_item_doc.name,
                    "operation": current_operation,
                    "workstation": current_workstation,
                    "log_status": ["!=", "Cancelled"],
                    "name": ["!=", new_scan_log.name],
                    "status": ["not in", ["QC Rework", "SP Rework"]],
                },
                fields=["name"],
            )
            for sibling in sibling_logs:
                frappe.db.set_value(
                    "Item Scan Log",
                    sibling["name"],
                    "log_status",
                    "Cancelled",
                    update_modified=False,
                )            

            # Only update status if not already "In Production"
            current_status = frappe.db.get_value("Production Item", production_item_doc.name, "status")

            fields_update = {"last_scan_log": new_scan_log.name}
            if current_status != "In Production":
                fields_update["status"] = "In Production"

            frappe.db.set_value(
                "Production Item",
                production_item_doc.name,
                fields_update,
                update_modified=False
            )

            # NEW: try to complete + unlink if this is the final in-house op
            try:
                check_and_complete_production_item(
                    production_item_doc=production_item_doc,
                    current_operation=current_operation,
                )
            except Exception:
                # Do not block counting; surface in error log
                frappe.log_error(frappe.get_traceback(), "count_tags(): completion/unlink check failed")

            # BACKGROUND: Skip-Adjusted back-fill when strict flow OFF
            if strict_off:
                try:
                    frappe.enqueue(
                        "trackerx_live.trackerx_live.utils.skip_adjust_util.create_skip_adjusted_logs",
                        queue="short",
                        job_name=f"skip-adjust:{production_item_doc.name}:{current_operation}",
                        timeout=120,
                        production_item_name=production_item_doc.name,
                        current_operation=current_operation,
                        current_workstation=current_workstation,
                        current_physical_cell=physical_cell,
                        ts=now_ts,
                        user=frappe.session.user,
                    )
                except Exception:
                    frappe.log_error(frappe.get_traceback(), "Skip Adjusted enqueue (count) failed")

            created_logs.append({"tag": tag_number, "log": new_scan_log.name})

            qty = production_item_doc.quantity or 0
            current_unit_count += qty

            tracking_order_doc = frappe.get_doc("Tracking Order", production_item_doc.tracking_order)
            fg_item_doc = frappe.get_doc("Item", tracking_order_doc.item)
            all_scanned_units_info.append({
                "operation_name": current_operation,
                "production_type": production_item_doc.type or "",
                "bundle_count": 1,
                "total_count": qty,
                "product_code": production_item_doc.production_item_number,
                "style": fg_item_doc.custom_style_master or "",
                "colour_name": fg_item_doc.custom_colour_name or "",
                "material_composition": fg_item_doc.custom_material_composition or "",
                "components": [],
            })

            comp_name = frappe.db.get_value("Tracking Component", production_item_doc.component, "component_name")
            if comp_name:
                current_components_map[comp_name] = current_components_map.get(comp_name, 0) + qty

        # aggregates
        today_info = get_counted_info(ws_name, "today")
        current_hour_info = get_counted_info(ws_name, "current_hour")

        frappe.db.commit()

        if not created_logs:
            # Build a targeted message for SOP blocks
            sop_blocks = [e for e in errors if (e.get("reason") or "").upper() in {"NOT_IN_ROUTE", "PREV_OP_MISSED", "SOP_BLOCK", "STRICT_PREV_REQUIRED"}]
            if sop_blocks:
                expected_prev = sorted({e.get("expected_prev") for e in sop_blocks if e.get("expected_prev")})
                hint = f" Previous operation expected: {', '.join(expected_prev)}." if expected_prev else ""
                return {
                    "status": "error",
                    "message": _("Out-of-sequence scan. Please complete the previous operation before counting.") + hint,
                    "total_tags": len(tag_numbers),
                    "logged_tags": 0,
                    "error_tags": len(errors),
                    "today_count": today_info.get("total_count", 0),
                    "current_hour_count": current_hour_info.get("total_count", 0),
                    "errors_info": errors,
                }

            # Non-SOP failures
            return {
                "status": "error",
                "message": _("No bundles/units were counted due to validation errors."),
                "total_tags": len(tag_numbers),
                "logged_tags": 0,
                "error_tags": len(errors),
                "today_count": today_info.get("total_count", 0),
                "current_hour_count": current_hour_info.get("total_count", 0),
                "errors_info": errors,
            }

        transformed_components = [
            {"component_name": name, "total_count": count}
            for name, count in current_components_map.items()
        ]
        counted_info_data = {
            "total_count": current_unit_count,
            "bundle_count": len(created_logs),
            "components": transformed_components,
            "operations": all_scanned_units_info,
        }

        return {
            "status": "success",
            "total_tags": len(tag_numbers),
            "logged_tags": len(created_logs),
            "error_tags": len(errors),
            "current_bundle_count": len(created_logs),
            "current_unit_count": current_unit_count,
            "today_count": today_info.get("total_count", 0),
            "current_hour_count": current_hour_info.get("total_count", 0),
            "component_wise_current_count": current_components_map,
            "counted_info": counted_info_data,
            "logged_tags_info": created_logs,
            "errors_info": errors,
        }

    except frappe.ValidationError as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "count_tags() error")
        frappe.local.response.http_status_code = 400
        return {"status": "error", "message": str(e)}
    except Exception:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "count_tags() error")
        frappe.local.response.http_status_code = 500
        return {"status": "error", "message": _("Unexpected error while counting tags")}
