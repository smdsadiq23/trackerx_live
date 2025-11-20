import frappe
from frappe import _
from trackerx_live.trackerx_live.utils.cell_operator_ws_util import (
    get_cell_operator_by_ws,
    validate_workstation_for_supported_operation,
)
import json
import datetime

from trackerx_live.trackerx_live.utils.trackerx_live_settings_util import TrackerXLiveSettings
from trackerx_live.trackerx_live.utils.sequence_of_operation import SequenceOfOpeationUtil

LOG = frappe.logger("trackerx_live")  # writes to sites/.../logs/frappe.log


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

        # Workstation → operation, cell
        ws_info_list = get_cell_operator_by_ws(workstation)
        if not ws_info_list:
            frappe.throw(
                f"No operation/cell mapped for workstation {workstation}",
                frappe.ValidationError,
            )
        ws_info = ws_info_list[0]
        operation = ws_info["operation_name"]
        physical_cell = ws_info["cell_id"]

        # Read current strict flow flags once (Single doctype)
        # Falls back to 0/False if something's not set.
        try:
            tx_settings = frappe.get_single("TrackerX Live Settings")
            strict_operation_flow = int(tx_settings.strict_operation_flow or 0)
            auto_adjust_intermediate_operation = int(tx_settings.auto_adjust_intermediate_operation or 0)
        except Exception:
            # safe defaults if settings not available yet
            strict_operation_flow = 0
            auto_adjust_intermediate_operation = 0

        for tag_number in tags:
            try:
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

                # --- Production Item ---
                production_item_name = tag_map.production_item

                # --- Sequence / Strict Operation Flow validation (repo utility) ---
                LOG.info({
                    "event": "sequence_check_start",
                    "ts": _now_iso(),
                    "tag_number": tag_number,
                    "production_item": production_item_name,
                    "workstation": workstation,
                    "operation": operation,
                    "physical_cell": physical_cell,
                    "strict_operation_flow": strict_operation_flow,
                    "auto_adjust_intermediate_operation": auto_adjust_intermediate_operation,
                })

                seq_result = SequenceOfOpeationUtil.can_this_item_scan_in_this_operation(
                    production_item=production_item_name,
                    workstation=workstation,
                    operation=operation,
                    physical_cell=physical_cell,
                )

                if not seq_result or not isinstance(seq_result, dict):
                    # Unexpected response from validator util
                    frappe.log_error(
                        message=json.dumps({
                            "event": "sequence_check_unexpected_response",
                            "ts": _now_iso(),
                            "tag_number": tag_number,
                            "production_item": production_item_name,
                            "workstation": workstation,
                            "operation": operation,
                            "physical_cell": physical_cell,
                            "seq_result": seq_result
                        }, default=str),
                        title="TrackerX Live: Sequence Check Unexpected Response"
                    )
                    frappe.throw(
                        "Sequence validation failed due to an unexpected response. Please contact your supervisor.",
                        frappe.ValidationError,
                    )

                is_allowed = bool(seq_result.get("is_allowed"))
                if not is_allowed:
                    # Prefer the utility's message if present
                    msg = seq_result.get("message")
                    expected_prev = seq_result.get("expected_prev")
                    reason = seq_result.get("reason")

                    # Log the SOP block with context
                    frappe.log_error(
                        message=json.dumps({
                            "event": "sequence_check_block",
                            "ts": _now_iso(),
                            "tag_number": tag_number,
                            "production_item": production_item_name,
                            "workstation": workstation,
                            "operation": operation,
                            "physical_cell": physical_cell,
                            "strict_operation_flow": strict_operation_flow,
                            "auto_adjust_intermediate_operation": auto_adjust_intermediate_operation,
                            "expected_prev": expected_prev,
                            "reason": reason,
                            "message": msg
                        }, default=str),
                        title="TrackerX Live: SOP Blocked"
                    )

                    if strict_operation_flow and expected_prev:
                        msg = msg or _("Strict Operation Flow: please scan the expected previous operation first: {0}").format(expected_prev)
                        frappe.throw(msg, frappe.ValidationError)

                    if not msg:
                        msg = "Scan not allowed at this step. This item may have already been scanned in this operation or the sequence is invalid."

                    frappe.throw(msg, frappe.ValidationError)

                # Allowed → record an info log
                LOG.info({
                    "event": "sequence_check_pass",
                    "ts": _now_iso(),
                    "tag_number": tag_number,
                    "production_item": production_item_name,
                    "workstation": workstation,
                    "operation": operation,
                    "physical_cell": physical_cell,
                    "seq_reason": seq_result.get("reason"),
                })

                # --- Load domain docs (unchanged from your version) ---
                production_item_doc = frappe.get_doc("Production Item", production_item_name)
                production_item_bc_doc = frappe.get_doc(
                    "Tracking Order Bundle Configuration", production_item_doc.bundle_configuration
                )
                operation_doc = frappe.get_doc("Operation", operation)
                operation_group_doc = frappe.get_doc("Operation Group", operation_doc.custom_operation_group)
                tracking_order_doc = frappe.get_doc("Tracking Order", production_item_doc.tracking_order)
                fg_item_doc = frappe.get_doc("Item", tracking_order_doc.item)
                style_master_doc = frappe.get_doc("Style Master", fg_item_doc.custom_style_master)
                physical_cell_doc = frappe.get_doc("Physical Cell", physical_cell)

                # --- Gate based on last scan + defective flow ---
                last_scan_log_doc = (
                    frappe.get_doc("Item Scan Log", production_item_doc.last_scan_log)
                    if production_item_doc.last_scan_log
                    else None
                )

                is_defective_last = (
                    last_scan_log_doc.status in ("QC Rework", "QC Reject", "QC Recut") if last_scan_log_doc else False
                )
                is_rework_last = last_scan_log_doc.status in ("QC Rework",) if last_scan_log_doc else False

                if is_defective_last and not is_rework_last:
                    frappe.throw(f"This Unit/Bundle is rejected by QC at {last_scan_log_doc.current_operation}")

                if production_item_doc.tracking_status == "Defective Unit Tagging" and not is_defective_last:
                    frappe.throw(
                        "This is a Defective Unit tagged Item; it cannot be scanned unless it’s a rework.",
                        frappe.ValidationError,
                    )

                # Validate workstation → operation support
                validate_workstation_for_supported_operation(
                    workstation=workstation, operation=operation, api_source=scan_source
                )

                # --- Cancel existing logs for same op/ws (de-dup) ---
                existing_logs = frappe.get_all(
                    "Item Scan Log",
                    filters={
                        "production_item": production_item_name,
                        "operation": operation,
                        "workstation": workstation,
                        "log_status": ["!=", "Cancelled"],
                    },
                    fields=["name"],
                )
                for log in existing_logs:
                    frappe.db.set_value(
                        "Item Scan Log",
                        log["name"],
                        "log_status",
                        "Cancelled",
                        update_modified=False,
                    )

                # --- Create new scan log ---
                scan_log_doc = frappe.get_doc(
                    {
                        "doctype": "Item Scan Log",
                        "production_item": production_item_name,
                        "operation": operation,
                        "workstation": workstation,
                        "physical_cell": physical_cell,
                        "scanned_by": frappe.session.user,
                        "scan_time": frappe.utils.now_datetime(),
                        "logged_time": frappe.utils.now_datetime(),
                        "status": None,
                        "log_status": "Draft",
                        "log_type": "User Scanned",
                        "remarks": remarks or "",
                    }
                )
                scan_log_doc.insert(ignore_permissions=True)

                # Success log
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

                # (Optional) publish realtime to dashboards here if you already use it
                # frappe.publish_realtime(event="txlive_scan", message={"scan_log": scan_log_doc.name})

                # NOTE: prev_operations is not used in UI payload currently; keep as empty list unless you re-enable map util.
                prev_operations = []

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
                        "prev_operation_ids": prev_operations,
                        "prev_and_current_operation_ids": prev_operations + [operation],
                        "smv_in_secs": operation_doc.total_operation_time * 60,
                        "cell": physical_cell_doc.name,
                        "cell_no": physical_cell_doc.cell_number,
                        "cell_name": physical_cell_doc.cell_name,
                        "is_rework_scan": is_rework_last,
                        "prev_logged_defects": "",
                    }
                )

            except Exception as inner_e:
                # bubble up so outer handler formats/rolls back
                raise inner_e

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
