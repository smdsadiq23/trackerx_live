# trackerx_live/trackerx_live/utils/production_completion_util.py

from __future__ import annotations

from typing import Optional, List, Dict, Any
import frappe
from frappe import _


def _norm(s: Optional[str]) -> Optional[str]:
    return s.strip().lower() if isinstance(s, str) else None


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


def _get_final_inhouse_op_from_ckp(ckp_doc, component_id: str, outsourced_ops: set[str]) -> Optional[str]:
    """
    Return the final *in-house* operation for a component from the CKP, using ONLY the component docname.
    - If CKP.last_operation is set and NOT outsourced -> use it.
    - Else, compute sink op (op never referenced as next_operation) from table_operation_map
      filtered by (component == component_id) OR blank component rows, while IGNORING outsourced ops.
    - If multiple candidates, prefer the one with highest sequence_no (defined > None).
    """
    last_op = getattr(ckp_doc, "last_operation", None)
    if last_op and _norm(last_op) not in outsourced_ops:
        return last_op

    rows = (ckp_doc.get("table_operation_map") or [])

    # Only accept exact component docname or blank component rows
    filt_rows = [r for r in rows if (r.get("component") == component_id) or not r.get("component")]
    if not filt_rows:
        return None

    ops, next_ops = set(), set()
    seq_map: Dict[str, Optional[int]] = {}
    for r in filt_rows:
        op = r.get("operation")
        nx = r.get("next_operation")
        if op:
            seq_map[op] = r.get("sequence_no")
            if _norm(op) not in outsourced_ops:
                ops.add(op)
        if nx and _norm(nx) not in outsourced_ops:
            next_ops.add(nx)

    finals = list(ops - next_ops)
    if not finals:
        return None

    # Prefer highest sequence_no; defined sequences outrank None
    finals.sort(key=lambda x: (seq_map.get(x) is None, seq_map.get(x, -1), _norm(x) or x))
    return finals[-1]


def check_and_unlink_if_final_operation(production_item_doc) -> None:
    """
    Deactivate active tag mappings for this PI on final in-house op and set PI tracking_status
    to Unlinked (without clearing tracking_tag). Uses direct DB updates.

    Applies only when:
      - TrackerX Live Settings.auto_unlink_at_final_operation == True
      - Tracking Tag.tag_type is one of: NFC, RFID, BARCODE (case-insensitive)

    On success: no logs. On failure: error is logged and re-raised.
    """
    tracking_tag_name = getattr(production_item_doc, "tracking_tag", None)
    if not tracking_tag_name:
        return

    try:
        settings = frappe.get_single("TrackerX Live Settings")
        auto_unlink = bool(getattr(settings, "auto_unlink_at_final_operation", False))
        if not auto_unlink:
            return

        # Whitelist tag types
        tag_type = (frappe.db.get_value("Tracking Tag", tracking_tag_name, "tag_type") or "").strip().upper()
        if tag_type not in {"NFC", "RFID"}:
            return

        # Deactivate all active mappings for this PI + current tag
        pitm_records = frappe.get_all(
            "Production Item Tag Map",
            filters={
                "production_item": production_item_doc.name,
                "tracking_tag": tracking_tag_name,
                "is_active": 1,
            },
            fields=["name"],
        )

        for rec in pitm_records:
            frappe.db.set_value(
                "Production Item Tag Map",
                rec["name"],
                {"is_active": 0, "deactivated_source": "Final Operation"},
                update_modified=False,
            )

        frappe.db.commit()

        # Mark PI as Unlinked (do NOT clear production_item.tracking_tag)
        production_item_doc.db_set("tracking_status", "Unlinked", update_modified=False)
        production_item_doc.db_set("unlinked_source", "Final Process", update_modified=False)

    except Exception:
        frappe.log_error(frappe.get_traceback(), "check_and_unlink_if_final_operation failed")
        raise


def check_and_complete_production_item(production_item_doc, current_operation: Optional[str]) -> None:
    """
    Decide completion by CKP Operation Map, but treat the **final in-house** op
    as the true terminal step (outsourced tail steps are excluded).
      - If current_operation == final_inhouse_op:
          * mark Production Item 'Completed' (idempotent),
          * auto-unlink tag if setting enabled,
          * if all items completed → mark Tracking Order 'Completed'.
    """
    try:
        if not current_operation:
            return

        # Tracking Order (for closing later)
        tracking_order = frappe.get_doc("Tracking Order", production_item_doc.tracking_order)

        settings = frappe.get_single("TrackerX Live Settings")
        auto_unlink = bool(getattr(settings, "auto_unlink_at_final_operation", False))

        # 1) CKP for this PI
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

        # 2) Resolve outsourced CKP ops
        outsourced_ops: set[str] = set()
        try:
            rows = frappe.get_all(
                "Cut Kit Operations",
                filters={"parent": ckp_name, "production_type": "Outsourced"},
                fields=["operation"],
            )
            outsourced_ops = {_norm(r["operation"]) for r in rows if r.get("operation")}
        except Exception:
            # Silently ignore; treat as none outsourced if table not accessible
            pass

        # 3) Determine final in-house operation (component docname only)
        final_inhouse_op = _get_final_inhouse_op_from_ckp(
            ckp_doc,
            component_id=production_item_doc.component,
            outsourced_ops=outsourced_ops,
        )
        if not final_inhouse_op:
            frappe.log_error(
                f"Could not resolve final in-house operation from CKP {ckp_name} (component docname: {production_item_doc.component})",
                "check_and_complete_production_item"
            )
            return

        # 4) Only proceed if we're at the (in-house) final
        if _norm(current_operation) != _norm(final_inhouse_op):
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

        frappe.db.commit()

    except Exception:
        frappe.log_error(frappe.get_traceback(), "Error in check_and_complete_production_item")
        raise
