# trackerx_live/trackerx_live/api/activation.py

import json
import frappe
from frappe import _
from frappe.exceptions import ValidationError
from frappe.utils import now_datetime
from frappe.model.naming import make_autoname  # <-- added

from trackerx_live.trackerx_live.utils.cell_operator_ws_util import (
    get_cell_operator_by_ws,
    validate_workstation_for_supported_operation,
)

# ------------------------------
# Helpers
# ------------------------------

def _generate_unique_pi_number(tracking_order: str) -> str:
    """
    Generate a unique production_item_number for this tracking_order.

    Uses Frappe's make_autoname (race-safe via tabSeries) but ALSO
    checks tabProduction Item to avoid reusing any historical numbers
    that were created before we switched to series-based logic.
    """
    while True:
        candidate = make_autoname(f"{tracking_order}-.####")
        exists = frappe.db.exists(
            "Production Item",
            {
                "tracking_order": tracking_order,
                "production_item_number": candidate,
            },
        )
        if not exists:
            return candidate
        # if it exists, loop again and get the next series value


def _next_production_item_number(tracking_order: str) -> str:
    """
    Backwards-compatible wrapper (if used anywhere else).
    """
    return _generate_unique_pi_number(tracking_order)


def _reserve_pi_numbers(tracking_order: str, count: int) -> list[str]:
    """
    Reserve 'count' UNIQUE production item numbers up-front (race-safe)
    so that multiple items in one request cannot collide with each other
    OR with any pre-existing historical records.
    """
    count = int(count or 0)
    reserved: list[str] = []

    for _ in range(count):
        reserved.append(_generate_unique_pi_number(tracking_order))

    return reserved


def _resolve_next_operation(tracking_order_doc, current_operation: str, component_id: str | None) -> str:
    """
    Find next_operation from TO.operation_map by matching the current_operation.
    Prefer rows that match this component; fall back to rows without component.
    If not found, return current_operation (self-loop).
    """
    rows = list(tracking_order_doc.get("operation_map") or [])
    if not rows:
        return current_operation

    # First try component-specific rows
    for r in rows:
        if (getattr(r, "component", None) == component_id) and getattr(r, "operation", None) == current_operation:
            return r.get("next_operation") or current_operation

    # Then try generic rows
    for r in rows:
        if (not getattr(r, "component", None)) and getattr(r, "operation", None) == current_operation:
            return r.get("next_operation") or current_operation

    return current_operation


def _ensure_tag(tag_number: str, tag_type: str) -> str:
    """
    Find or create a Tracking Tag and return its name.
    """
    name = frappe.db.get_value("Tracking Tag", {"tag_number": tag_number}, "name")
    if name:
        return name

    try:
        doc = frappe.get_doc({
            "doctype": "Tracking Tag",
            "tag_number": tag_number,
            "tag_type": tag_type or "RFID",
            "activation_time": now_datetime(),
            "status": "Active",
        })
        doc.insert(ignore_permissions=True)
        return doc.name
    except frappe.DuplicateEntryError:
        frappe.db.rollback()
        return frappe.db.get_value("Tracking Tag", {"tag_number": tag_number}, "name")


# ------------------------------
# Main API
# ------------------------------

@frappe.whitelist()
def create_production_item(
    tracking_order: str,
    component_name: str,
    tracking_tags,                 # JSON list or CSV or single string
    device_id: str,
    bundle_configuration: str,
    current_workstation: str,
    tag_type: str = "RFID",
):
    """
    Activates Production Items for the given bundle_configuration & tags.
    Creates:
      - Production Item (Component/Unit decided by bundle_row.production_type)
      - Production Item Tag Map
      - Initial Item Scan Log (Activated)
    """
    try:
        # ---------------------------
        # Normalize tags → list[str]
        if isinstance(tracking_tags, str):
            try:
                tracking_tags = json.loads(tracking_tags)
            except Exception:
                # fallback: split by comma or single
                tracking_tags = [t.strip() for t in tracking_tags.split(",")] if "," in tracking_tags else [tracking_tags]

        if not isinstance(tracking_tags, list) or not tracking_tags:
            frappe.throw(_("Invalid tags input"), ValidationError)

        # ---------------------------
        # Validate TO and BC
        if not bundle_configuration:
            frappe.throw(_("Bundle configuration is required"), ValidationError)

        to_doc = frappe.get_doc("Tracking Order", tracking_order)

        # Locate the selected bundle row by *its row name* (the child docname)
        bundle_row = None
        for row in to_doc.component_bundle_configurations:
            if str(row.name) == str(bundle_configuration):
                bundle_row = row.as_dict()
                break
        if not bundle_row:
            frappe.throw(_("Invalid bundle configuration"), ValidationError)

        # Component lookup by component_name
        component_id = None
        for row in to_doc.tracking_components:
            if row.component_name == component_name:
                component_id = row.name
                break
        if not component_id:
            frappe.throw(_("Component not found in Tracking Order"), ValidationError)

        if bundle_row.get("component") and bundle_row["component"] != component_id:
            frappe.throw(_("Selected bundle configuration is not linked to this component"), ValidationError)

        # ---------------------------
        # Activation cap (strict)
        already_activated = frappe.db.count(
            "Production Item",
            {"tracking_order": tracking_order, "bundle_configuration": bundle_configuration}
        )
        cap = int(bundle_row.get("number_of_bundles") or 0)
        if already_activated >= cap:
            frappe.throw(_("Bundle activation limit reached for this configuration"), ValidationError)
        if already_activated + len(tracking_tags) > cap:
            remaining = max(0, cap - already_activated)
            frappe.throw(
                _(f"You can activate only {remaining} more item(s) for this bundle (limit: {cap})."),
                ValidationError
            )

        # ---------------------------
        # Size
        if bundle_row.get("production_type") == "Bundle":
            size = bundle_row.get("size")
        else:  # Single Unit
            size = getattr(to_doc, "single_unit_size", None)
        if not size:
            frappe.throw(_("Size is not defined for this activation"), ValidationError)

        # ---------------------------
        # Derive current op / physical cell from workstation
        ws_info_list = get_cell_operator_by_ws(current_workstation)
        if not ws_info_list:
            frappe.throw(_(f"No operation/cell mapped for workstation {current_workstation}"), ValidationError)

        ws_info = ws_info_list[0]
        current_operation = ws_info["operation_name"]
        physical_cell = ws_info["cell_id"]

        validate_workstation_for_supported_operation(
            workstation=current_workstation,
            operation=current_operation,
            api_source="Activation"
        )

        # next_operation from TO.route (component-specific if available)
        next_operation = _resolve_next_operation(to_doc, current_operation, component_id)

        # ---------------------------
        # Determine item_type from *production_type* (not component count)
        prod_type = (bundle_row.get("production_type") or "").strip()
        item_type = "Component" if prod_type == "Bundle" else "Unit"

        # ---------------------------
        # Pre-validate tags: uniqueness/mapping
        tag_ids = []
        for tag_number in tracking_tags:
            tag_id = _ensure_tag(tag_number, tag_type)

            # Active mapping?
            active_map = frappe.get_all(
                "Production Item Tag Map",
                filters={"tracking_tag": tag_id, "is_active": 1},
                fields=["name", "production_item"],
                limit=1,
            )
            if active_map:
                frappe.throw(_(f"Tag {tag_number} is already mapped to another item"), ValidationError)

            # Legacy direct-link check (defensive)
            existing_pi = frappe.get_all(
                "Production Item",
                filters={"tracking_tag": tag_id, "tracking_status": "Active"},
                fields=["name"],
                limit=1,
            )
            if existing_pi:
                frappe.throw(_(f"Tag {tag_number} is already linked to a Production Item"), ValidationError)

            tag_ids.append(tag_id)

        # ---------------------------
        # Reserve numbers up-front (duplication-safe)
        reserved_numbers = _reserve_pi_numbers(tracking_order, len(tag_ids))

        # ---------------------------
        # Create Production Items (one per tag)
        created_items = []
        created_scan_logs = []

        for idx, tag_id in enumerate(tag_ids):
            production_item_number = reserved_numbers[idx]

            pi = frappe.get_doc({
                "doctype": "Production Item",
                "production_item_number": production_item_number,
                "tracking_order": tracking_order,
                "bundle_configuration": bundle_configuration,     # store child row name
                "component": component_id,
                "device_id": device_id,
                "size": size,
                "quantity": (bundle_row.get("bundle_quantity") or 1),
                "status": "Activated",
                "current_operation": current_operation,
                "next_operation": next_operation,
                "current_workstation": current_workstation,
                "next_workstation": current_workstation,
                "physical_cell": physical_cell,
                "tracking_tag": tag_id,
                "source": "Activation",
                "tracking_status": "Active",
                "unlinked_source": None,
                "type": item_type,   # Component / Unit
            })
            pi.insert(ignore_permissions=True)

            # -----------------------------------------------------------------------
            # Race-condition guard: re-check cap AFTER insert within same transaction.
            # If another concurrent request also slipped past the pre-check, the total
            # count will now exceed the cap — rollback this entire request.
            # -----------------------------------------------------------------------
            current_total = frappe.db.count(
                "Production Item",
                {"tracking_order": tracking_order, "bundle_configuration": bundle_configuration}
            )
            if current_total > cap:
                frappe.throw(
                    _("Bundle activation limit reached due to a concurrent activation. Please try again."),
                    ValidationError
                )

            created_items.append(pi.name)

            # Tag Map
            tag_map = frappe.get_doc({
                "doctype": "Production Item Tag Map",
                "production_item": pi.name,
                "tracking_tag": tag_id,
                "linked_on": now_datetime(),
                "is_active": 1,
                "activated_source": "App",
            })
            tag_map.insert(ignore_permissions=True)

            # -----------------------------------------------------------------------
            # Race-condition guard: check for duplicate tag maps AFTER insert.
            # If two requests raced past the pre-check with the same tag, both will
            # have inserted — detect and reject the duplicate.
            # -----------------------------------------------------------------------
            duplicate_maps = frappe.db.count(
                "Production Item Tag Map",
                {"tracking_tag": tag_id, "is_active": 1}
            )
            if duplicate_maps > 1:
                frappe.throw(
                    _(f"Tag {tracking_tags[idx]} was activated concurrently by another request. Please try again."),
                    ValidationError
                )            

            # Initial Scan Log (Activated)
            slog = frappe.get_doc({
                "doctype": "Item Scan Log",
                "production_item": pi.name,
                "workstation": current_workstation,
                "operation": current_operation,
                "physical_cell": physical_cell,
                "scanned_by": frappe.session.user,
                "scan_time": now_datetime(),
                "logged_time": now_datetime(),
                "status": "Activated",
                "log_status": "Completed",
                "log_type": "User Scanned",
                "production_item_type": item_type,   # mirror PI.type for dashboards
            })
            slog.insert(ignore_permissions=True)
            created_scan_logs.append(slog.name)
            
            # Updating Prodcution Item.last_scan_log
            frappe.db.set_value("Production Item", pi.name, "last_scan_log", slog.name, update_modified=False)

        # ---------------------------
        # Post-activation status updates
        _update_activation_status(
            tracking_order=tracking_order,
            bundle_configuration=bundle_configuration,
            already_activated=already_activated,
            newly_activated=len(tag_ids),
        )

        # Return updated bundle info (if you rely on this elsewhere)
        from trackerx_live.trackerx_live.api.bundle_configuration_info import get_bundle_configuration_info
        bundle_info = get_bundle_configuration_info(tracking_order, component_name)

        frappe.db.commit()
        return {
            "status": "success",
            "message": _("Production items created"),
            "production_items": created_items,
            "scan_logs": created_scan_logs,
            "bundle_info": bundle_info,
        }

    except frappe.ValidationError as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "create_production_item() error")
        frappe.local.response.http_status_code = 400
        return {"status": "error", "message": str(e)}
    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "create_production_item() error")
        frappe.local.response.http_status_code = 500
        return {"status": "error", "message": str(e)}


def _update_activation_status(tracking_order: str, bundle_configuration: str, already_activated: int, newly_activated: int):
    """
    Mark the child bundle row 'Completed' once its count reaches the cap,
    and set the parent Tracking Order.activation_status to Completed if all rows are done.
    """
    cap = frappe.db.get_value(
        "Tracking Order Bundle Configuration", bundle_configuration, "number_of_bundles"
    ) or 0
    if (already_activated + newly_activated) >= int(cap):
        frappe.db.set_value(
            "Tracking Order Bundle Configuration", bundle_configuration, "activation_status", "Completed"
        )

    # If ALL component bundle rows are Completed -> TO Completed
    total_rows = frappe.db.count(
        "Tracking Order Bundle Configuration",
        {"parent": tracking_order, "parenttype": "Tracking Order", "parentfield": "component_bundle_configurations"},
    )
    completed_rows = frappe.db.count(
        "Tracking Order Bundle Configuration",
        {
            "parent": tracking_order,
            "parenttype": "Tracking Order",
            "parentfield": "component_bundle_configurations",
            "activation_status": "Completed",
        },
    )
    if total_rows and total_rows == completed_rows:
        frappe.db.set_value("Tracking Order", tracking_order, "activation_status", "Completed")
