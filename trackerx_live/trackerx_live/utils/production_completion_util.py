# trackerx_live/trackerx_live/utils/production_completion_util.py

from __future__ import annotations

from typing import Optional, Dict, Any
import frappe
from frappe import _
from frappe.utils import now_datetime

# Reuse the same CKP + normalization logic as SOP
from trackerx_live.trackerx_live.utils.sequence_of_operation import (
    SequenceOfOpeationUtil,
    _norm,
)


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


def _get_final_inhouse_op_from_work_order(wo_name: str, outsourced_ops: set[str]) -> Optional[str]:
    """
    Return the final *in-house* operation for a Work Order route, using Operation Map rows
    where parent = Work Order.name.

    - The FINAL operation is the one that appears in next_operation but NOT as operation itself.
    - This represents the terminal node in the operation flow.
    - Ignore any operation whose normalized name is in outsourced_ops.
    - If multiple finals, pick the one with the highest associated sequence_no.
    """
    if not wo_name:
        return None

    rows = frappe.get_all(
        "Operation Map",
        filters={"parent": wo_name, "parenttype": "Work Order"},
        fields=["operation", "next_operation", "sequence_no"],
        order_by="sequence_no asc",
    )
    if not rows:
        return None

    # Collect all operations that have their own row (operation field)
    all_ops = set()
    # Collect all operations referenced as next_operation
    all_next_ops = set()
    # Map next_operation to its parent row's sequence_no
    seq_map: Dict[str, Optional[int]] = {}
    
    for r in rows:
        op = r.get("operation")
        nx = r.get("next_operation")
        seq_no = r.get("sequence_no")
        
        if op and _norm(op) not in outsourced_ops:
            all_ops.add(op)
        
        if nx and _norm(nx) not in outsourced_ops:
            all_next_ops.add(nx)
            # Associate the next_operation with its parent row's sequence
            if nx not in seq_map or seq_map[nx] is None or (seq_no is not None and seq_no > seq_map[nx]):
                seq_map[nx] = seq_no

    # Final operations = appear in next_operation but NOT as operation
    # These are true terminal nodes
    finals = list(all_next_ops - all_ops)
    
    if not finals:
        return None

    # Sort by sequence_no (highest wins), with None values going first
    finals.sort(key=lambda x: (seq_map.get(x) is None, seq_map.get(x, -1), _norm(x) or x))
    return finals[-1]


def check_and_unlink_if_final_operation(production_item_doc) -> None:
    """
    Deactivate active tag mappings for this PI on final in-house op and set PI tracking_status
    to Unlinked (without clearing tracking_tag). Uses direct DB updates.

    Applies only when:
      - TrackerX Live Settings.auto_unlink_at_final_operation == True
      - Tracking Tag.tag_type is one of: NFC, RFID (case-insensitive)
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
    Decide completion based on the configured Operation Map source:

      - If TrackerX Live Settings.op_map_source == "Cut Kit Plan":
          * use CKP Operation Map (per-component, outsourced-aware) via Cut Kit Plan.
      - If op_map_source == "Work Order":
          * use Work Order's Operation Map (parent = Work Order) and outsourced ops
            attached to that Work Order (Cut Kit Operations with production_type='Outsourced').

    In both cases, we treat the **final in-house** op as the true terminal step
    (outsourced steps are excluded). When the current scan's operation equals the
    final in-house op:

      * mark Production Item 'Completed' (idempotent),
      * auto-unlink tag if setting enabled,
      * if all items completed → mark Tracking Order 'Completed'.
    """
    try:
        if not current_operation:
            return

        # Allow caller to pass name or doc
        if isinstance(production_item_doc, str):
            production_item_doc = frappe.get_doc("Production Item", production_item_doc)

        # Already closed? Nothing to do.
        if _norm(getattr(production_item_doc, "status", "")) in {"completed", "cancelled"}:
            return

        if not getattr(production_item_doc, "tracking_order", None):
            return

        tracking_order = frappe.get_doc("Tracking Order", production_item_doc.tracking_order)

        settings = frappe.get_single("TrackerX Live Settings")
        auto_unlink = bool(getattr(settings, "auto_unlink_at_final_operation", False))
        op_map_source = (getattr(settings, "op_map_source", None) or "Cut Kit Plan").strip()

        # --------------------------------------------------
        # Resolve final in-house operation based on source
        # --------------------------------------------------
        final_inhouse_op: Optional[str] = None

        if op_map_source == "Work Order":
            # Work Order–Operation Map scenario (no CKP required)
            wo_name = SequenceOfOpeationUtil._wo_name_for_pi(
                production_item_doc.name,
                production_item_doc.production_item_number,
            )
            if not wo_name:
                frappe.log_error(
                    f"No Work Order found (SOP-style) for Production Item "
                    f"{production_item_doc.name}/{production_item_doc.production_item_number}",
                    "check_and_complete_production_item",
                )
                return

            # Outsourced ops tied to this Work Order
            outsourced_ops: set[str] = SequenceOfOpeationUtil._outsourced_ops_for_ckp(wo_name)

            final_inhouse_op = _get_final_inhouse_op_from_work_order(
                wo_name=wo_name,
                outsourced_ops=outsourced_ops,
            )
            if not final_inhouse_op:
                frappe.log_error(
                    f"Could not resolve final in-house operation from Work Order {wo_name}",
                    "check_and_complete_production_item",
                )
                return

        else:
            # Default / legacy path: CKP-based scenario
            ckp_name = SequenceOfOpeationUtil._ckp_name_for_pi(
                production_item_doc.name,
                production_item_doc.production_item_number,
            )
            if not ckp_name:
                frappe.log_error(
                    f"No CKP found (SOP-style) for Production Item "
                    f"{production_item_doc.name}/{production_item_doc.production_item_number}",
                    "check_and_complete_production_item",
                )
                return

            ckp_doc = frappe.get_doc("Cut Kit Plan", ckp_name)

            # Resolve outsourced CKP ops (normalized) using the same helper as SOP
            outsourced_ops: set[str] = SequenceOfOpeationUtil._outsourced_ops_for_ckp(ckp_name)

            # Determine final in-house operation (component docname only)
            final_inhouse_op = _get_final_inhouse_op_from_ckp(
                ckp_doc,
                component_id=production_item_doc.component,
                outsourced_ops=outsourced_ops,
            )
            if not final_inhouse_op:
                frappe.log_error(
                    f"Could not resolve final in-house operation from CKP {ckp_name} "
                    f"(component docname: {production_item_doc.component})",
                    "check_and_complete_production_item",
                )
                return

        # --------------------------------------------------
        # 4) Only proceed if we're at the (in-house) final
        # --------------------------------------------------
        if _norm(current_operation) != _norm(final_inhouse_op):
            return

        # 5) Mark Production Item Completed (idempotent)
        if (production_item_doc.status or "").strip() != "Completed":
            now_ts = now_datetime()
            production_item_doc.db_set("status", "Completed", update_modified=False)
            # Best-effort completed_on; ignore if field does not exist
            try:
                production_item_doc.db_set("completed_on", now_ts, update_modified=False)
            except Exception:
                pass

        # 6) Auto-unlink if enabled
        if auto_unlink:
            check_and_unlink_if_final_operation(production_item_doc=production_item_doc)

        # 7) If all items complete, close the Tracking Order (direct DB update)
        res = frappe.db.get_all(
            "Production Item",
            filters={"tracking_order": production_item_doc.tracking_order, "status": "Completed"},
            fields=["sum(quantity) as total"],
        )
        completed_qty = (res[0].get("total") or 0) if res else 0

        if (
            completed_qty >= (tracking_order.quantity or 0)
            and (tracking_order.order_status or "").strip() != "Completed"
        ):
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