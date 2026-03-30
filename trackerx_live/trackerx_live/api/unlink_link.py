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


def _error(message, code=4000, data=None):
    return {
        "status": "ERROR",
        "code": code,
        "message": message,
        "data": data or {},
        "timestamp": _now(),
    }


def _unit_tag_is_in_use(tag: str) -> bool:
    """
    A unit tag is 'in use' only when it exists in Tracking Tag AND has an
    active entry in Production Item Tag Map.

    - Fresh tag  → does NOT exist in Tracking Tag          → allowed (will be created on submit)
    - Reuse tag  → exists in Tracking Tag, NO active map   → allowed (was unlinked previously)
    - Active tag → exists in Tracking Tag, HAS active map  → BLOCKED
    """
    tag_id = frappe.db.get_value("Tracking Tag", {"tag_number": tag}, "name")
    if not tag_id:
        return False  # Fresh tag — perfectly fine
    return bool(
        frappe.db.exists(
            "Production Item Tag Map",
            {"tracking_tag": tag_id, "is_active": 1},
        )
    )


def _resolve_unit_tag_status(tag: str) -> str:
    """Returns 'fresh' | 'reuse' | 'active' for a given tag number."""
    tag_id = frappe.db.get_value("Tracking Tag", {"tag_number": tag}, "name")
    if not tag_id:
        return "fresh"
    active_map = frappe.db.exists(
        "Production Item Tag Map",
        {"tracking_tag": tag_id, "is_active": 1},
    )
    return "active" if active_map else "reuse"


def _get_bundle_pi_by_tag(bundle_tag: str) -> dict:
    tag_id = frappe.db.get_value("Tracking Tag", {"tag_number": bundle_tag}, "name")
    if not tag_id:
        raise ValueError(_("Invalid bundle tag"))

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
            "current_operation",
            "current_workstation",
            "physical_cell",
            "production_item_number",
            "tracking_tag",
        ],
        as_dict=True,
    )

    if not pi:
        raise ValueError(_("Invalid or inactive bundle tag"))

    if (pi.quantity or 0) <= 1:
        raise ValueError(_("Unlink / Link allowed only for bundle items"))

    is_main = frappe.db.get_value("Tracking Component", pi.component, "is_main")
    if not is_main:
        raise ValueError(_("Unlink / Link allowed only for MAIN bundle"))

    return pi


# ---------------------------------------------------------------------------
# API 1️⃣ : VALIDATE BUNDLE
# ---------------------------------------------------------------------------

@frappe.whitelist()
def validate_bundle_unlink_link():
    try:
        payload = frappe.local.form_dict or {}

        workstation = payload.get("workstation")
        bundle_tag  = payload.get("bundleTag")

        if not workstation:
            return _error(_("workstation is required"), code=4001)

        if not bundle_tag:
            return _error(_("bundleTag is required"), code=4001)

        bundle_pi = _get_bundle_pi_by_tag(bundle_tag)

        ws_info = get_cell_operator_by_ws(workstation)
        if not ws_info:
            return _error(_("No operation mapped for workstation"), code=4002)

        ws = ws_info[0]

        verdict = SequenceOfOpeationUtil.validate_scan(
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
            return _error(verdict.message, code=4003)

        return _success(
            {
                "bundleTag":             bundle_tag,
                "bundleProductionItem":  bundle_pi["name"],
                "componentId":           bundle_pi["component"],
                "bundleQuantity":        bundle_pi["quantity"],
                "scannedUnitCount":      0,
                "pendingUnitCount":      bundle_pi["quantity"],
                "scanCompleted":         False,
            },
            _("Bundle Tag validated successfully"),
        )

    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "validate_bundle_unlink_link Error")
        error_msg = str(e)
        if "Invalid bundle tag" in error_msg:
            return _error(error_msg, code=4004)
        elif "Invalid or inactive bundle tag" in error_msg:
            return _error(error_msg, code=4005)
        elif "Unlink / Link allowed only" in error_msg:
            return _error(error_msg, code=4006)
        else:
            return _error(error_msg, code=5000)


# ---------------------------------------------------------------------------
# API 2️⃣ : VALIDATE UNIT TAG (BULK)
# ---------------------------------------------------------------------------

@frappe.whitelist()
def validate_unit_unlink_link():
    try:
        payload = frappe.local.form_dict or {}

        unit_tags  = payload.get("unitTags") or []
        bundle_tag = payload.get("bundleTag")

        if not bundle_tag:
            return _error(_("bundleTag is required"), code=4001)

        if not isinstance(unit_tags, list) or not unit_tags:
            return _error(_("unitTags must be a non-empty list"), code=4001)

        bundle_pi         = _get_bundle_pi_by_tag(bundle_tag)
        expected_quantity = bundle_pi.get("quantity", 0)

        validation_results = []
        valid_tags         = []
        invalid_tags       = []
        seen_tags          = set()

        for unit_tag in unit_tags:
            result = {"unitTag": unit_tag, "valid": True, "error": None, "tagStatus": None}

            # ── Empty check ──────────────────────────────────────────────
            if not unit_tag or not str(unit_tag).strip():
                result.update(valid=False, error="Unit tag cannot be empty")
                invalid_tags.append(result)
                validation_results.append(result)
                continue

            unit_tag          = str(unit_tag).strip()
            result["unitTag"] = unit_tag

            # ── Same as bundle tag ───────────────────────────────────────
            if unit_tag == bundle_tag:
                result.update(valid=False, error="Unit tag cannot be same as bundle tag")
                invalid_tags.append(result)
                validation_results.append(result)
                continue

            # ── Duplicate within current scan ────────────────────────────
            if unit_tag in seen_tags:
                result.update(valid=False, error="Duplicate unit tag in current scan")
                invalid_tags.append(result)
                validation_results.append(result)
                continue

            seen_tags.add(unit_tag)

            # ── Core check: is tag currently active on another item? ─────
            #    fresh  → tag doesn't exist yet            → OK
            #    reuse  → tag exists, mapping was unlinked → OK
            #    active → tag is live on another PI        → BLOCKED
            tag_status        = _resolve_unit_tag_status(unit_tag)
            result["tagStatus"] = tag_status

            if tag_status == "active":
                result.update(
                    valid=False,
                    error=f"Unit tag is currently active on another item: {unit_tag}",
                )
                invalid_tags.append(result)
                validation_results.append(result)
                continue

            # ── Valid (fresh or reuse) ───────────────────────────────────
            valid_tags.append(result)
            validation_results.append(result)

        all_valid      = len(invalid_tags) == 0
        scanned_count  = len(valid_tags)
        pending_count  = expected_quantity - scanned_count
        scan_completed = scanned_count == expected_quantity and all_valid

        fresh_count = sum(1 for t in valid_tags if t["tagStatus"] == "fresh")
        reuse_count = sum(1 for t in valid_tags if t["tagStatus"] == "reuse")

        response_data = {
            "bundleTag":            bundle_tag,
            "bundleProductionItem": bundle_pi["name"],
            "componentId":          bundle_pi["component"],
            "bundleQuantity":       expected_quantity,
            "totalScanned":         len(unit_tags),
            "validCount":           len(valid_tags),
            "invalidCount":         len(invalid_tags),
            "scannedUnitCount":     scanned_count,
            "pendingUnitCount":     pending_count,
            "scanCompleted":        scan_completed,
            "allValid":             all_valid,
            "freshTagCount":        fresh_count,
            "reuseTagCount":        reuse_count,
            "validationResults":    validation_results,
            "validTags":            [t["unitTag"] for t in valid_tags],
            "invalidTags":          [{"tag": t["unitTag"], "error": t["error"]} for t in invalid_tags],
        }

        if all_valid:
            message = (
                _("All {0} unit tags validated successfully. Scan completed!").format(expected_quantity)
                if scan_completed
                else _("{0} of {1} unit tags validated. {2} pending.").format(
                    scanned_count, expected_quantity, pending_count
                )
            )
        else:
            message = _(
                "{0} valid, {1} invalid out of {2} unit tags. {3} pending."
            ).format(len(valid_tags), len(invalid_tags), len(unit_tags), pending_count)

        return _success(response_data, message)

    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "validate_unit_unlink_link Error")
        error_msg = str(e)
        if "Invalid bundle tag" in error_msg:
            return _error(error_msg, code=4004)
        elif "Invalid or inactive bundle tag" in error_msg:
            return _error(error_msg, code=4005)
        elif "Unlink / Link allowed only" in error_msg:
            return _error(error_msg, code=4006)
        else:
            return _error(error_msg, code=5000)


# ---------------------------------------------------------------------------
# API 3️⃣ : SUBMIT UNLINK / LINK
# ---------------------------------------------------------------------------

@frappe.whitelist()
def submit_unlink_link():
    try:
        payload = frappe.local.form_dict or {}

        workstation = payload.get("workstation")
        bundle_tag  = payload.get("bundleTag")
        unit_tags   = payload.get("unitTags") or []

        if not workstation:
            return _error(_("workstation is required"), code=4001)

        if not bundle_tag:
            return _error(_("bundleTag is required"), code=4001)

        if not isinstance(unit_tags, list) or not unit_tags:
            return _error(_("unitTags must be a non-empty list"), code=4001)

        # --------------------------------------------------
        # 1️⃣ Resolve bundle tag → Production Item
        # --------------------------------------------------
        bundle_tag_id = frappe.db.get_value(
            "Tracking Tag",
            {"tag_number": bundle_tag},
            "name",
        )
        if not bundle_tag_id:
            return _error(_("Invalid bundle tag"), code=4004)

        bundle_pi_name = frappe.db.get_value(
            "Production Item",
            {"tracking_tag": bundle_tag_id, "tracking_status": "Active"},
            "name",
        )
        if not bundle_pi_name:
            return _error(_("Invalid or inactive bundle tag"), code=4005)

        bundle_pi = frappe.get_doc("Production Item", bundle_pi_name)

        if (bundle_pi.quantity or 0) <= 1:
            return _error(_("Unlink / Link allowed only for bundle items"), code=4006)

        is_main = frappe.db.get_value(
            "Tracking Component",
            bundle_pi.component,
            "is_main",
        )
        if not is_main:
            return _error(_("Unlink / Link allowed only for MAIN bundle"), code=4006)

        if len(unit_tags) != bundle_pi.quantity:
            return _error(
                _("Expected {0} unit tags, got {1}").format(bundle_pi.quantity, len(unit_tags)),
                code=4007,
            )

        # --------------------------------------------------
        # 2️⃣ SOP validation (bundle-level)
        # --------------------------------------------------
        ws_info = get_cell_operator_by_ws(workstation)
        if not ws_info:
            return _error(_("No operation mapped for workstation {0}").format(workstation), code=4002)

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
            return _error(verdict.message, code=4003)

        # --------------------------------------------------
        # 3️⃣ HARD unit-tag validation
        #    Block only tags that are currently active on
        #    another Production Item. Fresh tags (not yet in
        #    Tracking Tag) and previously-unlinked tags (exist
        #    in Tracking Tag but no active PI Tag Map entry)
        #    are both allowed.
        # --------------------------------------------------
        seen = set()
        for utag in unit_tags:
            if utag in seen:
                return _error(_("Duplicate unit tag: {0}").format(utag), code=4008)
            seen.add(utag)

            if _unit_tag_is_in_use(utag):
                return _error(
                    _("Unit tag is currently active on another item: {0}").format(utag),
                    code=4009,
                )

        # --------------------------------------------------
        # 4️⃣ Create CHILD Bundle Configuration
        # --------------------------------------------------
        parent_bc = frappe.get_doc(
            "Tracking Order Bundle Configuration",
            bundle_pi.bundle_configuration,
        )

        child_bc = frappe.get_doc({
            "doctype":                      "Tracking Order Bundle Configuration",
            "bc_name":                      f"{parent_bc.bc_name}-UL-{frappe.generate_hash(length=6)}",
            "parent":                       parent_bc.parent,
            "parenttype":                   parent_bc.parenttype,
            "parentfield":                  parent_bc.parentfield,
            "size":                         parent_bc.size,
            "bundle_quantity":              1,
            "number_of_bundles":            bundle_pi.quantity,
            "production_type":              "Single Unit",
            "source":                       "Unlink Link",
            "work_order":                   parent_bc.work_order,
            "sales_order":                  parent_bc.sales_order,
            "shade":                        parent_bc.shade,
            "parent_bundle_configuration":  parent_bc.name,
            "parent_production_item":       bundle_pi.name,
        })
        child_bc.insert(ignore_permissions=True)

        # --------------------------------------------------
        # 5️⃣ Reserve unit PI numbers (bundle-no-1, 2, 3 …)
        # --------------------------------------------------
        unit_pi_numbers = [
            f"{bundle_pi.production_item_number}-{i}"
            for i in range(1, bundle_pi.quantity + 1)
        ]

        # --------------------------------------------------
        # 6️⃣ Create UNIT items (fresh tag → create Tracking Tag,
        #    reuse tag → fetch existing Tracking Tag)
        # --------------------------------------------------
        created_units = []

        bundle_tag_doc  = frappe.get_doc("Tracking Tag", bundle_tag_id)
        bundle_tag_type = bundle_tag_doc.tag_type

        for idx, unit_tag in enumerate(unit_tags):

            # ── Resolve or create Tracking Tag ──────────────────────────
            existing_tag_id = frappe.db.get_value(
                "Tracking Tag", {"tag_number": unit_tag}, "name"
            )

            if existing_tag_id:
                # Reuse path: tag was previously unlinked — fetch as-is
                unit_tag_doc = frappe.get_doc("Tracking Tag", existing_tag_id)
            else:
                # Fresh path: tag has never been seen before — create it
                unit_tag_doc = frappe.get_doc({
                    "doctype":           "Tracking Tag",
                    "tag_number":        unit_tag,
                    "tag_type":          bundle_tag_type,
                    "status":            "Active",
                    "activation_time":   frappe.utils.now(),
                    "activation_source": "Unlink Link",
                })
                unit_tag_doc.insert(ignore_permissions=True)

            # ── Production Item ──────────────────────────────────────────
            pi_doc = frappe.get_doc({
                "doctype":                "Production Item",
                "production_item_number": unit_pi_numbers[idx],
                "tracking_tag":           unit_tag_doc.name,
                "tracking_order":         bundle_pi.tracking_order,
                "bundle_configuration":   child_bc.name,
                "component":              bundle_pi.component,
                "quantity":               1,
                "size":                   bundle_pi.size,
                "device_id":              bundle_pi.device_id,
                "type":                   bundle_pi.type,
                "status":                 "In Production",
                "tracking_status":        "Active",
                "source":                 "Unlink Link",
                "current_operation":      bundle_pi.current_operation,
                "current_workstation":    bundle_pi.current_workstation,
                "next_operation":         bundle_pi.next_operation,
                "next_workstation":       bundle_pi.next_workstation,
                "physical_cell":          bundle_pi.physical_cell,
            })
            pi_doc.insert(ignore_permissions=True)

            # ── PI Tag Map ───────────────────────────────────────────────
            frappe.get_doc({
                "doctype":          "Production Item Tag Map",
                "production_item":  pi_doc.name,
                "tracking_tag":     unit_tag_doc.name,
                "is_active":        1,
                "linked_on":        frappe.utils.now_datetime(),
                "activated_source": "Unlink Link",
            }).insert(ignore_permissions=True)

            # ── Switch Log ───────────────────────────────────────────────
            frappe.get_doc({
                "doctype":               "Switch Log",
                "switch_type":           "Bundle to Single Unit",
                "switched_on":           frappe.utils.now_datetime(),
                "switched_by":           frappe.session.user,
                "from_production_items": [{"production_item": bundle_pi.name}],
                "to_production_items":   [{"production_item": pi_doc.name}],
            }).insert(ignore_permissions=True)

            # ── Item Scan Log (OP Unlink Link) ───────────────────────────
            frappe.get_doc({
                "doctype":         "Item Scan Log",
                "production_item": pi_doc.name,
                "tracking_tag":    unit_tag_doc.name,
                "operation":       ws_info["operation_name"],
                "workstation":     workstation,
                "physical_cell":   ws_info["cell_id"],
                "status":          "Unlink Link",
                "log_status":      "Completed",
                "log_type":        "Auto",
                "quantity":        1,
                "scan_time":       frappe.utils.now_datetime(),
                "logged_time":     frappe.utils.now_datetime(),
                "scanned_by":      frappe.session.user,
            }).insert(ignore_permissions=True)

            created_units.append({
                "production_item":        pi_doc.name,
                "production_item_number": pi_doc.production_item_number,
                "tag":                    unit_tag,
                "tag_status":             "reuse" if existing_tag_id else "fresh",
            })

        # --------------------------------------------------
        # 7️⃣ Bundle Scan Log at OP Unlink Link
        # --------------------------------------------------
        frappe.get_doc({
            "doctype":         "Item Scan Log",
            "production_item": bundle_pi.name,
            "tracking_tag":    bundle_pi.tracking_tag,
            "operation":       ws_info["operation_name"],
            "workstation":     workstation,
            "physical_cell":   ws_info["cell_id"],
            "status":          "Unlink Link",
            "log_status":      "Completed",
            "log_type":        "Auto",
            "quantity":        bundle_pi.quantity,
            "scan_time":       frappe.utils.now_datetime(),
            "logged_time":     frappe.utils.now_datetime(),
            "scanned_by":      frappe.session.user,
        }).insert(ignore_permissions=True)

        # --------------------------------------------------
        # 8️⃣ Deactivate bundle tag mapping
        # --------------------------------------------------
        frappe.db.set_value(
            "Production Item Tag Map",
            {
                "production_item": bundle_pi.name,
                "tracking_tag":    bundle_pi.tracking_tag,
                "is_active":       1,
            },
            {
                "is_active":          0,
                "deactivated_source": "Unlink Link",
            },
            update_modified=False,
        )

        # --------------------------------------------------
        # 9️⃣ Mark bundle as scrapped
        # --------------------------------------------------
        frappe.db.set_value(
            "Production Item",
            bundle_pi.name,
            {
                "status":          "Unlink Link Scrap",
                "tracking_status": "Completed",
                "unlinked_source": "Unlink Link",
            },
            update_modified=False,
        )

        # --------------------------------------------------
        # 🔟 RESPONSE
        # --------------------------------------------------
        return _success(
            {
                "bundleProductionItem": bundle_pi.name,
                "bundleQuantity":       bundle_pi.quantity,
                "unitItems":            created_units,
            },
            _("Unlink / Link completed successfully"),
        )

    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "submit_unlink_link Error")
        return _error(str(e), code=5000)


# ---------------------------------------------------------------------------
# API 4️⃣ : CANCEL UNLINK / LINK
# ---------------------------------------------------------------------------

@frappe.whitelist()
def cancel_unlink_link():
    try:
        payload = frappe.local.form_dict or {}
        data    = payload.get("data") or payload

        bundle_pi  = data.get("bundleProductionItem")
        unit_items = data.get("unitItems") or []

        if not bundle_pi:
            return _error(_("bundleProductionItem is required"), code=4001)

        frappe.db.begin()
        try:
            for u in unit_items:
                if u.get("production_item"):
                    frappe.delete_doc(
                        "Production Item",
                        u["production_item"],
                        ignore_permissions=True,
                        force=True,
                    )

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

        except Exception as inner_e:
            frappe.db.rollback()
            raise inner_e

    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "cancel_unlink_link Error")
        return _error(str(e), code=5000)