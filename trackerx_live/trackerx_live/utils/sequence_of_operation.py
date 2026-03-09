# trackerx_live/trackerx_live/utils/sequence_of_operation.py

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional, Dict, Any, List, Tuple

import frappe
from frappe import _
from .route_cache_util import (
    get_route_cache_version,
    bump_route_cache_version,
)

LOG = frappe.logger("trackerx_live", allow_site=True, file_count=20)
LOG.setLevel(logging.INFO)


@dataclass
class ValidationResult:
    is_allowed: bool
    code: str  # "OK", "NOT_IN_ROUTE", "STRICT_PREV_REQUIRED", "ALREADY_SCANNED", "BACKWARD_NOT_ALLOWED", "UNEXPECTED"
    message: Optional[str] = None
    expected_prev: Optional[str] = None
    last_op: Optional[str] = None
    context: Optional[Dict[str, Any]] = None


# Canonical activation aliases (compare using normalized lower/strip)
_ACTIVATION_ALIASES = {
    "activation",
    "activation ws",
    "qr/barcode cut bundle activation",
    "barcode cut bundle activation",
    "rfid cut bundle activation",
    "nfc cut bundle activation",
}

# Statuses that represent a rework pass and must NOT block re-entry/duplicates
_REWORK_STATUSES_NORM = {"qc rework", "sp rework"}

# Statuses that are treated as "OK to move forward" to a different operation
_PREV_OK_STATUSES_NORM = {
    "activated",
    "counted",
    "pass",
    "sp pass",
    "unlink link",
}


def _norm(s: Optional[str]) -> Optional[str]:
    return s.strip().lower() if isinstance(s, str) else None


def _is_activation_like(op: Optional[str]) -> bool:
    opn = _norm(op)
    return bool(opn and opn in _ACTIVATION_ALIASES)


def _component_name_from_id(comp_id: Optional[str]) -> Optional[str]:
    if not comp_id:
        return None
    return frappe.db.get_value("Tracking Component", comp_id, "component_name")


def _parent_pi_of(pi_name: Optional[str]) -> Optional[str]:
    """
    If this PI came from a partial/DUT split, its bundle_configuration will
    carry parent_production_item. Return that parent's PI name, else None.
    """
    if not pi_name:
        return None
    try:
        bc_name = frappe.db.get_value("Production Item", pi_name, "bundle_configuration")
        if not bc_name:
            return None
        return frappe.db.get_value("Tracking Order Bundle Configuration", bc_name, "parent_production_item")
    except Exception:
        return None
    

def _parent_pi_of_unlink_link(pi_name: Optional[str]) -> Optional[str]:
    """
    If this Production Item was created via Unlink / Link,
    inherit activation from its source bundle Production Item.
    """
    if not pi_name:
        return None

    row = frappe.db.get_value(
        "Production Item",
        pi_name,
        ["source", "bundle_configuration"],
        as_dict=True,
    )
    if not row or row.get("source") != "Unlink Link":
        return None

    return frappe.db.get_value(
        "Tracking Order Bundle Configuration",
        row.get("bundle_configuration"),
        "parent_production_item",
    )


def _has_activation_completed_for_parent_bc_of_partial_bundle(pi_name: str) -> bool:
    """
    If the PI was created by Partial Bundle (good-units reduced parent), inherit Activation
    from the original parent bundle via its parent_bundle_configuration.
    Returns True if any PI under that original parent BC has Activation evidence.
    """
    if not pi_name:
        return False
    try:
        # Find this PI's bundle configuration
        bc_name = frappe.db.get_value("Production Item", pi_name, "bundle_configuration")
        if not bc_name:
            return False

        # Check if this BC is a Partial Bundle child and get its parent BC
        bc_row = frappe.db.get_value(
            "Tracking Order Bundle Configuration",
            bc_name,
            ["source", "parent_bundle_configuration"],
            as_dict=True,
        )
        if not bc_row:
            return False

        is_partial_bundle = (bc_row.get("source") or "").strip() == "Partial Bundle"
        parent_bc = bc_row.get("parent_bundle_configuration")
        if not (is_partial_bundle and parent_bc):
            return False

        # Collect PIs under the original parent bundle configuration
        parent_pi_names = frappe.get_all(
            "Production Item",
            filters={"bundle_configuration": parent_bc},
            pluck="name",
        ) or []

        if not parent_pi_names:
            return False

        # 1) Quick status check for Activated
        if frappe.db.exists(
            "Item Scan Log",
            {"production_item": ["in", parent_pi_names], "log_status": "Completed", "status": "Activated"},
        ):
            return True

        # 2) Fallback: activation-like operation names
        rows = frappe.get_all(
            "Item Scan Log",
            filters={"production_item": ["in", parent_pi_names], "log_status": "Completed"},
            fields=["operation"],
            limit=200,
            order_by="logged_time desc, scan_time desc, modified desc, creation desc",
        )
        for r in rows:
            if _is_activation_like(r.get("operation")):
                return True

        return False
    except Exception:
        # Be conservative on errors
        return False


class SequenceOfOpeationUtil:
    """
    SOP validator with CKP / Work Order routing and activation enforcement.

    Strict OFF:
      • Forward-only. Back-scans are blocked based on the MAX route index previously reached
        by ANY non-cancelled log (Draft or Completed) mapped to the route.
      • Outsourced steps are ignored for progression/barrier.
      • For DUT child items, parent + child logs are considered together.
      • Moving to a DIFFERENT operation requires that the last completed status is one of:
        Activated, Counted, Pass, SP Pass, Unlink Link.

    Strict ON:
      • Enforces exact previous step (skipping outsourced steps) and activation-first.
      • For DUT child items, previous/activation checks consider parent + child logs.
      • Re-entry at the same operation is allowed when last completed status is a Rework.
      • Moving to a DIFFERENT operation also requires the last completed status to be in the
        same allowed set as above.
    """

    @staticmethod
    def validate_scan(
        *,
        production_item: str,
        operation: str,
        workstation: str,
        physical_cell: str,
        settings: Dict[str, Any],
    ) -> ValidationResult:
        try:
            # Basic PI context
            pi = frappe.db.get_value(
                "Production Item",
                production_item,
                ["name", "tracking_order", "component", "production_item_number"],
                as_dict=True,
            )
            if not pi:
                return ValidationResult(False, "UNEXPECTED", _("Production Item not found: {0}").format(production_item))

            # Resolve parent PI if this is a DUT child (so we can inherit Activation/progress)
            parent_pi = _parent_pi_of(pi["name"])
            unlink_parent_pi = _parent_pi_of_unlink_link(pi["name"])

            pi_names_for_history = [pi["name"]]

            if parent_pi:
                pi_names_for_history.append(parent_pi)

            if unlink_parent_pi and unlink_parent_pi not in pi_names_for_history:
                pi_names_for_history.append(unlink_parent_pi)

            # Determine Operation Map source from settings
            try:
                trackerx_settings = frappe.get_single("TrackerX Live Settings")
                op_map_source = getattr(trackerx_settings, "op_map_source", None) or "Cut Kit Plan"
            except Exception:
                op_map_source = "Cut Kit Plan"

            # Resolve route parent (CKP name or Work Order name) for outsourced-ops lookup
            if op_map_source == "Work Order":
                route_parent = SequenceOfOpeationUtil._wo_name_for_pi(
                    pi["name"], pi["production_item_number"]
                )
            else:
                route_parent = SequenceOfOpeationUtil._ckp_name_for_pi(
                    pi["name"], pi["production_item_number"]
                )

            # Prefer Operation Map from the configured source (CKP or Work Order)
            opmap_rows, source = _get_best_opmap_rows_with_fallback(
                tracking_order=pi["tracking_order"],  # kept in signature; unused inside for CKP/WO branch
                component_id=pi["component"],
                production_item=pi["name"],
                production_item_number=pi["production_item_number"],
            )
            if not opmap_rows:
                msg_source = "Work Order" if op_map_source == "Work Order" else "Cut Kit Plan"
                return ValidationResult(
                    False,
                    "NOT_IN_ROUTE",
                    _("Operation Map not found under {0} for this item.").format(msg_source),
                    context={"pi": pi, "op_map_source": op_map_source},
                )

            # Load outsourced ops with fallback (parent is either CKP name or Work Order name)
            outsourced_ckp_ops = _outsourced_ops_for_ckp_with_fallback(route_parent)

            # Allow tail steps that appear only as next_operation
            ops = {r["operation"] for r in opmap_rows if r.get("operation")}
            next_ops = {r["next_operation"] for r in opmap_rows if r.get("next_operation")}
            tail_ops = {no for no in next_ops if no and no not in ops}
            allowed_ops = ops | tail_ops

            if operation not in allowed_ops:
                return ValidationResult(
                    False,
                    "NOT_IN_ROUTE",
                    _("Operation {0} is not part of the Operation Map.").format(operation),
                    context={"ops": list(allowed_ops), "map_source": source},
                )

            # Duplicate prevention at same op+workstation:
            # Block only if a Completed log exists at this op+WS with a NON-rework status for THIS child PI.
            if not int(settings.get("skip_duplicate_check", 0)):
                if SequenceOfOpeationUtil._has_completed_non_rework_scan_at(pi["name"], operation, workstation):
                    return ValidationResult(
                        False,
                        "ALREADY_SCANNED",
                        _("This item already has a completed scan recorded for operation {0} at workstation {1}.")
                        .format(operation, workstation),
                    )

            # -----------------------------
            # ACTIVATION-FIRST guard (applies to both strict ON and OFF)
            # For DUT children: treat Activation as satisfied if parent OR child has it
            # For Partial Bundle reduced-good parent: inherit Activation from original parent BC
            # -----------------------------
            has_activation = _has_activation_completed_multi(pi_names_for_history)
            if not has_activation:
                # Try inheriting Activation via Partial Bundle ancestry of THIS item
                try_inherit = _has_activation_completed_for_parent_bc_of_partial_bundle(pi["name"])
                has_activation = has_activation or try_inherit

            if not has_activation:
                if not _is_activation_like(operation):
                    msg = _("Please scan Activation before '{0}'.").format(operation)
                    return ValidationResult(
                        False,
                        "STRICT_PREV_REQUIRED",
                        msg,
                        expected_prev="Activation",
                        last_op=None,
                        context={"map_source": source, "parent_pi": parent_pi},
                    )
                # If this scan is the Activation itself, allow it through
                return ValidationResult(True, "OK", None, context={"route_count": len(opmap_rows), "map_source": source})

            # -----------------------------
            # Last completed op + status (combined parent + child)
            # Used for BOTH strict OFF and strict ON
            # -----------------------------
            last_op = _last_completed_op_multi(pi_names_for_history)
            last_status = _last_completed_status_multi(pi_names_for_history)
            last_status_norm = _norm(last_status)

            # -----------------------------
            # Forward-only rule when strict flow is OFF
            # Use combined (parent + child) logs to compute the barrier index
            # Also enforce previous-status guard for moving to a DIFFERENT operation
            # -----------------------------
            if not int(settings.get("strict_operation_flow", 0)):
                # Build a stable "route order index" from sequence_no, and canonicalization helpers
                order_index_map, norm_to_canon, activation_canon = SequenceOfOpeationUtil._build_order_index_map(opmap_rows)

                def canon_op(name: Optional[str]) -> Optional[str]:
                    if not name:
                        return None
                    if _is_activation_like(name) and activation_canon:
                        return activation_canon
                    return norm_to_canon.get(_norm(name))

                target_idx = order_index_map.get(canon_op(operation))

                # -------------------------
                # Status guard for STRICT OFF:
                # If we are moving to a DIFFERENT operation than the last completed one,
                # require that last_status is in the allowed set.
                # (Same-op scans are allowed so operator can correct a bad status.)
                # -------------------------
                if last_op and _norm(last_op) != _norm(operation):
                    if last_status_norm not in _PREV_OK_STATUSES_NORM:
                        msg = _(
                            "Cannot proceed to '{0}' because the last completed status at '{1}' is '{2}'. "
                            "Previous step must end in one of: Activated, Counted, Pass, SP Pass, Unlink Link."
                        ).format(operation, last_op, last_status or "Unknown")

                        return ValidationResult(
                            False,
                            "STRICT_PREV_REQUIRED",
                            msg,
                            expected_prev=None,
                            last_op=last_op,
                            context={
                                "recent_logs": SequenceOfOpeationUtil._recent_logs(pi["name"], 5),
                                "map_source": source,
                                "parent_pi": parent_pi,
                            },
                        )

                # Compute barrier from combined logs (parent + child), ignoring outsourced steps
                barrier_idx, barrier_details = _max_route_index_reached_multi(
                    pi_names=pi_names_for_history,
                    order_index_map=order_index_map,
                    norm_to_canon=norm_to_canon,
                    activation_canon=activation_canon,
                    outsourced_norms=outsourced_ckp_ops,
                )

                # Block back-scan: target index must be >= barrier index
                if barrier_idx is not None and target_idx is not None and target_idx < barrier_idx:
                    msg = _("You already progressed to a later step; cannot scan previous step '{0}'.").format(operation)
                    return ValidationResult(
                        False,
                        "BACKWARD_NOT_ALLOWED",
                        msg,
                        expected_prev=None,
                        last_op=barrier_details.get("last_op"),
                        context={
                            "barrier_index": barrier_idx,
                            "target_index": target_idx,
                            "barrier_details": barrier_details,
                            "ignored_outsourced": list(outsourced_ckp_ops),
                            "map_source": source,
                            "parent_pi": parent_pi,
                        },
                    )

                # Forward or same → allow
                return ValidationResult(
                    True,
                    "OK",
                    None,
                    context={"route_count": len(opmap_rows), "map_source": source, "parent_pi": parent_pi},
                )

            # -----------------------------
            # Strict sequence enforcement (strict flow ON)
            # Use combined (parent + child) logs for last_op/status
            # -----------------------------
            expected_prev = SequenceOfOpeationUtil._prev_op_from_map(opmap_rows, operation)

            # Re-entry allowance: if the most recent completed op equals the current op
            # AND that last status is a rework-type, permit this scan (one-step re-entry)
            if _norm(last_op) == _norm(operation) and last_status_norm in _REWORK_STATUSES_NORM:
                return ValidationResult(
                    True,
                    "OK",
                    None,
                    context={"route_count": len(opmap_rows), "map_source": source, "parent_pi": parent_pi},
                )

            # -----------------------------
            # Status guard for STRICT ON:
            # If moving to a DIFFERENT operation, require last_status to be in allowed set.
            # -----------------------------
            if last_op and _norm(last_op) != _norm(operation):
                if last_status_norm not in _PREV_OK_STATUSES_NORM:
                    msg = _(
                        "Cannot proceed to '{0}' because the last completed status at '{1}' is '{2}'. "
                        "Previous step must end in one of: Activated, Counted, Pass, SP Pass, Unlink Link."
                    ).format(operation, last_op, last_status or "Unknown")

                    return ValidationResult(
                        False,
                        "STRICT_PREV_REQUIRED",
                        msg,
                        expected_prev,
                        last_op,
                        {
                            "recent_logs": SequenceOfOpeationUtil._recent_logs(pi["name"], 5),
                            "map_source": source,
                            "parent_pi": parent_pi,
                        },
                    )

            # Activation satisfied if last op is activation-like OR any activation-status log exists
            last_was_activation = _is_activation_like(last_op) or (last_status_norm == "activated")

            # Skip outsourced steps when deriving effective expected previous
            ep = expected_prev
            while ep and _norm(ep) in outsourced_ckp_ops:
                ep = SequenceOfOpeationUtil._prev_op_from_map(opmap_rows, ep)
            expected_prev = ep

            # Case A: previous is Activation (explicitly)
            if _is_activation_like(expected_prev):
                if not last_was_activation:
                    msg = _("Strict Operation Flow: please scan the expected previous operation first: {0}").format(
                        expected_prev
                    )
                    return ValidationResult(
                        False,
                        "STRICT_PREV_REQUIRED",
                        msg,
                        expected_prev,
                        last_op,
                        {
                            "recent_logs": SequenceOfOpeationUtil._recent_logs(pi["name"], 5),
                            "map_source": source,
                            "parent_pi": parent_pi,
                        },
                    )

            # Case B: first mapped op (or all previous outsourced so ep became None) → require Activation first
            if expected_prev is None:
                if not last_was_activation:
                    msg = _("Strict Operation Flow: please scan Activation before '{0}'.").format(operation)
                    return ValidationResult(
                        False,
                        "STRICT_PREV_REQUIRED",
                        msg,
                        "Activation",
                        last_op,
                        {
                            "recent_logs": SequenceOfOpeationUtil._recent_logs(pi["name"], 5),
                            "map_source": source,
                            "parent_pi": parent_pi,
                        },
                    )

            # Case C: normal previous op
            if expected_prev and not _is_activation_like(expected_prev):
                if _norm(last_op) != _norm(expected_prev):
                    msg = _("Strict Operation Flow: please scan the expected previous operation first: {0}").format(
                        expected_prev
                    )
                    return ValidationResult(
                        False,
                        "STRICT_PREV_REQUIRED",
                        msg,
                        expected_prev,
                        last_op,
                        {
                            "recent_logs": SequenceOfOpeationUtil._recent_logs(pi["name"], 5),
                            "map_source": source,
                            "parent_pi": parent_pi,
                        },
                    )

            return ValidationResult(
                True,
                "OK",
                None,
                context={"route_count": len(opmap_rows), "map_source": source, "parent_pi": parent_pi},
            )

        except frappe.ValidationError as ve:
            return ValidationResult(False, "UNEXPECTED", str(ve))
        except Exception as e:
            frappe.log_error(
                message=json.dumps({
                    "event": "sop_unexpected_error",
                    "production_item": production_item,
                    "operation": operation,
                    "workstation": workstation,
                    "physical_cell": physical_cell,
                    "settings": settings,
                    "error": str(e),
                }, default=str),
                title="TrackerX Live: SOP Unexpected Error",
            )
            return ValidationResult(
                False,
                "UNEXPECTED",
                _("SOP validation failed due to a configuration error. Please contact your supervisor.")
            )

    # Back-compat wrapper used by existing code
    @staticmethod
    def can_this_item_scan_in_this_operation(*, production_item: str, workstation: str, operation: str, physical_cell: str):
        try:
            s = frappe.get_single("TrackerX Live Settings")
            settings = {
                "strict_operation_flow": int(getattr(s, "strict_operation_flow", 0) or 0),
                "skip_duplicate_check": 0,
            }
        except Exception:
            settings = {"strict_operation_flow": 0, "skip_duplicate_check": 0}

        vr = SequenceOfOpeationUtil.validate_scan(
            production_item=production_item,
            operation=operation,
            workstation=workstation,
            physical_cell=physical_cell,
            settings=settings,
        )
        return {
            "is_allowed": vr.is_allowed,
            "message": vr.message or "Allowed",
            "reason": vr.code,
            "expected_prev": vr.expected_prev,
            "old_logs": ((vr.context or {}).get("recent_logs") if vr.context else []),
            "debug": vr.context,
        }

    # ---------------- helpers ---------------- #

    @staticmethod
    def _build_order_index_map(opmap_rows: List[Dict[str, Any]]) -> Tuple[Dict[str, int], Dict[str, str], Optional[str]]:
        """
        Build:
          - order_index_map: {canonical op -> compact index 0..n-1} using sequence_no asc
          - norm_to_canon: {norm(op) -> canonical op in the route}
          - activation_canon: the canonical name in the route that is activation-like (if any)
        """
        seq_by_op: Dict[str, Optional[int]] = {
            r["operation"]: r.get("sequence_no")
            for r in opmap_rows
            if r.get("operation")
        }
        # Unique defined sequence numbers ascending
        defined = sorted({s for s in seq_by_op.values() if s is not None})
        seq_to_rank = {s: i for i, s in enumerate(defined)}

        # None-sequence ops sorted after defined, by alpha
        none_ops = [op for op, s in seq_by_op.items() if s is None]
        none_ops.sort(key=lambda x: _norm(x) or x)

        order_index_map: Dict[str, int] = {}
        for op, s in seq_by_op.items():
            if s is not None:
                order_index_map[op] = seq_to_rank[s]
        start_none = len(seq_to_rank)
        for i, op in enumerate(none_ops):
            order_index_map[op] = start_none + i

        norm_to_canon = {(_norm(op) or op): op for op in order_index_map.keys()}

        activation_canon = None
        for op in order_index_map.keys():
            if _is_activation_like(op):
                activation_canon = op
                break

        return order_index_map, norm_to_canon, activation_canon

    @staticmethod
    def _get_best_opmap_rows(
        *,
        tracking_order: str,                 # kept for signature compatibility (unused directly)
        component_id: Optional[str],
        production_item: Optional[str],
        production_item_number: Optional[str],
    ) -> Tuple[List[Dict[str, Any]], str]:
        """
        Resolve the best Operation Map rows for this PI based on TrackerX Live Settings:

        - If op_map_source = "Cut Kit Plan":
            Use CKP via _ckp_name_for_pi and parent = CKP name.

        - If op_map_source = "Work Order":
            Resolve Work Order via Production Item -> Tracking Order -> Tracking Order Bundle Configuration,
            then use parent = Work Order.name for Operation Map.

        NOTE:
        - No cross-fallback between CKP and Work Order.
        - If op_map_source is missing or invalid, treat as misconfigured and return NONE.
        """
        comp_id = component_id or None
        comp_name = _component_name_from_id(component_id)

        def fetch(parent: str, comp: Optional[str]) -> List[Dict[str, Any]]:
            flt = {"parent": parent}
            if comp:
                flt["component"] = comp
            return frappe.get_all(
                "Operation Map",
                filters=flt,
                fields=["operation", "next_operation", "sequence_no", "component", "parent"],
                order_by="sequence_no asc",
            )

        # Read op_map_source strictly from settings; no default fallback
        try:
            s = frappe.get_single("TrackerX Live Settings")
            op_map_source_raw = getattr(s, "op_map_source", None)
            op_map_source = (op_map_source_raw or "").strip()
        except Exception:
            op_map_source = ""

        # If not explicitly one of the two allowed values, treat as misconfigured
        if op_map_source not in ("Cut Kit Plan", "Work Order"):
            return [], "NONE"

        # --- Work Order route ---
        if op_map_source == "Work Order":
            wo_name = SequenceOfOpeationUtil._wo_name_for_pi(production_item, production_item_number)
            if not wo_name:
                return [], "NONE"

            rows: List[Dict[str, Any]] = fetch(wo_name, comp_id) if comp_id else []
            if not rows and comp_name:
                rows = fetch(wo_name, comp_name)
            if not rows:
                rows = fetch(wo_name, None)
            if rows:
                return rows, "WorkOrder"
            return [], "NONE"

        # --- CKP route ---
        # op_map_source == "Cut Kit Plan" at this point
        ckp_name = SequenceOfOpeationUtil._ckp_name_for_pi(production_item, production_item_number)
        if ckp_name:
            rows = fetch(ckp_name, comp_id) if comp_id else []
            if not rows and comp_name:
                rows = fetch(ckp_name, comp_name)
            if not rows:
                rows = fetch(ckp_name, None)
            if rows:
                return rows, "CKP"

        # No Operation Map found for configured source
        return [], "NONE"

    @staticmethod
    def _ckp_name_for_pi(pi_name: Optional[str], pi_number: Optional[str]) -> Optional[str]:
        # 1) Direct: this PI by id
        if pi_name:
            rows = frappe.db.sql("""
                SELECT ckpbd.parent AS ckp_name
                FROM `tabCut Kit Plan Bundle Details` ckpbd
                WHERE ckpbd.production_item_id = %(pi)s
                LIMIT 1
            """, {"pi": pi_name}, as_dict=True)
            if rows:
                return rows[0]["ckp_name"]

        # 2) Direct: this PI by number
        if pi_number:
            rows = frappe.db.sql("""
                SELECT ckpbd.parent AS ckp_name
                FROM `tabCut Kit Plan Bundle Details` ckpbd
                WHERE ckpbd.production_item_number = %(pi_no)s
                LIMIT 1
            """, {"pi_no": pi_number}, as_dict=True)
            if rows:
                return rows[0]["ckp_name"]

        # 3) DUT fallback: resolve via parent_production_item of this PI's bundle_configuration
        try:
            if pi_name:
                bc_name = frappe.db.get_value("Production Item", pi_name, "bundle_configuration")
                if bc_name:
                    parent_pi = frappe.db.get_value("Tracking Order Bundle Configuration", bc_name, "parent_production_item")
                    if parent_pi:
                        rows = frappe.db.sql("""
                            SELECT ckpbd.parent AS ckp_name
                            FROM `tabCut Kit Plan Bundle Details` ckpbd
                            WHERE ckpbd.production_item_id = %(ppi)s
                            LIMIT 1
                        """, {"ppi": parent_pi}, as_dict=True)
                        if rows:
                            return rows[0]["ckp_name"]
                        # Try by parent's production_item_number
                        ppi_no = frappe.db.get_value("Production Item", parent_pi, "production_item_number")
                        if ppi_no:
                            rows = frappe.db.sql("""
                                SELECT ckpbd.parent AS ckp_name
                                FROM `tabCut Kit Plan Bundle Details` ckpbd
                                WHERE ckpbd.production_item_number = %(ppi_no)s
                                LIMIT 1
                            """, {"ppi_no": ppi_no}, as_dict=True)
                            if rows:
                                return rows[0]["ckp_name"]
        except Exception:
            pass

        return None

    @staticmethod
    def _wo_name_for_pi(pi_name: Optional[str], pi_number: Optional[str]) -> Optional[str]:
        """
        Resolve Work Order for a Production Item via Tracking Order:

        Production Item.tracking_order -> Tracking Order.name
        Tracking Order Bundle Configuration.parent = Tracking Order.name
        Tracking Order Bundle Configuration.work_order (LIMIT 1) -> Work Order.name
        """
        if not pi_name and not pi_number:
            return None

        tracking_order = None

        # 1) Prefer direct lookup by PI name
        if pi_name:
            tracking_order = frappe.db.get_value(
                "Production Item",
                pi_name,
                "tracking_order"
            )

        # 2) Fallback: lookup PI by production_item_number
        if not tracking_order and pi_number:
            tracking_order = frappe.db.get_value(
                "Production Item",
                {"production_item_number": pi_number},
                "tracking_order"
            )

        if not tracking_order:
            return None

        # 3) From Tracking Order -> Tracking Order Bundle Configuration -> Work Order
        rows = frappe.db.sql(
            """
            SELECT work_order
            FROM `tabTracking Order Bundle Configuration`
            WHERE parent = %s
              AND IFNULL(work_order, '') != ''
            ORDER BY creation ASC
            LIMIT 1
            """,
            (tracking_order,),
            as_dict=True,
        )

        if rows and rows[0].get("work_order"):
            return rows[0]["work_order"]

        return None

    @staticmethod
    def _outsourced_ops_for_ckp(ckp_name: Optional[str]) -> set[str]:
        """
        Return set of normalized operation names from 'Cut Kit Operations'
        where production_type = 'Outsourced' for the given parent.

        NOTE: 'ckp_name' is used generically as the parent key; in Work Order mode
        this will actually be the Work Order name.
        """
        if not ckp_name:
            return set()
        rows = frappe.get_all(
            "Cut Kit Operations",
            filters={"parent": ckp_name, "production_type": "Outsourced"},
            fields=["operation"],
        )
        return {_norm(r.get("operation")) for r in rows if r.get("operation")}

    @staticmethod
    def _prev_op_from_map(map_rows: List[Dict[str, Any]], target_op: str) -> Optional[str]:
        backlinks = {
            _norm(r.get("next_operation")): _norm(r.get("operation"))
            for r in map_rows
            if r.get("next_operation")
        }
        t = _norm(target_op)
        if t in backlinks and backlinks[t]:
            # return original-cased previous op for UX
            for r in map_rows:
                if _norm(r.get("operation")) == backlinks[t]:
                    return r.get("operation")
        # Fallback by sequence_no if direct backlink not available
        seq = {r.get("operation"): r.get("sequence_no") for r in map_rows if r.get("operation")}
        if target_op not in seq:
            # try normalized match
            for op, s in seq.items():
                if _norm(op) == _norm(target_op):
                    target_op = op
                    break
        if target_op not in seq or seq[target_op] is None:
            return None
        tgt_seq = seq[target_op]
        lower_ops = [op for op, s in seq.items() if s is not None and s < tgt_seq]
        if not lower_ops:
            return None
        prev_seq = max(seq[o] for o in lower_ops)
        for op, s in seq.items():
            if s == prev_seq:
                return op
        return None

    @staticmethod
    def _last_completed_op(production_item: str) -> Optional[str]:
        # last non-cancelled, completed log’s operation
        return frappe.db.get_value(
            "Item Scan Log",
            {"production_item": production_item, "log_status": "Completed"},
            "operation",
            order_by="logged_time desc, scan_time desc, modified desc, creation desc",
        )

    @staticmethod
    def _last_completed_status(production_item: str) -> Optional[str]:
        return frappe.db.get_value(
            "Item Scan Log",
            {"production_item": production_item, "log_status": "Completed"},
            "status",
            order_by="logged_time desc, scan_time desc, modified desc, creation desc",
        )

    @staticmethod
    def _has_activation_completed(production_item: str) -> bool:
        """
        Returns True if the item has ANY completed Activation evidence:
          - a completed scan whose operation is activation-like, OR
          - a completed scan whose status is 'Activated'.
        """
        # Quick status check
        has_status = bool(frappe.db.exists(
            "Item Scan Log",
            {
                "production_item": production_item,
                "log_status": "Completed",
                "status": "Activated",
            },
        ))
        if has_status:
            return True

        # Operation-name check
        rows = frappe.get_all(
            "Item Scan Log",
            filters={"production_item": production_item, "log_status": "Completed"},
            fields=["operation"],
            limit=50,
            order_by="logged_time desc, scan_time desc, modified desc, creation desc",
        )
        for r in rows:
            if _is_activation_like(r.get("operation")):
                return True
        return False

    @staticmethod
    def _max_route_index_reached(
        *,
        pi_name: str,
        order_index_map: Dict[str, int],
        norm_to_canon: Dict[str, str],
        activation_canon: Optional[str],
        outsourced_norms: set[str],
    ) -> Tuple[Optional[int], Dict[str, Any]]:
        """
        Look at ALL non-cancelled Item Scan Logs for this PI and compute the MAX
        route index reached (Draft or Completed). Ignore outsourced steps and
        operations not present in the route. Returns (max_idx, details).
        """
        logs = frappe.get_all(
            "Item Scan Log",
            filters={"production_item": pi_name, "log_status": ["!=", "Cancelled"]},
            fields=["operation", "status", "log_status", "logged_time", "scan_time", "creation", "modified"],
            limit=500,
            order_by="logged_time asc, scan_time asc, creation asc",  # order doesn't matter for max
        )

        def canon_op(name: Optional[str]) -> Optional[str]:
            if not name:
                return None
            if _is_activation_like(name) and activation_canon:
                return activation_canon
            return norm_to_canon.get(_norm(name))

        max_idx = None
        max_op = None
        for r in logs:
            cop = canon_op(r.get("operation"))
            if not cop:
                continue
            # ignore outsourced
            if _norm(cop) in outsourced_norms:
                continue
            idx = order_index_map.get(cop)
            if idx is None:
                continue
            if (max_idx is None) or (idx > max_idx):
                max_idx, max_op = idx, cop

        return max_idx, {"last_op": max_op, "logs_considered": len(logs)}

    @staticmethod
    def _recent_logs(production_item: str, limit: int = 5):
        return frappe.get_all(
            "Item Scan Log",
            filters={"production_item": production_item},
            fields=["name", "operation", "status", "log_status", "logged_time"],
            order_by="logged_time desc, scan_time desc, creation desc",
            limit=limit
        )

    @staticmethod
    def _has_completed_non_rework_scan_at(production_item: str, operation: str, workstation: str) -> bool:
        """
        True iff a non-cancelled log already exists for THIS PI at (operation, workstation)
        with a status that is NOT a rework-type.

        Covers BOTH Completed AND Draft (in-flight) logs to prevent race-condition duplicates
        where a second scan arrives before the first scan has been passed/completed.
        """
        rows = frappe.get_all(
            "Item Scan Log",
            filters={
                "production_item": production_item,
                "operation": operation,
                "workstation": workstation,
                "log_status": ["!=", "Cancelled"],   # <-- was: "Completed" only
            },
            fields=["name", "status", "log_status"],
            limit=10,
        )
        for r in rows:
            if _norm(r.get("status")) not in _REWORK_STATUSES_NORM:
                return True
        return False


# -----------------------------
# Combined (parent + child) helpers for DUT children
# -----------------------------

def _has_activation_completed_multi(pi_names: List[str]) -> bool:
    if not pi_names:
        return False

    # Quick status check (any Activation status among the set)
    if frappe.db.exists(
        "Item Scan Log",
        {"production_item": ["in", pi_names], "log_status": "Completed", "status": "Activated"},
    ):
        return True

    # Operation-name check across both
    rows = frappe.get_all(
        "Item Scan Log",
        filters={"production_item": ["in", pi_names], "log_status": "Completed"},
        fields=["operation"],
        limit=200,
        order_by="logged_time desc, scan_time desc, modified desc, creation desc",
    )
    for r in rows:
        if _is_activation_like(r.get("operation")):
            return True
    return False


def _last_completed_op_multi(pi_names: List[str]) -> Optional[str]:
    if not pi_names:
        return None
    return frappe.db.get_value(
        "Item Scan Log",
        {"production_item": ["in", pi_names], "log_status": "Completed"},
        "operation",
        order_by="logged_time desc, scan_time desc, modified desc, creation desc",
    )


def _last_completed_status_multi(pi_names: List[str]) -> Optional[str]:
    if not pi_names:
        return None
    return frappe.db.get_value(
        "Item Scan Log",
        {"production_item": ["in", pi_names], "log_status": "Completed"},
        "status",
        order_by="logged_time desc, scan_time desc, modified desc, creation desc",
    )


def _max_route_index_reached_multi(
    *,
    pi_names: List[str],
    order_index_map: Dict[str, int],
    norm_to_canon: Dict[str, str],
    activation_canon: Optional[str],
    outsourced_norms: set[str],
) -> Tuple[Optional[int], Dict[str, Any]]:
    """
    Compute MAX route index reached considering ALL non-cancelled logs
    of the provided PIs (typically [child, parent]). Ignore outsourced steps.
    """
    if not pi_names:
        return None, {"last_op": None, "logs_considered": 0}

    logs = frappe.get_all(
        "Item Scan Log",
        filters={"production_item": ["in", pi_names], "log_status": ["!=", "Cancelled"]},
        fields=["production_item", "operation", "status", "log_status", "logged_time", "scan_time", "creation", "modified"],
        limit=1000,
        order_by="logged_time asc, scan_time asc, creation asc",
    )

    def canon_op(name: Optional[str]) -> Optional[str]:
        if not name:
            return None
        if _is_activation_like(name) and activation_canon:
            return activation_canon
        return norm_to_canon.get(_norm(name))

    max_idx = None
    max_op = None
    for r in logs:
        cop = canon_op(r.get("operation"))
        if not cop:
            continue
        if _norm(cop) in outsourced_norms:
            continue
        idx = order_index_map.get(cop)
        if idx is None:
            continue
        if (max_idx is None) or (idx > max_idx):
            max_idx, max_op = idx, cop

    return max_idx, {"last_op": max_op, "logs_considered": len(logs)}


# -----------------------------
# Versioned LRU cached helpers
# -----------------------------

@lru_cache(maxsize=2048)
def _get_best_opmap_rows_cached(
    route_version: int,
    *,
    tracking_order: str,
    component_id: Optional[str],
    production_item: Optional[str],
    production_item_number: Optional[str],
) -> Tuple[List[Dict[str, Any]], str]:
    """Versioned cache wrapper around _get_best_opmap_rows."""
    rows, source = SequenceOfOpeationUtil._get_best_opmap_rows(
        tracking_order=tracking_order,
        component_id=component_id,
        production_item=production_item,
        production_item_number=production_item_number,
    )
    # lists of dicts are not hashable; return as-is (LRU caches by the args only)
    return rows, source


@lru_cache(maxsize=2048)
def _outsourced_ops_for_ckp_cached(route_version: int, ckp_name: Optional[str]) -> set[str]:
    """Versioned cache wrapper around _outsourced_ops_for_ckp."""
    return SequenceOfOpeationUtil._outsourced_ops_for_ckp(ckp_name)


# --- Fallback wrappers to self-heal stale caches ---

def _get_best_opmap_rows_with_fallback(
    *,
    tracking_order: str,
    component_id: Optional[str],
    production_item: Optional[str],
    production_item_number: Optional[str],
) -> Tuple[List[Dict[str, Any]], str]:
    route_ver = get_route_cache_version()
    rows, source = _get_best_opmap_rows_cached(
        route_ver,
        tracking_order=tracking_order,
        component_id=component_id,
        production_item=production_item,
        production_item_number=production_item_number,
    )
    if rows:
        return rows, source

    # Uncached retry (cache may be stale)
    rows2, source2 = SequenceOfOpeationUtil._get_best_opmap_rows(
        tracking_order=tracking_order,
        component_id=component_id,
        production_item=production_item,
        production_item_number=production_item_number,
    )
    if rows2:
        # Self-heal cache for future calls
        try:
            bump_route_cache_version()
            _get_best_opmap_rows_cached.cache_clear()
        except Exception:
            frappe.log_error(frappe.get_traceback(), "route cache bump failed (opmap fallback)")
        return rows2, source2

    return rows, source  # still empty


def _outsourced_ops_for_ckp_with_fallback(ckp_name: Optional[str]) -> set[str]:
    route_ver = get_route_cache_version()
    s = _outsourced_ops_for_ckp_cached(route_ver, ckp_name)
    if s:
        return s

    s2 = SequenceOfOpeationUtil._outsourced_ops_for_ckp(ckp_name)
    if s2:
        try:
            bump_route_cache_version()
            _outsourced_ops_for_ckp_cached.cache_clear()
        except Exception:
            frappe.log_error(frappe.get_traceback(), "route cache bump failed (outsourced fallback)")
        return s2

    return s


def clear_opmap_cache_on_change(doc, method):
    """
    Hook this to Operation Map / Tracking Order / Cut Kit Plan / Cut Kit Operations /
    Cut Kit Plan Bundle Details / Work Order on updates/inserts/deletes.
    """
    try:
        bump_route_cache_version()  # bump version so new lookups miss old LRU keys
        _get_best_opmap_rows_cached.cache_clear()
        _outsourced_ops_for_ckp_cached.cache_clear()
    except Exception:
        frappe.log_error(frappe.get_traceback(), "clear_opmap_cache_on_change() failed")
