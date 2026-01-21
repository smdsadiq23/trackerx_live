from __future__ import annotations

import frappe
from frappe import _

from trackerx_live.trackerx_live.services.decouple_couple.context import DecoupleCoupleContext
from trackerx_live.trackerx_live.services.decouple_couple.workflow_engine import (
    DecoupleCoupleWorkflowEngine,
)


@frappe.whitelist()
def submit_unlink_link():
    """
    SUBMIT Unlink / Link
    FINAL step – DB MUTATION happens here
    """

    payload = frappe.request.get_json() or frappe.form_dict or {}

    ws_id = payload.get("wsId")
    bundle_tag = payload.get("bundleTag")
    unit_tags = payload.get("unitTags") or []

    # -----------------------------
    # HARD VALIDATION (never trust UI)
    # -----------------------------
    if not ws_id:
        frappe.throw(_("Workstation (wsId) is required"))

    if not bundle_tag:
        frappe.throw(_("Bundle tag is required"))

    if not isinstance(unit_tags, list) or not unit_tags:
        frappe.throw(_("unitTags must be a non-empty list"))

    # -----------------------------
    # Build context
    # -----------------------------
    ctx = DecoupleCoupleContext(
        ws_id=ws_id,
        bundle_tag=bundle_tag,
        unit_tags=unit_tags,
    )

    engine = DecoupleCoupleWorkflowEngine()

    # 🔒 RE-VALIDATE before submit
    ctx = engine.validate(ctx)

    if not ctx.decouple_couple_input.get("scanCompleted"):
        frappe.throw(
            _("Please complete scanning all unit tags before submit")
        )

    # -----------------------------
    # SUBMIT (atomic DB mutation)
    # -----------------------------
    ctx = engine.submit(ctx)

    return {
        "status": "OK",
        "code": 1200,
        "message": _("Unlink / Link submitted successfully"),
        "data": {
            "wsId": ws_id,
            "bundleTag": bundle_tag,
            "decoupleCoupleInput": ctx.decouple_couple_input,
            "decoupleCoupleOutput": ctx.decouple_couple_output,
            "scrapingRequired": ctx.scraping_required,
            "minimumBundleQuantity": ctx.minimum_bundle_quantity,
        },
    }
