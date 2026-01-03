# trackerx_live/trackerx_live/api/unlink_link_ws.py
#
# Unlink Link (Decouple/Couple) APIs for TrackerX Live (Frappe).
#
# This module mimics the Java DecoupleCoupleWS REST controller behaviour:
#
#   /rest/decouple-couple/initiate  → unlink_link_initiate_api
#   /rest/decouple-couple/validate  → unlink_link_validate_api
#   /rest/decouple-couple/submit    → unlink_link_submit_api
#   /rest/decouple-couple/cancel    → unlink_link_cancel_api
#
# Response shape is aligned with Java's UIResponse:
#   {
#     "data": ...,
#     "code": 200,
#     "message": "Some message",
#     "status": "SUCCESS" | "ERROR",
#     "timestamp": "2025-01-01T12:34:56.789012"
#   }
#
# Business logic:
#   - _initiate_unlink_link_core: scan tags, group by component, compute pending.
#   - _submit_unlink_link_core:  convert bundle → single-unit Production Items.
#   - _cancel_unlink_link_core:  best-effort rollback of submit using payload.
#
# REST endpoints:
#   /api/method/trackerx_live.trackerx_live.api.unlink_link_ws.unlink_link_initiate_api
#   /api/method/trackerx_live.trackerx_live.api.unlink_link_ws.unlink_link_validate_api
#   /api/method/trackerx_live.trackerx_live.api.unlink_link_ws.unlink_link_submit_api
#   /api/method/trackerx_live.trackerx_live.api.unlink_link_ws.unlink_link_cancel_api
#

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import frappe
from frappe import _
from frappe.utils import now_datetime

from trackerx_live.trackerx_live.utils.cell_operator_ws_util import (
    get_cell_operator_by_ws,
    validate_workstation_for_supported_operation,
)
from trackerx_live.trackerx_live.utils.operation_map_util import OperationMapManager
from trackerx_live.trackerx_live.api.activation import _reserve_pi_numbers


# ---------------------------------------------------------------------------
# UIResponse-style helpers (mirror of Java UIResponse)
# ---------------------------------------------------------------------------


def _build_success_response(data: Any, message: str) -> Dict[str, Any]:
    """
    Build a success response equivalent to Java's UIResponse<T>.

    Java fields:
      - data
      - code
      - message
      - status
      - timestamp
    """
    return {
        "data": data,
        "code": 200,  # Equivalent to GeneralConstants.VALID / HTTP 200
        "message": message,
        "status": "SUCCESS",
        "timestamp": now_datetime().isoformat(),
    }


def _build_error_response(message: str, code: int = 400) -> Dict[str, Any]:
    """
    Build an error response roughly equivalent to UIErrorMessage / UIResponse error.
    """
    return {
        "data": None,
        "code": code,
        "message": message,
        "status": "ERROR",
        "timestamp": now_datetime().isoformat(),
    }


def _get_request_json() -> Dict[str, Any]:
    """
    Helper to safely read request JSON, both for GET/POST/PUT calls.
    """
    try:
        return frappe.request.get_json() or {}
    except Exception:
        # Fallback: query params
        return dict(frappe.local.form_dict or {})


# ---------------------------------------------------------------------------
# Core engine: INITIATE (Unlink Link)
# ---------------------------------------------------------------------------


def _initiate_unlink_link_core(
    *,
    tags: List[str],
    workstation: str,
    device_id: Optional[str] = None,
    forcefully: bool = False,
) -> Dict[str, Any]:
    """
    Core INITIATE logic (domain data only, no UIResponse envelope).

    Behaviour (high-level, aligned with Java Decouple/Couple INITIATE):
      - Validates workstation and resolves the current operation.
      - For each tag:
          * checks it's an activated Tracking Tag
          * fetches the linked Production Item
      - Groups by component into:
          {
            componentId, componentName,
            tags: [...],
            production_units: [...],
            totalTags, alreadyScanned, pending, total_units
          }
      - Computes scan_complete flag based on totalTags vs alreadyScanned.

    IMPORTANT:
      - We do *not* enforce "final operation only" here.
      - Any valid operation where Unlink Link is allowed (via workstation
        configuration + SOP) can be used, similar to the Java flow.
    """
    if not tags:
        frappe.throw(_("Please provide at least one tag_number"), frappe.ValidationError)

    # Validate workstation and resolve current operation
    ws_info_list = get_cell_operator_by_ws(workstation)
    if not ws_info_list:
        frappe.throw(
            _("No operation/cell mapped for workstation {0}").format(workstation),
            frappe.ValidationError,
        )
    ws_info = ws_info_list[0]
    current_operation = ws_info["operation_name"]

    validate_workstation_for_supported_operation(
        workstation=workstation,
        operation=current_operation,
        api_source="Unlink Link",
    )

    response: Dict[str, Any] = {
        "workstation": workstation,
        "device_id": device_id,
        "input": {
            "tags": tags,
            "components": [],
            "forcefully": forcefully,
            "scan_complete": False,
        },
        # "output" will be populated only on submit/forcefully logic, not here
    }

    component_map: Dict[str, Dict[str, Any]] = {}

    # Optional route-awareness via Operation Map; we *do not* enforce final op.
    op_map_mgr = OperationMapManager()

    # Build initial component map
    for tag_number in tags:
        try:
            tag_id = frappe.get_value("Tracking Tag", {"tag_number": tag_number}, "name")
            if not tag_id:
                frappe.throw(
                    _("Invalid tag! This tag is not activated: {0}").format(tag_number),
                    frappe.ValidationError,
                )

            prod_item = frappe.get_value(
                "Production Item",
                {"tracking_tag": tag_id},
                [
                    "name",
                    "component",
                    "production_item_number",
                    "quantity",
                    "type",
                    "status",
                    "tracking_order",
                    "tracking_tag",
                ],
                as_dict=True,
            )
            if not prod_item:
                frappe.throw(
                    _("No Production Item found for tag: {0}").format(tag_number),
                    frappe.ValidationError,
                )

            # Optional: ensure current operation exists somewhere in route.
            try:
                op_map = op_map_mgr.get_operation_map(prod_item.tracking_order)
                if hasattr(op_map, "has_operation") and not op_map.has_operation(
                    current_operation, prod_item.component
                ):
                    frappe.throw(
                        _(
                            "Operation {0} is not part of the Operation Map "
                            "for Tracking Order {1} / component {2}."
                        ).format(
                            current_operation,
                            prod_item.tracking_order,
                            prod_item.component,
                        ),
                        frappe.ValidationError,
                    )
            except Exception:
                # If OperationMapManager/has_operation fails, we don't block INITIATE.
                frappe.log_error(
                    frappe.get_traceback(),
                    "Unlink Link INITIATE: route check failed but ignored",
                )

            comp_id = prod_item.component
            comp_name = frappe.get_value("Tracking Component", comp_id, "component_name")

            if comp_id not in component_map:
                component_map[comp_id] = {
                    "componentId": comp_id,
                    "componentName": comp_name,
                    "tags": [],
                    "production_units": [],
                    "totalTags": 0,        # filled later
                    "alreadyScanned": 0,   # filled later
                    "pending": 0,          # filled later
                    "total_units": 0,      # sum of quantities across tags
                }

            component_map[comp_id]["tags"].append(tag_number)
            component_map[comp_id]["production_units"].append(
                {
                    "tag": tag_number,
                    "quantity": prod_item.quantity,
                    "production_type": prod_item.type,
                    "production_item_number": prod_item.production_item_number,
                    "production_item_name": prod_item.name,
                }
            )
            component_map[comp_id]["total_units"] += (prod_item.quantity or 0) or 0

        except Exception:
            frappe.log_error(frappe.get_traceback(), f"Error processing tag {tag_number}")
            raise

    # Compute totalTags + dynamic adjustment (same logic as earlier)
    for comp in component_map.values():
        comp["totalTags"] = len(comp["tags"])

    if component_map:
        max_units = max(comp["total_units"] for comp in component_map.values())
        # If some components have fewer units than others, they conceptually
        # need one more tag to complete scan.
        for comp in component_map.values():
            if comp["total_units"] < max_units:
                comp["totalTags"] += 1

    # Compute alreadyScanned / pending / scan_complete
    scan_complete = True
    for comp in component_map.values():
        comp["alreadyScanned"] = len(comp["tags"])
        comp["pending"] = comp["totalTags"] - comp["alreadyScanned"]
        if comp["pending"] > 0:
            scan_complete = False

    response["input"]["components"] = list(component_map.values())
    response["input"]["scan_complete"] = scan_complete

    return response


# ---------------------------------------------------------------------------
# Core engine: SUBMIT
# ---------------------------------------------------------------------------


def _submit_unlink_link_core(decouple_payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Perform the actual Unlink Link (Decouple → Couple) operation.
    """

    def _normalize_tag_list(raw) -> List[str]:
        """Handle tags coming as list, single string, or JSON string '["A","B"]'."""
        if raw is None:
            return []
        # Already a list
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if str(x).strip()]
        # String – maybe JSON, maybe single tag
        if isinstance(raw, str):
            s = raw.strip()
            if not s:
                return []
            if s.startswith("["):
                try:
                    parsed = json.loads(s)
                    if isinstance(parsed, list):
                        return [str(x).strip() for x in parsed if str(x).strip()]
                except Exception:
                    # fall back to treating as single tag
                    pass
            return [s]
        # Fallback
        try:
            return [str(x).strip() for x in list(raw) if str(x).strip()]
        except TypeError:
            return [str(raw).strip()]

    # --- Basic inputs ---
    workstation = decouple_payload.get("workstation") or decouple_payload.get("work_station")
    device_id = decouple_payload.get("device_id") or decouple_payload.get("deviceId")
    forcefully = bool(
        (decouple_payload.get("input") or {}).get("forcefully")
        or decouple_payload.get("forcefully")
        or False
    )

    if not workstation:
        frappe.throw(_("workstation is mandatory for Unlink Link submit"))

    # Normalise tags (can come from root or input.tags)
    raw_tags = None
    if "input" in decouple_payload:
        raw_tags = (decouple_payload["input"] or {}).get("tags")
    if raw_tags is None:
        raw_tags = decouple_payload.get("tags")

    # Explicit bundle/unit tags (may also be JSON strings)
    explicit_bundle_tag = None
    raw_explicit_unit_tags: Optional[Any] = None

    if "input" in decouple_payload:
        explicit_bundle_tag = (decouple_payload["input"] or {}).get("bundle_tag")
        raw_explicit_unit_tags = (decouple_payload["input"] or {}).get("unit_tags")
    if not explicit_bundle_tag:
        explicit_bundle_tag = decouple_payload.get("bundle_tag")
    if raw_explicit_unit_tags is None:
        raw_explicit_unit_tags = decouple_payload.get("unit_tags")

    tags: List[str] = _normalize_tag_list(raw_tags)
    explicit_unit_tags: List[str] = _normalize_tag_list(raw_explicit_unit_tags)

    # Merge explicit fields if provided
    if explicit_bundle_tag and explicit_bundle_tag not in tags:
        tags.insert(0, explicit_bundle_tag)
    if explicit_unit_tags:
        for t in explicit_unit_tags:
            if t not in tags:
                tags.append(t)

    tags = [t for t in (tags or []) if t]  # drop blanks

    if not tags:
        frappe.throw(_("Please provide at least one tag for Unlink Link"), frappe.ValidationError)

    # --- Identify bundle PI + unit tags ---
    bundle_pi = None
    bundle_tag_no: Optional[str] = None
    unit_tags: List[str] = []
    invalid_tags: List[str] = []

    for tag_no in tags:
        tag_id = frappe.db.get_value("Tracking Tag", {"tag_number": tag_no}, "name")
        if not tag_id:
            invalid_tags.append(tag_no)
            continue

        # Active tag mapping?
        pi_name = frappe.db.get_value(
            "Production Item Tag Map",
            {"tracking_tag": tag_id, "is_active": 1},
            "production_item",
        )

        if pi_name:
            # Tag already linked → treat as bundle PI
            pi_doc = frappe.get_doc("Production Item", pi_name)
            if bundle_pi and bundle_pi.name != pi_doc.name:
                frappe.throw(
                    _(
                        "Multiple bundle Production Items detected for Unlink Link "
                        "(tags map to {0} and {1}). Please process one bundle at a time."
                    ).format(bundle_pi.name, pi_doc.name),
                    frappe.ValidationError,
                )
            bundle_pi = pi_doc
            bundle_tag_no = tag_no
        else:
            # Free tag → candidate unit tag
            unit_tags.append(tag_no)

    if invalid_tags:
        frappe.throw(
            _("Invalid tag number(s): {0}").format(", ".join(invalid_tags)),
            frappe.ValidationError,
        )

    if explicit_bundle_tag:
        # If caller explicitly specified bundle_tag, trust that selection
        bundle_tag_no = explicit_bundle_tag

    if not bundle_pi or not bundle_tag_no:
        frappe.throw(
            _(
                "No bundle Production Item found for the provided tags. "
                "At least one tag must already be mapped to a Production Item."
            ),
            frappe.ValidationError,
        )

    if explicit_unit_tags:
        # Override derived unit_tags if caller explicitly provided
        unit_tags = explicit_unit_tags

    if not unit_tags:
        frappe.throw(
            _("Please provide at least one unit tag (apart from bundle tag) for Unlink Link"),
            frappe.ValidationError,
        )

    bundle_qty = bundle_pi.quantity or 0
    if bundle_qty <= 0:
        frappe.throw(
            _("Bundle Production Item {0} has invalid quantity ({1})").format(bundle_pi.name, bundle_qty),
            frappe.ValidationError,
        )

    if len(unit_tags) != bundle_qty and not forcefully:
        frappe.throw(
            _(
                "Unit tag count ({0}) must be equal to bundle quantity ({1}) for Unlink Link. "
                "Pass forcefully=true to override this check."
            ).format(len(unit_tags), bundle_qty),
            frappe.ValidationError,
        )

    # Reserve Production Item numbers for the new unit items (same logic as Activation)
    reserved_numbers = _reserve_pi_numbers(bundle_pi.tracking_order, len(unit_tags))
    if not reserved_numbers or len(reserved_numbers) < len(unit_tags):
        frappe.throw(
            _("Could not reserve enough Production Item numbers for Unlink Link"),
            frappe.ValidationError,
        )

    # --- Resolve workstation context (operation, physical cell) ---
    ws_info_list = get_cell_operator_by_ws(workstation)
    if not ws_info_list:
        frappe.throw(
            _("No operation/cell mapped for workstation {0}").format(workstation),
            frappe.ValidationError,
        )
    ws_info = ws_info_list[0]
    current_operation = ws_info.get("operation_name") or bundle_pi.current_operation
    physical_cell = ws_info.get("physical_cell") or getattr(bundle_pi, "physical_cell", None)

    # --- Create unit PIs + map tags + create Switch Logs & scan logs ---
    unit_results: List[Dict[str, Any]] = []
    bundle_prev_status = bundle_pi.status or ""

    for idx, utag in enumerate(unit_tags):
        tag_id = frappe.db.get_value("Tracking Tag", {"tag_number": utag}, "name")
        if not tag_id:
            # Should not happen after first pass, but keep a guard
            frappe.throw(_("Invalid unit tag number: {0}").format(utag), frappe.ValidationError)

        # Ensure tag is not already actively mapped
        existing_map = frappe.db.exists(
            "Production Item Tag Map",
            {"tracking_tag": tag_id, "is_active": 1},
        )
        if existing_map:
            frappe.throw(
                _("Unit tag {0} is already linked to a Production Item").format(utag),
                frappe.ValidationError,
            )

        prod_item_number = reserved_numbers[idx]

        # 1) New Production Item (qty = 1) cloned from bundle PI
        new_pi = frappe.get_doc(
            {
                "doctype": "Production Item",
                "tracking_order": bundle_pi.tracking_order,
                "bundle_configuration": getattr(bundle_pi, "bundle_configuration", None),
                "component": bundle_pi.component,
                "size": getattr(bundle_pi, "size", None),
                "quantity": 1,
                "production_item_number": prod_item_number,  # <-- REQUIRED
                "type": bundle_pi.type,
                "status": bundle_pi.status,
                "current_operation": current_operation,
                "next_operation": bundle_pi.next_operation,
                "current_workstation": workstation or bundle_pi.current_workstation,
                "next_workstation": bundle_pi.next_workstation,
                "physical_cell": physical_cell,
                "tracking_tag": tag_id,
                "source": "Unlink Link",
                "tracking_status": "Active",
                "unlinked_source": "Unlink Link",
                "device_id": device_id or getattr(bundle_pi, "device_id", None),  # <-- REQUIRED
            }
        )
        new_pi.insert(ignore_permissions=True)

        # 2) Active Production Item Tag Map
        pitm = frappe.get_doc(
            {
                "doctype": "Production Item Tag Map",
                "production_item": new_pi.name,
                "tracking_tag": tag_id,
                "is_active": 1,
                "activated_source": "Tag Switch",
                "linked_on": now_datetime(),
            }
        )
        pitm.insert(ignore_permissions=True)

        # 3) Switch Log (Bundle → Single Unit)
        switch_log_doc = frappe.get_doc(
            {
                "doctype": "Switch Log",
                "switch_type": "Bundle to Single Unit",
                "switched_on": now_datetime(),
                "switched_by": frappe.session.user,
                "from_production_items": [{"production_item": bundle_pi.name}],
                "to_production_items": [{"production_item": new_pi.name}],
            }
        )
        switch_log_doc.insert(ignore_permissions=True)

        # 4) Item Scan Log entry for the new unit PI
        scan_log = frappe.get_doc(
            {
                "doctype": "Item Scan Log",
                "production_item": new_pi.name,
                "tracking_tag": tag_id,
                "operation": current_operation,
                "workstation": workstation,
                "physical_cell": physical_cell,
                "status": "Unlink Link",
                "log_status": "Completed",
                "log_type": "Auto",
                "scan_time": now_datetime(),
                "scanned_by": frappe.session.user,
                "quantity": 1,
                "device_id": device_id,
            }
        )
        scan_log.insert(ignore_permissions=True)

        unit_results.append(
            {
                "tag": utag,
                "tracking_tag": tag_id,
                "production_item": new_pi.name,
                "production_item_number": prod_item_number,
                "switch_log": switch_log_doc.name,
                "scan_log": scan_log.name,
            }
        )

    # 5) Deactivate bundle tag mapping + mark bundle PI status
    bundle_tracking_tag = frappe.db.get_value(
        "Tracking Tag", {"tag_number": bundle_tag_no}, "name"
    )
    if bundle_tracking_tag:
        for pitm_name in frappe.get_all(
            "Production Item Tag Map",
            filters={
                "production_item": bundle_pi.name,
                "tracking_tag": bundle_tracking_tag,
                "is_active": 1,
            },
            pluck="name",
        ):
            frappe.db.set_value(
                "Production Item Tag Map",
                pitm_name,
                {
                    "is_active": 0,
                    "deactivated_source": "Unlink Link",
                },
                update_modified=False,
            )

    # Mark bundle PI as Unlink Link Scrap (keeps travel history rooted on bundle PI)
    frappe.db.set_value(
        "Production Item",
        bundle_pi.name,
        {
            "status": "Unlink Link Scrap",
        },
        update_modified=False,
    )

    frappe.db.commit()

    return {
        "bundle_production_item": bundle_pi.name,
        "bundle_previous_status": bundle_prev_status,
        "bundle_tag": bundle_tag_no,
        "bundle_quantity": bundle_qty,
        "workstation": workstation,
        "device_id": device_id,
        "forcefully": forcefully,
        "unit_items": unit_results,
    }


# ---------------------------------------------------------------------------
# Core engine: CANCEL
# ---------------------------------------------------------------------------


def _cancel_unlink_link_core(decouple_payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Best-effort CANCEL of an Unlink Link transaction.

    Expected payload:

      Either just the core dict returned by _submit_unlink_link_core(...):

        {
          "bundle_production_item": "...",
          "bundle_previous_status": "...",   # optional but recommended
          "bundle_tag": "...",
          "unit_items": [
             {
               "tag": "U1",
               "tracking_tag": "<TagDoc>",
               "production_item": "<PI>"
             },
             ...
          ]
        }

      Or a full UIResponse from submit:

        {
          "data": {
             ... same as above ...
          },
          "code": 200,
          "status": "SUCCESS",
          ...
        }

    Behaviour:

      - Deactivate active Production Item Tag Map records for each unit PI.
      - Reactivate the original bundle tag mapping (if found with
        deactivated_source = "Unlink Link").
      - Restore bundle Production Item status if bundle_previous_status
        is present; otherwise, leave as-is.
      - Does *not* delete unit Production Items or logs; they remain as
        historical records of an Unlink Link attempt that was cancelled.
    """
    # Support payload being either UIResponse or raw data
    core = decouple_payload.get("data") if isinstance(decouple_payload, dict) and "data" in decouple_payload else decouple_payload

    bundle_pi_name = core.get("bundle_production_item")
    bundle_prev_status = core.get("bundle_previous_status")
    bundle_tag_no = core.get("bundle_tag")
    unit_items = core.get("unit_items") or []

    if not bundle_pi_name or not bundle_tag_no:
        frappe.throw(
            _(
                "Cancel Unlink Link requires bundle_production_item and bundle_tag "
                "in the payload (or inside data)."
            ),
            frappe.ValidationError,
        )

    # 1) Deactivate unit tag mappings
    unit_pi_names = []
    for u in unit_items:
        pi_name = u.get("production_item")
        tag_id = u.get("tracking_tag")
        if not pi_name or not tag_id:
            continue

        unit_pi_names.append(pi_name)

        # Deactivate all active tag maps for this unit PI + tag
        for pitm_name in frappe.get_all(
            "Production Item Tag Map",
            filters={"production_item": pi_name, "tracking_tag": tag_id, "is_active": 1},
            pluck="name",
        ):
            frappe.db.set_value(
                "Production Item Tag Map",
                pitm_name,
                {
                    "is_active": 0,
                    "deactivated_source": "Unlink Link Cancel",
                },
                update_modified=False,
            )

    # 2) Reactivate bundle mapping
    bundle_tracking_tag = frappe.db.get_value(
        "Tracking Tag", {"tag_number": bundle_tag_no}, "name"
    )
    if bundle_tracking_tag:
        # First try exact deactivated_source = "Unlink Link"
        pitm_names = frappe.get_all(
            "Production Item Tag Map",
            filters={
                "production_item": bundle_pi_name,
                "tracking_tag": bundle_tracking_tag,
                "is_active": 0,
                "deactivated_source": "Unlink Link",
            },
            pluck="name",
        )
        # If none found, fall back to any inactive PITM for this bundle+tag
        if not pitm_names:
            pitm_names = frappe.get_all(
                "Production Item Tag Map",
                filters={
                    "production_item": bundle_pi_name,
                    "tracking_tag": bundle_tracking_tag,
                    "is_active": 0,
                },
                pluck="name",
            )

        for pitm_name in pitm_names:
            frappe.db.set_value(
                "Production Item Tag Map",
                pitm_name,
                {
                    "is_active": 1,
                    "deactivated_source": "",
                },
                update_modified=False,
            )

    # 3) Restore bundle PI status if previous status is known
    if bundle_prev_status:
        frappe.db.set_value(
            "Production Item",
            bundle_pi_name,
            {"status": bundle_prev_status},
            update_modified=False,
        )

    frappe.db.commit()

    return {
        "bundle_production_item": bundle_pi_name,
        "bundle_tag": bundle_tag_no,
        "unit_items_cancelled": unit_pi_names,
        "bundle_status_restored_to": bundle_prev_status,
    }


# ---------------------------------------------------------------------------
# Public API endpoints (Frappe @whitelist) – mirror Java DecoupleCoupleWS
# ---------------------------------------------------------------------------


@frappe.whitelist()
def unlink_link_initiate_api() -> Dict[str, Any]:
    """
    Equivalent to Java:
      @PutMapping("/initiate")
      public ResponseEntity<?> initiateDecoupleCouple(DecoupleCoupleUI ui, ...)

    Expects JSON like:
      {
        "tags": ["BUNDLE_TAG_1", "UNIT_TAG_1", "UNIT_TAG_2", ...],
        "workstation": "WS001",
        "device_id": "DEVICE_123",        # optional
        "forcefully": false               # optional
      }
    """
    try:
        body = _get_request_json() or {}

        raw_tags = body.get("tags") or body.get("tagNumbers") or body.get("tag_numbers")
        if isinstance(raw_tags, str):
            # Support single tag or JSON array as string
            try:
                if raw_tags.strip().startswith("["):
                    tags = json.loads(raw_tags)
                else:
                    tags = [raw_tags]
            except Exception:
                tags = [raw_tags]
        else:
            tags = list(raw_tags or [])

        workstation = body.get("workstation") or body.get("work_station")
        device_id = body.get("device_id") or body.get("deviceId")
        forcefully = bool(body.get("forcefully") or False)

        if not workstation:
            frappe.throw(_("workstation is mandatory"), frappe.ValidationError)

        result = _initiate_unlink_link_core(
            tags=tags,
            workstation=workstation,
            device_id=device_id,
            forcefully=forcefully,
        )
        return _build_success_response(result, _("Initiate Unlink Link is successfull"))
    except frappe.ValidationError as e:
        frappe.local.response.http_status_code = 400
        return _build_error_response(str(e), code=400)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Unlink Link: initiate_api error")
        frappe.local.response.http_status_code = 500
        return _build_error_response(
            _("Unexpected error while initiating Unlink Link"), code=500
        )


@frappe.whitelist()
def unlink_link_validate_api() -> Dict[str, Any]:
    """
    Equivalent to Java:
      @PutMapping("/validate")
      public ResponseEntity<?> validateDecoupleCouple_V2(DecoupleCoupleUI ui, ...)

    For now, this simply re-runs the INITIATE logic (fresh validation) and
    returns the same payload, but you can extend this to include more
    advanced checks.

    Expected JSON shape is same as initiate.
    """
    try:
        body = _get_request_json() or {}

        raw_tags = body.get("tags") or body.get("tagNumbers") or body.get("tag_numbers")
        if isinstance(raw_tags, str):
            try:
                if raw_tags.strip().startswith("["):
                    tags = json.loads(raw_tags)
                else:
                    tags = [raw_tags]
            except Exception:
                tags = [raw_tags]
        else:
            tags = list(raw_tags or [])

        workstation = body.get("workstation") or body.get("work_station")
        device_id = body.get("device_id") or body.get("deviceId")
        forcefully = bool(body.get("forcefully") or False)

        if not workstation:
            frappe.throw(_("workstation is mandatory"), frappe.ValidationError)

        result = _initiate_unlink_link_core(
            tags=tags,
            workstation=workstation,
            device_id=device_id,
            forcefully=forcefully,
        )

        # If you want strict behaviour (no pending allowed when forcefully=False):
        if not forcefully and not result["input"].get("scan_complete"):
            # Mirror Java-style validation failure as ERROR response
            msg = _(
                "Unlink Link validation failed – not all required tags are scanned."
            )
            return _build_error_response(msg, code=422)

        return _build_success_response(result, _("Validate Unlink Link is successfull"))
    except frappe.ValidationError as e:
        frappe.local.response.http_status_code = 400
        return _build_error_response(str(e), code=400)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Unlink Link: validate_api error")
        frappe.local.response.http_status_code = 500
        return _build_error_response(
            _("Unexpected error while validating Unlink Link"), code=500
        )


@frappe.whitelist()
def unlink_link_submit_api() -> Dict[str, Any]:
    """
    Equivalent to Java:
      @PostMapping("/submit")
      public ResponseEntity<?> submitDecoupleCouple(DecoupleCoupleUI ui, ...)

    Expects JSON containing all data needed to actually perform Unlink Link.

    Example JSON (suggested):
      {
        "workstation": "WS001",
        "device_id": "DEV_123",
        "input": {
          "tags": [...],
          "components": [...],
          "forcefully": false,
          "scan_complete": true
        },
        "output": {
          "plan": [...],     # optional, up to your UI design
        }
      }
    """
    try:
        body = _get_request_json() or {}

        result = _submit_unlink_link_core(body)
        return _build_success_response(result, _("Submit Unlink Link is successfull"))
    except frappe.ValidationError as e:
        frappe.local.response.http_status_code = 400
        return _build_error_response(str(e), code=400)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Unlink Link: submit_api error")
        frappe.local.response.http_status_code = 500
        return _build_error_response(
            _("Unexpected error while submitting Unlink Link"), code=500
        )


@frappe.whitelist()
def unlink_link_cancel_api() -> Dict[str, Any]:
    """
    Equivalent to Java:
      @PostMapping("/cancel")
      public ResponseEntity<?> cancelDecoupleCouple(DecoupleCoupleUI ui, ...)

    Expects either:
      - The raw dict returned in data from submit, or
      - The entire UIResponse returned by submit (containing data).

    Example:
      {
        "data": {
          "bundle_production_item": "...",
          "bundle_previous_status": "...",
          "bundle_tag": "...",
          "unit_items": [...]
        }
      }
    """
    try:
        body = _get_request_json() or {}

        result = _cancel_unlink_link_core(body)
        return _build_success_response(result, _("Cancel Unlink Link is successfully"))
    except frappe.ValidationError as e:
        frappe.local.response.http_status_code = 400
        return _build_error_response(str(e), code=400)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Unlink Link: cancel_api error")
        frappe.local.response.http_status_code = 500
        return _build_error_response(
            _("Unexpected error while cancelling Unlink Link"), code=500
        )
