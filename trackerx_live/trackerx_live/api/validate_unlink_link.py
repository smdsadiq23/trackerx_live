from __future__ import annotations

import time
import frappe
from frappe import _

from trackerx_live.trackerx_live.services.decouple_couple.context import DecoupleCoupleContext
from trackerx_live.trackerx_live.services.decouple_couple.workflow_engine import (
    DecoupleCoupleWorkflowEngine,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_request_json():
    try:
        return frappe.request.get_json() or {}
    except Exception:
        return dict(frappe.local.form_dict or {})


def _success_response(data: dict, message: str):
    return {
        "data": data,
        "code": 1000,
        "status": "OK",
        "message": message,
        "timestamp": int(time.time() * 1000),
    }


def _error_response(message: str, code: int = 400):
    return {
        "data": None,
        "code": code,
        "status": "ERROR",
        "message": message,
        "timestamp": int(time.time() * 1000),
    }


# ---------------------------------------------------------------------------
# API: VALIDATE UNLINK / LINK
# ---------------------------------------------------------------------------

@frappe.whitelist()
def validate_unlink_link():
    """
    VALIDATE Unlink / Link

    Behaviour (Java parity):
      - SAME logic as INITIATE
      - Re-validates SOP + bundle + unit tags
      - No DB mutation
      - Response structure MUST NOT CHANGE
    """

    try:
        body = _get_request_json()

        ws_id = body.get("wsId")
        bundle_tag = body.get("bundleTag")
        unit_tags = body.get("unitTags") or []

        # -----------------------------
        # Input validation
        # -----------------------------
        if not ws_id:
            frappe.throw(_("Workstation (wsId) is mandatory"))

        if not bundle_tag:
            frappe.throw(_("Bundle tag is mandatory"))

        if not isinstance(unit_tags, list):
            frappe.throw(_("unitTags must be a list"))

        # -----------------------------
        # Build context (NEW contract)
        # -----------------------------
        ctx = DecoupleCoupleContext(
            ws_id=ws_id,
            bundle_tag=bundle_tag,
            unit_tags=unit_tags,
        )

        # -----------------------------
        # Engine VALIDATE (alias of INITIATE)
        # -----------------------------
        engine = DecoupleCoupleWorkflowEngine()
        ctx = engine.validate(ctx)

        # -----------------------------
        # RESPONSE STRUCTURE (unchanged)
        # -----------------------------
        data = {
            "inputRfid": bundle_tag,  # Android still expects this field
            "wsId": ws_id,
            "decoupleCoupleInput": ctx.decouple_couple_input,
            "decoupleCoupleOutput": None,
            "scrapingRequired": ctx.scraping_required,
            "minimumBundleQuantity": ctx.minimum_bundle_quantity,
        }

        frappe.response.update(
            _success_response(
                data=data,
                message=_("Validate Unlink / Link successful"),
            )
        )
        return

    except frappe.ValidationError as e:
        frappe.local.response.http_status_code = 400
        frappe.response.update(_error_response(str(e), 400))
        return

    except Exception:
        frappe.log_error(
            frappe.get_traceback(),
            "Validate Unlink / Link API Error",
        )
        frappe.local.response.http_status_code = 500
        frappe.response.update(
            _error_response(_("Unexpected error during Unlink / Link validation"), 500)
        )
        return
