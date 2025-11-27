# trackerx_live/trackerx_live/utils/skip_adjust_util.py

from __future__ import annotations

from typing import List, Dict, Any, Optional

import frappe
from frappe.utils import now_datetime

from trackerx_live.trackerx_live.utils.sequence_of_operation import (
    SequenceOfOpeationUtil,
    _norm,               # reuse normalizer
    _is_activation_like  # activation checker
)


def _op_status_for_operation(op_name: str) -> str:
    """
    Map Operation.custom_operation_type -> Item Scan Log.status for Skip Adjusted logs.
      - Production/QC -> Pass
      - Count         -> Counted
      - default       -> Pass
    """
    if not op_name:
        return "Pass"
    op_doc = frappe.get_value("Operation", {"name": op_name}, ["custom_operation_type"], as_dict=True)
    if not op_doc:
        return "Pass"
    t = (op_doc.get("custom_operation_type") or "").strip().lower()
    if t in ("production", "qc"):
        return "Pass"
    if t == "count":
        return "Counted"
    return "Pass"


def _sequence_map(rows: List[Dict[str, Any]]) -> Dict[str, int]:
    """
    Build a map {operation_name -> sequence_no}. If sequence_no is missing,
    this still returns whatever the map has (None for that op), and callers
    should guard appropriately.
    """
    seq: Dict[str, int] = {}
    for r in rows:
        op = r.get("operation")
        if op:
            seq[op] = r.get("sequence_no")
    return seq


def _compute_skipped_ops_for_forward_jump(
    *,
    tracking_order: str,
    component_id: Optional[str],
    production_item: str,
    production_item_number: str,
    last_completed_op: Optional[str],
    current_operation: str,
) -> List[str]:
    """
    Returns the list of intermediate ops strictly between last_completed_op and current_operation,
    using the *best* operation map (CKP preferred, then TO), excluding:
      - CKP Outsourced ops
      - Any Activation-like ops
    If we cannot determine a monotonically increasing sequence, returns [].
    """
    # Get best opmap (CKP/TO)
    rows, _ = SequenceOfOpeationUtil._get_best_opmap_rows(
        tracking_order=tracking_order,
        component_id=component_id,
        production_item=production_item,
        production_item_number=production_item_number,
    )
    if not rows:
        return []

    # CKP outsourced filter (normalized)
    ckp_name = SequenceOfOpeationUtil._ckp_name_for_pi(production_item, production_item_number)
    outsourced = SequenceOfOpeationUtil._outsourced_ops_for_ckp(ckp_name)  # set of normalized names

    # Build normalized index by name and a sequence map
    norm_by_name = {_norm(r.get("operation")): r.get("operation") for r in rows if r.get("operation")}
    seq_map = _sequence_map(rows)

    def canon(name: Optional[str]) -> Optional[str]:
        if not name:
            return None
        n = _norm(name)
        return norm_by_name.get(n, name)

    last_op = canon(last_completed_op)
    curr_op = canon(current_operation)

    # Both must exist in map with valid sequence indices for a clean forward jump
    if curr_op not in seq_map or seq_map.get(curr_op) is None:
        return []
    curr_seq = seq_map[curr_op]

    if (not last_op) or (last_op not in seq_map) or (seq_map.get(last_op) is None):
        # No valid last op → treat as before the first step
        lower_ops = [op for op, s in seq_map.items() if s is not None and s < curr_seq]
    else:
        last_seq = seq_map[last_op]
        if last_seq is None or last_seq >= curr_seq:
            return []
        lower_ops = [op for op, s in seq_map.items() if s is not None and last_seq < s < curr_seq]

    # --- FILTERS ---
    # 1) Remove outsourced (by normalized name)
    # 2) Remove Activation-like ops (by name)
    filtered = [
        op for op in lower_ops
        if _norm(op) not in outsourced and not _is_activation_like(op)
    ]

    # Order by sequence_no ascending
    filtered.sort(key=lambda op: seq_map[op])
    return filtered


def create_skip_adjusted_logs(
    *,
    production_item_name: Optional[str] = None,
    current_operation: Optional[str] = None,
    current_workstation: Optional[str] = None,
    current_physical_cell: Optional[str] = None,
    ts=None,  # use scan_time/logged_time of the real scan (datetime)
    user: Optional[str] = None,
    exclude_current: bool = True,  # <--- NEW: hard guard (defaults to True)
    **kw,
) -> List[str]:
    """
    Creates Completed 'Skip Adjusted' logs for any intermediate operations that were skipped
    when strict flow is OFF, using the same timestamps as the real scan.
    Returns list of newly created Item Scan Log names.

    Defensive rules:
      - NEVER emit a skip-adjusted log for the *current operation/workstation* that triggered the scan.
      - NEVER emit a skip-adjusted log for Activation-like ops.
      - Idempotent: if a Completed log already exists for a target op, it won't be created again.

    NOTE: This function is tolerant to accidental enqueues like:
        frappe.enqueue(fn, kwargs={...})
    In that case Frappe passes a single kwarg named 'kwargs'; we unwrap it here.
    """
    # --- Tolerate accidental wrapper 'kwargs' ---
    if production_item_name is None and "kwargs" in kw and isinstance(kw["kwargs"], dict):
        payload = kw["kwargs"]
        production_item_name   = payload.get("production_item_name")
        current_operation      = payload.get("current_operation")
        current_workstation    = payload.get("current_workstation")
        current_physical_cell  = payload.get("current_physical_cell")
        ts                     = payload.get("ts")
        user                   = payload.get("user")
        # make sure exclude_current also gets propagated if caller sent it
        exclude_current        = payload.get("exclude_current", True)

    # Sanity checks after unwrapping
    if not production_item_name or not current_operation:
        frappe.log_error("skip-adjust: missing required args", "SkipAdjust")
        return []

    if ts is None:
        ts = now_datetime()

    pi = frappe.get_doc("Production Item", production_item_name)

    # Get last completed op for PI
    last_op = SequenceOfOpeationUtil._last_completed_op(pi.name)

    # Compute the set of intermediate ops we skipped (forward only)
    skipped_ops = _compute_skipped_ops_for_forward_jump(
        tracking_order=pi.tracking_order,
        component_id=pi.component,
        production_item=pi.name,
        production_item_number=pi.production_item_number,
        last_completed_op=last_op,
        current_operation=current_operation,
    )
    if not skipped_ops:
        return []

    # Extra defensive filter: make absolutely sure "current_operation" is NOT in the list
    if exclude_current:
        skipped_ops = [op for op in skipped_ops if _norm(op) != _norm(current_operation)]

    # For idempotency, skip any op that already has a Completed log for this PI
    created_ids: List[str] = []
    for op in skipped_ops:
        # --- Defensive guard #2: NEVER create Skip-Adjusted for Activation
        if _is_activation_like(op):
            try:
                frappe.log_error(
                    message=f"Skip-Adjusted: Activation-like op '{op}' filtered at insert time",
                    title="TrackerX Live: Skip-Adjusted (Activation suppressed)",
                )
            except Exception:
                pass
            continue

        # --- Defensive guard #3: DO NOT create for the *current* op regardless of list contents
        if exclude_current and _norm(op) == _norm(current_operation):
            try:
                frappe.log_error(
                    message=f"Skip-Adjusted: attempted to create for current op '{op}' – suppressed",
                    title="TrackerX Live: Skip-Adjusted (Current-op suppressed)",
                )
            except Exception:
                pass
            continue

        # If a Completed log already exists for this op, skip
        if frappe.db.exists(
            "Item Scan Log",
            {
                "production_item": pi.name,
                "operation": op,
                "log_status": "Completed",
            },
        ):
            continue

        status = _op_status_for_operation(op)
        slog = frappe.get_doc({
            "doctype": "Item Scan Log",
            "production_item": pi.name,
            "operation": op,
            "workstation": current_workstation,        # we don’t know the historical WS; use current context
            "physical_cell": current_physical_cell,    # same: keep consistent trace
            "scanned_by": user or frappe.session.user,
            "scan_time": ts,
            "logged_time": ts,
            "status": status,
            "log_status": "Completed",
            "log_type": "Skip Adjusted",
            "remarks": f"Auto back-filled (strict flow OFF) while scanning at {current_operation}",
            "production_item_type": pi.type,
        })
        slog.insert(ignore_permissions=True)
        created_ids.append(slog.name)

    return created_ids
