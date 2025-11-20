# trackerx_live/trackerx_live/utils/sequence_of_operation.py

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Optional, Dict, Any, List

import frappe
from frappe import _

# Site-scoped app logger → logs to sites/<site>/logs/trackerx_live.log
LOG = frappe.logger("trackerx_live", allow_site=True, file_count=20)
LOG.setLevel(logging.INFO)


@dataclass
class ValidationResult:
    """Canonical validation result used by all callers."""
    is_allowed: bool
    code: str                             # "OK", "NOT_IN_ROUTE", "STRICT_PREV_REQUIRED", "ALREADY_SCANNED", "DEFECT_BLOCK", "UNEXPECTED"
    message: Optional[str] = None
    expected_prev: Optional[str] = None
    last_op: Optional[str] = None
    context: Optional[Dict[str, Any]] = None


class SequenceOfOpeationUtil:
    """
    Single source of truth for Sequence-of-Operation (SOP) validation.

    Public entry:
        validate_scan(production_item, operation, workstation, physical_cell, settings)

    Returns ValidationResult (no exception). Callers can decide whether to block or allow.
    """

    # --------------------------- Public API --------------------------- #

    @staticmethod
    def validate_scan(
        *,
        production_item: str,
        operation: str,
        workstation: str,
        physical_cell: str,
        settings: Dict[str, Any],
    ) -> ValidationResult:
        """
        Perform SOP validation:
        - Confirms operation exists in route (Operation Map).
        - If strict_operation_flow: enforce previous operation == last scanned op.
        - Optionally checks duplicate-scan-in-same-op/workstation (idempotency).
        - Returns a ValidationResult (no throwing).
        """
        try:
            # Resolve Production Item minimal fields
            pi = frappe.db.get_value(
                "Production Item",
                production_item,
                ["name", "tracking_order", "component", "last_scan_log", "tracking_status"],
                as_dict=True,
            )
            if not pi:
                return ValidationResult(
                    is_allowed=False,
                    code="UNEXPECTED",
                    message=_("Production Item not found: {0}").format(production_item),
                )

            opmap_rows = SequenceOfOpeationUtil._get_opmap_rows(pi.tracking_order, pi.component)
            if not opmap_rows:
                return ValidationResult(
                    is_allowed=False,
                    code="NOT_IN_ROUTE",
                    message=_("Operation Map not defined for order {0}{1}").format(
                        pi.tracking_order, f" / {pi.component}" if pi.component else ""
                    ),
                )

            # Check operation is on the route
            ops = {r["operation"] for r in opmap_rows if r.get("operation")}
            if operation not in ops:
                return ValidationResult(
                    is_allowed=False,
                    code="NOT_IN_ROUTE",
                    message=_("Operation {0} is not part of the Operation Map.").format(operation),
                )

            # Optional: duplicate protection within same op+workstation (still allow if you prefer – make configurable)
            if SequenceOfOpeationUtil._already_scanned_same_op_ws(production_item, operation, workstation):
                return ValidationResult(
                    is_allowed=False,
                    code="ALREADY_SCANNED",
                    message=_("This item already has a scan recorded for operation {0} at workstation {1}.").format(
                        operation, workstation
                    ),
                )

            # Strict sequence enforcement
            if int(settings.get("strict_operation_flow", 0)):
                expected_prev = SequenceOfOpeationUtil._prev_op_from_map(opmap_rows, operation)
                if expected_prev:
                    last_op = SequenceOfOpeationUtil._last_scanned_op(production_item)
                    LOG.info({
                        "event": "sop_strict_check",
                        "production_item": production_item,
                        "operation": operation,
                        "expected_prev": expected_prev,
                        "last_scanned": last_op,
                    })
                    if last_op != expected_prev:
                        # Provide guidance. Caller decides to block.
                        msg = _("Strict Operation Flow: please scan the expected previous operation first: {0}") \
                            .format(expected_prev)
                        return ValidationResult(
                            is_allowed=False,
                            code="STRICT_PREV_REQUIRED",
                            message=msg,
                            expected_prev=expected_prev,
                            last_op=last_op,
                        )

            # If you later support parallel branches or DAG, add here

            # Extra domain gates can be centralized here if desired (e.g., defect flow)
            # We only provide info back – caller can still layer additional checks.
            return ValidationResult(
                is_allowed=True,
                code="OK",
                message=None,
                context={"route_count": len(opmap_rows)},
            )

        except Exception as e:
            # Log and return a safe failure – caller will show message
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
                is_allowed=False,
                code="UNEXPECTED",
                message=_("Unexpected error during SOP validation. Please contact your supervisor."),
            )

    # --------------------------- Internal helpers --------------------------- #

    @staticmethod
    def _get_opmap_rows(tracking_order: str, component: Optional[str]) -> List[Dict[str, Any]]:
        """Fetch Operation Map rows. Prefer component-specific rows; fallback to generic."""
        # Try component-specific first (only if component is present)
        if component:
            rows = frappe.get_all(
                "Operation Map",
                filters={"parent": tracking_order, "component": component},
                fields=["operation", "next_operation", "sequence_no"],
                order_by="sequence_no asc",
            )
            if rows:
                return rows

        # Fallback: without component filter
        rows = frappe.get_all(
            "Operation Map",
            filters={"parent": tracking_order},
            fields=["operation", "next_operation", "sequence_no"],
            order_by="sequence_no asc",
        )
        return rows

    @staticmethod
    def _prev_op_from_map(map_rows: List[Dict[str, Any]], target_op: str) -> Optional[str]:
        """Find immediate previous op via next_operation backlinks, fallback to nearest lower sequence_no."""
        backlinks = {r.get("next_operation"): r.get("operation") for r in map_rows if r.get("next_operation")}
        if target_op in backlinks and backlinks[target_op]:
            return backlinks[target_op]

        seq = {r["operation"]: r.get("sequence_no") for r in map_rows if r.get("operation")}
        if target_op not in seq or seq[target_op] is None:
            return None
        tgt_seq = seq[target_op]
        lower_ops = [op for op, s in seq.items() if s is not None and s < tgt_seq]
        if not lower_ops:
            return None
        prev_seq = max(seq[o] for o in lower_ops)
        # return an op with that sequence number
        for op, s in seq.items():
            if s == prev_seq:
                return op
        return None

    @staticmethod
    def _last_scanned_op(production_item: str) -> Optional[str]:
        return frappe.db.get_value(
            "Item Scan Log",
            {"production_item": production_item},
            "operation",
            order_by="creation desc",
        )

    @staticmethod
    def _already_scanned_same_op_ws(production_item: str, operation: str, workstation: str) -> bool:
        """Idempotency check – adjust filters if you want to consider log_status, date ranges, etc."""
        exists = frappe.db.exists(
            "Item Scan Log",
            {
                "production_item": production_item,
                "operation": operation,
                "workstation": workstation,
                "log_status": ["!=", "Cancelled"],
            },
        )
        return bool(exists)


# --------------------------- Optional: cache clearing hooks --------------------------- #
def clear_opmap_cache_on_change(doc, method):
    """
    Hook this to Operation Map/Tracking Order updates to avoid using stale maps.
    Add in hooks.py:
        doc_events = {
            "Operation Map": {
                "on_update": "trackerx_live.trackerx_live.utils.sequence_of_operation.clear_opmap_cache_on_change",
                "after_insert": "trackerx_live.trackerx_live.utils.sequence_of_operation.clear_opmap_cache_on_change",
                "on_trash": "trackerx_live.trackerx_live.utils.sequence_of_operation.clear_opmap_cache_on_change",
            }
        }
    (Note: We didn't use @lru_cache here; if you add it, call .cache_clear() inside this.)
    """
    # If you wrap _get_opmap_rows with lru_cache, call cache_clear here.
    pass
