# trackerx_live/trackerx_live/api/item_pass_api.py

import frappe
from frappe import _
from frappe.utils import now_datetime
from frappe.exceptions import ValidationError
from trackerx_live.trackerx_live.utils.production_completion_util import check_and_complete_production_item

@frappe.whitelist()
def item_pass(scan_log_id, remarks=None):
    try:
        if not scan_log_id:
            frappe.throw(_("Scan Log ID is required"), ValidationError)

        logged_time = now_datetime()

        scan_log_doc = frappe.get_doc("Item Scan Log", scan_log_id)
        if not scan_log_doc:
            frappe.throw(_("Invalid Scan Log ID: {0}").format(scan_log_id), ValidationError)

        # Guard: if this log was already cancelled by a concurrent request, reject it
        if scan_log_doc.log_status == "Cancelled":
            frappe.local.response.http_status_code = 409
            return {
                "status": "error",
                "message": _("This scan log was superseded by a more recent scan. Please re-scan."),
            }

        # -----------------------------------------------------------------------
        # Race-condition guard: cancel any OTHER non-cancelled, non-rework logs
        # for the same (production_item, operation, workstation) before completing
        # this one.  This handles the case where two scan_item calls raced through
        # the duplicate check while both were still in Draft state.
        # -----------------------------------------------------------------------
        sibling_logs = frappe.get_all(
            "Item Scan Log",
            filters={
                "production_item": scan_log_doc.production_item,
                "operation": scan_log_doc.operation,
                "workstation": scan_log_doc.workstation,
                "log_status": ["!=", "Cancelled"],
                "name": ["!=", scan_log_doc.name],                    # exclude self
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

        # Calculate cycle time
        cycle_time = None
        if scan_log_doc.scan_time:
            cycle_time = round((logged_time - scan_log_doc.scan_time).total_seconds(), 2)

        frappe.db.set_value(
            "Item Scan Log",
            scan_log_doc.name,
            {
                "logged_time": logged_time,
                "log_status": "Completed",
                "status": "Pass",
                "remarks": remarks or "",
            },
            update_modified=False,
        )

        frappe.db.set_value(
            "Production Item",
            scan_log_doc.production_item,
            "last_scan_log",
            scan_log_doc.name,
            update_modified=False,
        )

        frappe.db.commit()

        production_item_doc = frappe.get_doc("Production Item", scan_log_doc.production_item)
        check_and_complete_production_item(production_item_doc, scan_log_doc.operation)

        return {
            "status": "success",
            "message": f"Item Scan Log '{scan_log_id}' updated as Pass",
            "item_scan_log": scan_log_doc.name,
            "cycle_time": f"{cycle_time} seconds" if cycle_time is not None else None,
        }

    except frappe.ValidationError as e:
        frappe.log_error(frappe.get_traceback(), "item_pass() error")
        frappe.local.response.http_status_code = 400
        return {"status": "error", "message": str(e)}

    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "item_pass() error")
        frappe.local.response.http_status_code = 500
        return {"status": "error", "message": str(e)}