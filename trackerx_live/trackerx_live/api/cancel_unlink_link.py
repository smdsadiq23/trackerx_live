# trackerx_live/trackerx_live/api/cancel_unlink_link.py

from __future__ import annotations

import time
import frappe
from frappe import _


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_request_json():
    try:
        return frappe.request.get_json() or {}
    except Exception:
        return dict(frappe.local.form_dict or {})


def _success_response(data: dict, message: str):
    return {
        "data": data,
        "code": 1000,
        "status": "OK",
        "message": message,
        "timestamp": int(time.time() * 1000),
    }


def _error_response(message: str, code: int = 400):
    return {
        "data": None,
        "code": code,
        "status": "ERROR",
        "message": message,
        "timestamp": int(time.time() * 1000),
    }


# ---------------------------------------------------------------------------
# API: CANCEL UNLINK / LINK
# ---------------------------------------------------------------------------

@frappe.whitelist()
def cancel_unlink_link():
    """
    CANCEL Unlink / Link

    Authoritative rollback:
      - Find unit Production Items created via Unlink / Link
      - Cancel those unit PIs
      - Deactivate their tag mappings
      - Restore bundle PI
      - Insert Switch Log (audit + travel history)
    """

    try:
        frappe.db.begin()

        body = _get_request_json()
        data = body.get("data") or body

        bundle_pi_name = data.get("bundleProductionItem")

        if not bundle_pi_name:
            frappe.throw(_("bundleProductionItem is required for cancel"))

        # ------------------------------------------------------------
        # 1️⃣ Validate bundle Production Item
        # ------------------------------------------------------------
        bundle_pi = frappe.db.get_value(
            "Production Item",
            bundle_pi_name,
            ["name", "bundle_configuration", "status"],
            as_dict=True,
        )

        if not bundle_pi:
            frappe.throw(_("Invalid bundle Production Item"))

        bundle_bc = bundle_pi.get("bundle_configuration")
        if not bundle_bc:
            frappe.throw(_("Bundle configuration not found for bundle item"))

        # ------------------------------------------------------------
        # 2️⃣ Find unit Production Items created via Unlink / Link
        # ------------------------------------------------------------
        unit_pis = frappe.get_all(
            "Production Item",
            filters={
                "bundle_configuration": bundle_bc,
                "source": "Unlink Link",
                "docstatus": ["!=", 2],
            },
            fields=["name", "tracking_tag"],
        )

        if not unit_pis:
            frappe.throw(_("No Unlink / Link units found to cancel"))

        # ------------------------------------------------------------
        # 3️⃣ Cancel unit Production Items + deactivate tag maps
        # ------------------------------------------------------------
        for pi in unit_pis:
            # Cancel PI
            frappe.db.set_value(
                "Production Item",
                pi["name"],
                {
                    "docstatus": 2,
                    "status": "Cancelled",
                },
                update_modified=False,
            )

            # Deactivate active tag mappings
            frappe.db.set_value(
                "Production Item Tag Map",
                {
                    "production_item": pi["name"],
                    "is_active": 1,
                },
                {
                    "is_active": 0,
                    "deactivated_source": "Unlink Link Cancel",
                },
                update_modified=False,
            )

        # ------------------------------------------------------------
        # 4️⃣ Restore bundle PI (best-effort)
        # ------------------------------------------------------------
        frappe.db.set_value(
            "Production Item",
            bundle_pi_name,
            {
                "status": "In Production",
            },
            update_modified=False,
        )

        # ------------------------------------------------------------
        # 5️⃣ Switch Log (MANDATORY for audit / travel history)
        # ------------------------------------------------------------
        frappe.get_doc({
            "doctype": "Switch Log",
            "switch_type": "Cancel Unlink Link",
            "switched_on": frappe.utils.now(),
            "switched_by": frappe.session.user,
            "from_production_items": [
                {"production_item": pi["name"]} for pi in unit_pis
            ],
            "to_production_items": [
                {"production_item": bundle_pi_name}
            ],
        }).insert(ignore_permissions=True)

        frappe.db.commit()

        frappe.response.update(
            _success_response(
                data={
                    "bundleProductionItem": bundle_pi_name,
                    "cancelled": True,
                    "cancelledUnitCount": len(unit_pis),
                },
                message=_("Unlink / Link cancelled successfully"),
            )
        )
        return

    except frappe.ValidationError as e:
        frappe.db.rollback()
        frappe.local.response.http_status_code = 400
        frappe.response.update(_error_response(str(e), 400))
        return

    except Exception:
        frappe.db.rollback()
        frappe.log_error(
            frappe.get_traceback(),
            "Cancel Unlink / Link API Error",
        )
        frappe.local.response.http_status_code = 500
        frappe.response.update(
            _error_response(_("Unexpected error during Unlink / Link cancel"), 500)
        )
        return
