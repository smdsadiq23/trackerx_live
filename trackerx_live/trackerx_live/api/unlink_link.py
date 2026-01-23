from __future__ import annotations

import time
import frappe
from frappe import _

from trackerx_live.trackerx_live.utils.cell_operator_ws_util import get_cell_operator_by_ws
from trackerx_live.trackerx_live.utils.sequence_of_operation import (
    SequenceOfOpeationUtil,
    ValidationResult,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now():
    return int(time.time() * 1000)


def _success(data, message):
    return {
        "status": "OK",
        "code": 1000,
        "message": message,
        "data": data,
        "timestamp": _now(),
    }


def _require(val, msg):
    if not val:
        frappe.throw(msg)


def _unit_tag_already_used(tag: str) -> bool:
    # Tag number already exists = already used anywhere
    return frappe.db.exists("Tracking Tag", {"tag_number": tag})


def _get_bundle_pi_by_tag(bundle_tag: str) -> dict:
    """
    Validate bundle tag and return bundle Production Item
    """
    tag_id = frappe.db.get_value(
        "Tracking Tag",
        {"tag_number": bundle_tag},
        "name",
    )
    if not tag_id:
        frappe.throw(_("Invalid bundle tag"))

    pi = frappe.db.get_value(
        "Production Item",
        {"tracking_tag": tag_id, "tracking_status": "Active"},
        [
            "name",
            "component",
            "quantity",
            "type",
            "tracking_order",
            "bundle_configuration",
            "device_id",
            "size",
            "status",
            "next_operation",
            "next_workstation",
        ],
        as_dict=True,
    )
    if not pi:
        frappe.throw(_("Invalid or inactive bundle tag"))

    if (pi.quantity or 0) <= 1:
        frappe.throw(_("Unlink / Link allowed only for bundle items"))

    is_main = frappe.db.get_value(
        "Tracking Component",
        pi.component,
        "is_main",
    )
    if not is_main:
        frappe.throw(_("Unlink / Link allowed only for MAIN bundle"))

    return pi


def _validate_sop(bundle_pi: dict, workstation: str):
    ws_info = get_cell_operator_by_ws(workstation)
    if not ws_info:
        frappe.throw(_("No operation mapped for workstation {0}").format(workstation))

    ws = ws_info[0]

    verdict: ValidationResult = SequenceOfOpeationUtil.validate_scan(
        production_item=bundle_pi["name"],
        operation=ws["operation_name"],
        workstation=workstation,
        physical_cell=ws["cell_id"],
        settings={
            "strict_operation_flow": int(
                frappe.get_single("TrackerX Live Settings").strict_operation_flow or 0
            )
        },
    )

    if not verdict.is_allowed:
        frappe.throw(verdict.message)


def _reserve_pi_numbers(tracking_order: str, count: int) -> list[str]:
    """
    Reserve Production Item Numbers in sequence.

    Uses:
      Tracking Order.production_item_series
      OR fallback to default PI series

    MUST be called inside a DB transaction.
    """

    if not count or count <= 0:
        return []

    # 1️⃣ Get number series from Tracking Order
    series = frappe.db.get_value(
        "Tracking Order",
        tracking_order,
        "production_item_series",
    )

    # Fallback (safe default)
    if not series:
        series = "PI-.YYYY.-.#####"

    reserved = []

    for _ in range(count):
        reserved.append(make_autoname(series))

    return reserved


# ---------------------------------------------------------------------------
# API 1️⃣ : VALIDATE BUNDLE
# ---------------------------------------------------------------------------

@frappe.whitelist()
def validate_bundle_unlink_link():
    payload = frappe.local.form_dict or {}

    workstation = payload.get("workstation")
    bundle_tag = payload.get("bundleTag")

    _require(workstation, _("workstation is required"))
    _require(bundle_tag, _("bundleTag is required"))

    bundle_pi = _get_bundle_pi_by_tag(bundle_tag)
    _validate_sop(bundle_pi, workstation)

    return _success(
        {
            "bundleTag": bundle_tag,
            "bundleProductionItem": bundle_pi["name"],
            "componentId": bundle_pi["component"],
            "bundleQuantity": bundle_pi["quantity"],
            "scannedUnitCount": 0,
            "pendingUnitCount": bundle_pi["quantity"],
            "scanCompleted": False,
        },
        _("Bundle validated successfully"),
    )


# ---------------------------------------------------------------------------
# API 2️⃣ : VALIDATE UNIT TAG (stateless)
# ---------------------------------------------------------------------------

@frappe.whitelist()
def validate_unit_unlink_link():
    payload = frappe.local.form_dict or {}

    unit_tag = payload.get("unitTag")
    bundle_tag = payload.get("bundleTag")

    _require(unit_tag, _("unitTag is required"))
    _require(bundle_tag, _("bundleTag is required"))

    if unit_tag == bundle_tag:
        frappe.throw(_("Unit tag cannot be same as bundle tag"))

    if _unit_tag_already_used(unit_tag):
        frappe.throw(_("Unit tag already used: {0}").format(unit_tag))

    return _success(
        {"unitTag": unit_tag, "valid": True},
        _("Unit tag validated"),
    )


# ---------------------------------------------------------------------------
# API 3️⃣ : SUBMIT UNLINK / LINK
# ---------------------------------------------------------------------------

@frappe.whitelist()
def submit_unlink_link():
    payload = frappe.local.form_dict or {}

    workstation = payload.get("wsId")
    bundle_tag = payload.get("bundleTag")
    unit_tags = payload.get("unitTags") or []

    _require(workstation, _("wsId is required"))
    _require(bundle_tag, _("bundleTag is required"))

    if not isinstance(unit_tags, list) or not unit_tags:
        frappe.throw(_("unitTags must be a non-empty list"))

    # --------------------------------------------------
    # 1️⃣ Resolve + validate bundle tag → Production Item
    # --------------------------------------------------
    bundle_tag_id = frappe.db.get_value(
        "Tracking Tag",
        {"tag_number": bundle_tag},
        "name",
    )
    if not bundle_tag_id:
        frappe.throw(_("Invalid bundle tag"))

    bundle_pi_name = frappe.db.get_value(
        "Production Item",
        {"tracking_tag": bundle_tag_id, "tracking_status": "Active"},
        "name",
    )
    if not bundle_pi_name:
        frappe.throw(_("Invalid or inactive bundle tag"))

    bundle_pi = frappe.get_doc("Production Item", bundle_pi_name)

    if (bundle_pi.quantity or 0) <= 1:
        frappe.throw(_("Unlink / Link allowed only for bundle items"))

    # MAIN component check
    is_main = frappe.db.get_value(
        "Tracking Component",
        bundle_pi.component,
        "is_main",
    )
    if not is_main:
        frappe.throw(_("Unlink / Link allowed only for MAIN bundle"))

    # --------------------------------------------------
    # 2️⃣ Validate unit tag count
    # --------------------------------------------------
    if len(unit_tags) != bundle_pi.quantity:
        frappe.throw(
            _("Expected {0} unit tags, got {1}")
            .format(bundle_pi.quantity, len(unit_tags))
        )

    # --------------------------------------------------
    # 3️⃣ SOP validation (bundle-level)
    # --------------------------------------------------
    ws_info = get_cell_operator_by_ws(workstation)
    if not ws_info:
        frappe.throw(_("No operation mapped for workstation {0}").format(workstation))

    ws_info = ws_info[0]

    verdict = SequenceOfOpeationUtil.validate_scan(
        production_item=bundle_pi.name,
        operation=ws_info["operation_name"],
        workstation=workstation,
        physical_cell=ws_info["cell_id"],
        settings={
            "strict_operation_flow": int(
                frappe.get_single("TrackerX Live Settings").strict_operation_flow or 0
            )
        },
    )

    if not verdict.is_allowed:
        frappe.throw(verdict.message)

    # --------------------------------------------------
    # 4️⃣ HARD unit-tag validation
    # --------------------------------------------------
    seen = set()
    for utag in unit_tags:
        if utag in seen:
            frappe.throw(_("Duplicate unit tag: {0}").format(utag))
        seen.add(utag)

        # unit tag must NOT already exist
        if frappe.db.exists("Tracking Tag", {"tag_number": utag}):
            frappe.throw(_("Unit tag already used: {0}").format(utag))

    # --------------------------------------------------
    # 5️⃣ Reserve Production Item Numbers
    # --------------------------------------------------
    reserved_numbers = _reserve_pi_numbers(
        bundle_pi.tracking_order,
        len(unit_tags),
    )

    if not reserved_numbers or len(reserved_numbers) != len(unit_tags):
        frappe.throw(_("Unable to reserve Production Item numbers"))

    # --------------------------------------------------
    # 6️⃣ TRANSACTION START
    # --------------------------------------------------
    frappe.db.begin()

    try:
        created_units = []

        # Get bundle tag details (inherit tag_type)
        bundle_tag_doc = frappe.get_doc("Tracking Tag", bundle_tag_id)
        bundle_tag_type = getattr(bundle_tag_doc, "tag_type", None)

        for idx, unit_tag in enumerate(unit_tags):

            # ---- Tracking Tag ----
            unit_tag_doc = frappe.get_doc({
                "doctype": "Tracking Tag",
                "tag_number": unit_tag,
                "tag_type": bundle_tag_type,
                "activation_source": "Unlink Link",
                "status": "Active",
            })
            unit_tag_doc.insert(ignore_permissions=True)

            # ---- Production Item ----
            pi_doc = frappe.get_doc({
                "doctype": "Production Item",

                # Identity
                "production_item_number": reserved_numbers[idx],
                "tracking_tag": unit_tag_doc.name,
                "tracking_order": bundle_pi.tracking_order,
                "bundle_configuration": bundle_pi.bundle_configuration,
                "component": bundle_pi.component,

                # Quantity / size
                "quantity": 1,
                "size": bundle_pi.size,

                # Operation context (INHERIT BUNDLE)
                "current_operation": bundle_pi.current_operation,
                "current_workstation": bundle_pi.current_workstation,
                "next_operation": bundle_pi.next_operation,
                "next_workstation": bundle_pi.next_workstation,
                "physical_cell": bundle_pi.physical_cell,

                # Device / type
                "device_id": bundle_pi.device_id,
                "type": bundle_pi.type,

                # Status
                "status": bundle_pi.status,
                "tracking_status": "Active",
                "source": "Unlink Link",
            })
            pi_doc.insert(ignore_permissions=True)

            # ---- Production Item Tag Map ----
            frappe.get_doc({
                "doctype": "Production Item Tag Map",
                "production_item": pi_doc.name,
                "tracking_tag": unit_tag_doc.name,
                "is_active": 1,
                "linked_on": frappe.utils.now_datetime(),
                "activated_source": "Tag Switch",
            }).insert(ignore_permissions=True)

            # ---- Switch Log ----
            frappe.get_doc({
                "doctype": "Switch Log",
                "switch_type": "Bundle to Single Unit",
                "switched_on": frappe.utils.now_datetime(),
                "switched_by": frappe.session.user,
                "from_production_items": [
                    {"production_item": bundle_pi.name}
                ],
                "to_production_items": [
                    {"production_item": pi_doc.name}
                ],
            }).insert(ignore_permissions=True)

            # ---- Item Scan Log (ACTIVATION) ----
            frappe.get_doc({
                "doctype": "Item Scan Log",
                "production_item": pi_doc.name,
                "tracking_tag": unit_tag_doc.name,
                "operation": ws_info["operation_name"],
                "workstation": workstation,
                "physical_cell": ws_info["cell_id"],
                "status": "Activated",
                "log_status": "Completed",
                "log_type": "Auto",
                "quantity": 1,
                "scan_time": frappe.utils.now_datetime(),
                "scanned_by": frappe.session.user,
            }).insert(ignore_permissions=True)

            created_units.append({
                "production_item": pi_doc.name,
                "production_item_number": pi_doc.production_item_number,
                "tag": unit_tag,
            })

        # --------------------------------------------------
        # 7️⃣ Deactivate bundle tag mapping
        # --------------------------------------------------
        frappe.db.set_value(
            "Production Item Tag Map",
            {
                "production_item": bundle_pi.name,
                "tracking_tag": bundle_pi.tracking_tag,
                "is_active": 1,
            },
            {
                "is_active": 0,
                "deactivated_source": "Unlink Link",
            },
            update_modified=False,
        )

        # --------------------------------------------------
        # 8️⃣ Mark bundle as scrapped
        # --------------------------------------------------
        frappe.db.set_value(
            "Production Item",
            bundle_pi.name,
            {
                "status": "Unlink Link Scrap",
                "tracking_status": "Completed",
                "unlinked_source": "Unlink Link",
            },
            update_modified=False,
        )

        frappe.db.commit()

        # --------------------------------------------------
        # 9️⃣ RESPONSE
        # --------------------------------------------------
        return _success(
            {
                "bundleProductionItem": bundle_pi.name,
                "bundleQuantity": bundle_pi.quantity,
                "unitItems": created_units,
            },
            _("Unlink / Link completed successfully"),
        )

    except Exception:
        frappe.db.rollback()
        raise


# ---------------------------------------------------------------------------
# API 4️⃣ : CANCEL UNLINK / LINK
# ---------------------------------------------------------------------------

@frappe.whitelist()
def cancel_unlink_link():
    payload = frappe.local.form_dict or {}
    data = payload.get("data") or payload

    bundle_pi = data.get("bundleProductionItem")
    unit_items = data.get("unitItems") or []

    _require(bundle_pi, _("bundleProductionItem is required"))

    frappe.db.begin()
    try:
        # Delete created unit PIs (cascade deletes scan logs & maps)
        for u in unit_items:
            if u.get("productionItem"):
                frappe.delete_doc(
                    "Production Item",
                    u["productionItem"],
                    ignore_permissions=True,
                    force=True,
                )

        # Restore bundle status
        frappe.db.set_value(
            "Production Item",
            bundle_pi,
            "status",
            "In Production",
        )

        frappe.db.commit()

        return _success(
            {"bundleProductionItem": bundle_pi, "cancelled": True},
            _("Unlink / Link cancelled"),
        )

    except Exception:
        frappe.db.rollback()
        raise
