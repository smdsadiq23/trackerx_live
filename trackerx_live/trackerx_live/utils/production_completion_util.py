import frappe
from typing import Optional


def _get_ckp_name_for_production_item(pi_name: str, pi_number: str) -> Optional[str]:
    """Resolve the CKP a Production Item came from (by id, then by number)."""
    rows = frappe.db.sql("""
        SELECT ckpbd.parent AS ckp_name
        FROM `tabCut Kit Plan Bundle Details` ckpbd
        WHERE ckpbd.production_item_id = %(pi)s
        LIMIT 1
    """, {"pi": pi_name}, as_dict=True)
    if rows:
        return rows[0]["ckp_name"]

    rows = frappe.db.sql("""
        SELECT ckpbd.parent AS ckp_name
        FROM `tabCut Kit Plan Bundle Details` ckpbd
        WHERE ckpbd.production_item_number = %(pi_no)s
        LIMIT 1
    """, {"pi_no": pi_number}, as_dict=True)
    return rows[0]["ckp_name"] if rows else None


def _get_final_op_from_ckp(ckp_doc, component_name: str) -> Optional[str]:
    """
    Final op for component:
      1) Prefer Cut Kit Plan.last_operation if present.
      2) Else compute sink op (op never referenced as next_operation) within rows
         filtered to the component (or blank component).
    """
    last_op = getattr(ckp_doc, "last_operation", None)
    if last_op:
        return last_op

    rows = [
        r for r in (ckp_doc.get("table_operation_map") or [])
        if (r.get("component") == component_name or not r.get("component"))
    ]
    if not rows:
        return None

    ops, next_ops = set(), set()
    for r in rows:
        if r.get("operation"):
            ops.add(r["operation"])
        if r.get("next_operation"):
            next_ops.add(r["next_operation"])

    finals = list(ops - next_ops)
    return finals[0] if finals else None


def check_and_unlink_if_final_operation(production_item_doc) -> None:
    """
    Deactivate active tag mappings for this PI on final op and set PI tracking_status
    to Unlinked (without clearing tracking_tag). Uses direct DB updates.
    """
    tracking_tag_name = getattr(production_item_doc, "tracking_tag", None)
    if not tracking_tag_name:
        return

    tag = frappe.get_doc("Tracking Tag", tracking_tag_name)
    settings = frappe.get_single("TrackerX Live Settings")

    tag_type = (tag.tag_type or "").strip().upper()
    auto_unlink = bool(getattr(settings, "auto_unlink_at_final_operation", False))

    if auto_unlink and tag_type in {"NFC", "RFID"}:
        pitm_records = frappe.get_all(
            "Production Item Tag Map",
            filters={
                "production_item": production_item_doc.name,
                "tracking_tag": tracking_tag_name,
                "is_active": 1,
            },
            fields=["name"],
        )
        # Deactivate mappings via direct DB write (skip hooks/validations)
        for rec in pitm_records:
            frappe.db.set_value(
                "Production Item Tag Map",
                rec["name"],
                {
                    "is_active": 0,
                    "deactivated_source": "Final Operation",
                },
                update_modified=False,
            )

        # Optional: if you absolutely must guarantee persistence mid-request
        frappe.db.commit()

        # Update PI flags via db_set (fast path, no hooks)
        production_item_doc.db_set("tracking_status", "Unlinked", update_modified=False)
        production_item_doc.db_set("unlinked_source", "Final Process", update_modified=False)
        # IMPORTANT: do NOT clear production_item_doc.tracking_tag


def check_and_complete_production_item(production_item_doc, current_operation: Optional[str]) -> None:
    """
    Decide completion by CKP Operation Map. If current_operation is final:
      - mark Production Item 'Completed' (idempotent),
      - auto-unlink tag if setting enabled,
      - if all items completed → mark Tracking Order 'Completed'.
    Uses direct DB updates to avoid save() being undone by hooks.
    """
    try:
        if not current_operation:
            return

        # Preload for later
        tracking_order = frappe.get_doc("Tracking Order", production_item_doc.tracking_order)

        settings = frappe.get_single("TrackerX Live Settings")
        auto_unlink = bool(getattr(settings, "auto_unlink_at_final_operation", False))

        # 1) Find CKP for this PI
        ckp_name = _get_ckp_name_for_production_item(
            production_item_doc.name, production_item_doc.production_item_number
        )
        if not ckp_name:
            frappe.log_error(
                f"No CKP found for Production Item {production_item_doc.name}/{production_item_doc.production_item_number}",
                "check_and_complete_production_item"
            )
            return

        ckp_doc = frappe.get_doc("Cut Kit Plan", ckp_name)

        # 2) Resolve component name (PI.component may be a Tracking Component docname)
        try:
            comp_name = frappe.db.get_value("Tracking Component", production_item_doc.component, "component_name") \
                        or production_item_doc.component
        except Exception:
            comp_name = production_item_doc.component

        # 3) Determine final operation
        final_op = _get_final_op_from_ckp(ckp_doc, comp_name)
        if not final_op:
            frappe.log_error(
                f"Could not resolve final operation from CKP {ckp_name} for component {comp_name}",
                "check_and_complete_production_item"
            )
            return

        # 4) Only proceed if we're at the final operation
        if current_operation != final_op:
            return

        # 5) Mark Production Item Completed (idempotent) using db_set
        if (production_item_doc.status or "").strip() != "Completed":
            production_item_doc.db_set("status", "Completed", update_modified=False)

        # 6) Auto-unlink if enabled
        if auto_unlink:
            check_and_unlink_if_final_operation(production_item_doc=production_item_doc)

        # 7) If all items complete, close the Tracking Order (direct DB update)
        res = frappe.db.get_all(
            "Production Item",
            filters={"tracking_order": production_item_doc.tracking_order, "status": "Completed"},
            fields=["sum(quantity) as total"]
        )
        completed_qty = (res[0].get("total") or 0) if res else 0
        if completed_qty >= (tracking_order.quantity or 0) and (tracking_order.order_status or "").strip() != "Completed":
            frappe.db.set_value(
                "Tracking Order",
                tracking_order.name,
                {"order_status": "Completed"},
                update_modified=False,
            )

        # Optional: if you absolutely must guarantee persistence mid-request
        frappe.db.commit()

    except Exception:
        frappe.log_error(frappe.get_traceback(), "Error in check_and_complete_production_item")
        raise
