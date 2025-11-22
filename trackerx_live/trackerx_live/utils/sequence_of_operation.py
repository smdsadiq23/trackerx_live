# trackerx_live/trackerx_live/utils/sequence_of_operation.py

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Optional, Dict, Any, List

import frappe
from frappe import _

LOG = frappe.logger("trackerx_live", allow_site=True, file_count=20)
LOG.setLevel(logging.INFO)


@dataclass
class ValidationResult:
    is_allowed: bool
    code: str  # "OK", "NOT_IN_ROUTE", "STRICT_PREV_REQUIRED", "ALREADY_SCANNED", "UNEXPECTED"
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

def _norm(s: Optional[str]) -> Optional[str]:
    return s.strip().lower() if isinstance(s, str) else None

def _is_activation_like(op: Optional[str]) -> bool:
    opn = _norm(op)
    return bool(opn and opn in _ACTIVATION_ALIASES)


def _component_name_from_id(comp_id: Optional[str]) -> Optional[str]:
    if not comp_id:
        return None
    return frappe.db.get_value("Tracking Component", comp_id, "component_name")


class SequenceOfOpeationUtil:
    """SOP validator with CKP-first routing and activation enforcement.

    Enhancement: when enforcing *previous operation* under strict flow, this
    implementation **skips any CKP Cut Kit Operations marked Production Type =
    "Outsourced"**. Multiple consecutive outsourced steps are skipped in a loop.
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
            pi = frappe.db.get_value(
                "Production Item",
                production_item,
                ["name", "tracking_order", "component", "production_item_number"],
                as_dict=True,
            )
            if not pi:
                return ValidationResult(False, "UNEXPECTED", _("Production Item not found: {0}").format(production_item))

            # Resolve CKP once so we can consult outsourced ops list
            ckp_name_for_pi = SequenceOfOpeationUtil._ckp_name_for_pi(
                pi["name"], pi["production_item_number"]
            )
            outsourced_ckp_ops = SequenceOfOpeationUtil._outsourced_ops_for_ckp(ckp_name_for_pi)

            # Prefer CKP map; fall back to TO map
            opmap_rows, source = SequenceOfOpeationUtil._get_best_opmap_rows(
                tracking_order=pi.tracking_order,
                component_id=pi.component,
                production_item=pi.name,
                production_item_number=pi.production_item_number,
            )
            if not opmap_rows:
                return ValidationResult(
                    False,
                    "NOT_IN_ROUTE",
                    _("Operation Map not found under Cut Kit Plan or Tracking Order for this item."),
                    context={"pi": pi},
                )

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

            # Duplicate prevention at same op+workstation (block only if a Completed log exists)
            if not int(settings.get("skip_duplicate_check", 0)):
                if SequenceOfOpeationUtil._already_scanned_same_op_ws(pi["name"], operation, workstation):
                    return ValidationResult(
                        False,
                        "ALREADY_SCANNED",
                        _("This item already has a completed scan recorded for operation {0} at workstation {1}.")
                        .format(operation, workstation),
                    )

            # Strict sequence enforcement
            if int(settings.get("strict_operation_flow", 0)):
                expected_prev = SequenceOfOpeationUtil._prev_op_from_map(opmap_rows, operation)
                last_op = SequenceOfOpeationUtil._last_completed_op(pi["name"])
                last_status = SequenceOfOpeationUtil._last_completed_status(pi["name"])

                # Treat either an activation op OR a scan with status 'Activated' as activation-complete
                last_was_activation = _is_activation_like(last_op) or (_norm(last_status) == "activated")

                # Skip any CKP outsourced operations as previous steps
                ep = expected_prev
                while ep and _norm(ep) in outsourced_ckp_ops:
                    ep = SequenceOfOpeationUtil._prev_op_from_map(opmap_rows, ep)
                expected_prev = ep 

                # A) Map explicitly requires Activation as previous
                if _is_activation_like(expected_prev):
                    if not last_was_activation:
                        msg = _("Strict Operation Flow: please scan the expected previous operation first: {0}") \
                              .format(expected_prev)
                        return ValidationResult(False, "STRICT_PREV_REQUIRED", msg, expected_prev, last_op,
                                                {"recent_logs": SequenceOfOpeationUtil._recent_logs(pi["name"], 5),
                                                 "map_source": source})

                # B) First mapped op (or all previous outsourced and thus skipped) → require prior Activation
                if expected_prev is None:
                    if not last_was_activation:
                        msg = _("Strict Operation Flow: please scan Activation before '{0}'.").format(operation)
                        return ValidationResult(False, "STRICT_PREV_REQUIRED", msg, "Activation", last_op,
                                                {"recent_logs": SequenceOfOpeationUtil._recent_logs(pi["name"], 5),
                                                 "map_source": source})

                # C) Normal previous op
                if expected_prev and not _is_activation_like(expected_prev):
                    if _norm(last_op) != _norm(expected_prev):
                        msg = _("Strict Operation Flow: please scan the expected previous operation first: {0}") \
                              .format(expected_prev)
                        return ValidationResult(False, "STRICT_PREV_REQUIRED", msg, expected_prev, last_op,
                                                {"recent_logs": SequenceOfOpeationUtil._recent_logs(pi["name"], 5),
                                                 "map_source": source})

            return ValidationResult(True, "OK", None, context={"route_count": len(opmap_rows), "map_source": source})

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
            return ValidationResult(False, "UNEXPECTED",
                                    _("SOP validation failed due to a configuration error. Please contact your supervisor."))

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
    def _get_best_opmap_rows(
        *,
        tracking_order: str,
        component_id: Optional[str],
        production_item: Optional[str],
        production_item_number: Optional[str],
    ) -> tuple[list[Dict[str, Any]], str]:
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

        # 1) CKP via bundle details
        ckp_name = SequenceOfOpeationUtil._ckp_name_for_pi(production_item, production_item_number)
        if ckp_name:
            rows = fetch(ckp_name, comp_id) if comp_id else []
            if not rows and comp_name:
                rows = fetch(ckp_name, comp_name)
            if not rows:
                rows = fetch(ckp_name, None)
            if rows:
                return rows, "CKP"

        # 2) Tracking Order
        rows = fetch(tracking_order, comp_id) if comp_id else []
        if not rows and comp_name:
            rows = fetch(tracking_order, comp_name)
        if not rows:
            rows = fetch(tracking_order, None)
        if rows:
            return rows, "TO"

        return [], "NONE"

    @staticmethod
    def _ckp_name_for_pi(pi_name: Optional[str], pi_number: Optional[str]) -> Optional[str]:
        if pi_name:
            rows = frappe.db.sql("""
                SELECT ckpbd.parent AS ckp_name
                FROM `tabCut Kit Plan Bundle Details` ckpbd
                WHERE ckpbd.production_item_id = %(pi)s
                LIMIT 1
            """, {"pi": pi_name}, as_dict=True)
            if rows:
                return rows[0]["ckp_name"]

        if pi_number:
            rows = frappe.db.sql("""
                SELECT ckpbd.parent AS ckp_name
                FROM `tabCut Kit Plan Bundle Details` ckpbd
                WHERE ckpbd.production_item_number = %(pi_no)s
                LIMIT 1
            """, {"pi_no": pi_number}, as_dict=True)
            if rows:
                return rows[0]["ckp_name"]

        return None

    @staticmethod
    def _outsourced_ops_for_ckp(ckp_name: Optional[str]) -> set[str]:
        """Return set of normalized operation names from CKP child table 'Cut Kit Operations'
        where production_type = 'Outsourced'.
        """
        if not ckp_name:
            return set()
        rows = frappe.get_all(
            "Cut Kit Operations",
            filters={"parent": ckp_name, "production_type": "Outsourced"},
            fields=["operation"],
        )
        return { _norm(r.get("operation")) for r in rows if r.get("operation") }

    @staticmethod
    def _prev_op_from_map(map_rows: List[Dict[str, Any]], target_op: str) -> Optional[str]:
        backlinks = { _norm(r.get("next_operation")): _norm(r.get("operation"))
                      for r in map_rows if r.get("next_operation") }
        t = _norm(target_op)
        if t in backlinks and backlinks[t]:
            # return original-cased previous op for UX
            for r in map_rows:
                if _norm(r.get("operation")) == backlinks[t]:
                    return r.get("operation")
        # Fallback by sequence_no
        seq = { r.get("operation"): r.get("sequence_no") for r in map_rows if r.get("operation") }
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
            order_by="logged_time desc, creation desc",
        )

    @staticmethod
    def _last_completed_status(production_item: str) -> Optional[str]:
        return frappe.db.get_value(
            "Item Scan Log",
            {"production_item": production_item, "log_status": "Completed"},
            "status",
            order_by="logged_time desc, creation desc",
        )

    @staticmethod
    def _recent_logs(production_item: str, limit: int = 5):
        return frappe.get_all(
            "Item Scan Log",
            filters={"production_item": production_item},
            fields=["name", "operation", "status", "log_status", "logged_time"],
            order_by="logged_time desc, creation desc",
            limit=limit
        )

    @staticmethod
    def _already_scanned_same_op_ws(production_item: str, operation: str, workstation: str) -> bool:
        # Duplicate only if there's already a Completed log at the same op+WS
        return bool(frappe.db.exists(
            "Item Scan Log",
            {
                "production_item": production_item,
                "operation": operation,
                "workstation": workstation,
                "log_status": "Completed",
            },
        ))


def clear_opmap_cache_on_change(doc, method):
    # No cache implemented yet; placeholder for future invalidation hooks
    pass
