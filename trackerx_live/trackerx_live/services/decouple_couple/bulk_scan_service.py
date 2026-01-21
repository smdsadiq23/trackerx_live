from __future__ import annotations

import frappe
from frappe import _

from trackerx_live.trackerx_live.services.decouple_couple.context import DecoupleCoupleContext
from trackerx_live.trackerx_live.utils.cell_operator_ws_util import get_cell_operator_by_ws
from trackerx_live.trackerx_live.utils.sequence_of_operation import (
    SequenceOfOpeationUtil,
    ValidationResult,
)


class BulkScanDecoupleService:
    """
    INITIATE / VALIDATE engine for Unlink / Link.

    Payload contract (FINAL):
    {
        wsId: str,
        bundleTag: str,
        unitTags: list[str]
    }

    Behaviour:
    - Bundle tag MUST exist & be active
    - Unit tags MAY be new (not activated)
    - No DB mutation here
    - Response structure MUST NOT CHANGE
    """

    # ------------------------------------------------------------------
    # Public entry
    # ------------------------------------------------------------------

    def process_input(self, ctx: DecoupleCoupleContext) -> DecoupleCoupleContext:
        """
        Java parity:
          BulkScanDecoupleEOLServiceImpl.processInput()

        Used by:
          - initiate_unlink_link
          - validate_unlink_link
        """

        if not ctx.bundle_tag:
            frappe.throw(_("Bundle tag is required"))

        unit_tags = ctx.unit_tags or []

        # ------------------------------------------------------------
        # 1️⃣ Resolve bundle Production Item ONLY
        # ------------------------------------------------------------
        bundle_pi = self._get_bundle_pi(ctx.bundle_tag)

        # ------------------------------------------------------------
        # 2️⃣ SOP validation (READ-ONLY, same as scan_item)
        # ------------------------------------------------------------
        self._validate_sop(bundle_pi, ctx)

        # ------------------------------------------------------------
        # 3️⃣ Validate unit tags (pure input validation)
        # ------------------------------------------------------------
        self._validate_unit_tags(unit_tags)

        bundle_qty = bundle_pi["quantity"]
        unit_scanned = len(unit_tags)

        # ------------------------------------------------------------
        # 4️⃣ Build component response (structure preserved)
        # ------------------------------------------------------------
        component = self._build_component_response(
            bundle_pi=bundle_pi,
            unit_tags=unit_tags,
            ctx=ctx,
        )

        ctx.decouple_couple_input = {
            "components": [component],
            "scanCompleted": unit_scanned == bundle_qty,
        }

        ctx.scraping_required = False
        ctx.minimum_bundle_quantity = bundle_qty

        return ctx

    # ------------------------------------------------------------------
    # SOP validation
    # ------------------------------------------------------------------

    def _validate_sop(self, bundle_pi: dict, ctx: DecoupleCoupleContext):
        ws_info = get_cell_operator_by_ws(ctx.ws_id)
        if not ws_info:
            frappe.throw(_("No operation mapped for workstation {0}").format(ctx.ws_id))

        ws_info = ws_info[0]
        operation = ws_info["operation_name"]
        physical_cell = ws_info["cell_id"]

        try:
            s = frappe.get_single("TrackerX Live Settings")
            settings = {
                "strict_operation_flow": int(s.strict_operation_flow or 0),
                "auto_adjust_intermediate_operation": int(
                    s.auto_adjust_intermediate_operation or 0
                ),
            }
        except Exception:
            settings = {"strict_operation_flow": 0, "auto_adjust_intermediate_operation": 0}

        verdict: ValidationResult = SequenceOfOpeationUtil.validate_scan(
            production_item=bundle_pi["name"],
            operation=operation,
            workstation=ctx.ws_id,
            physical_cell=physical_cell,
            settings=settings,
        )

        if not verdict.is_allowed:
            frappe.throw(verdict.message or _("Unlink / Link not allowed at this step"))

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------

    def _validate_unit_tags(self, unit_tags: list[str]):
        if not unit_tags:
            return

        if len(unit_tags) != len(set(unit_tags)):
            frappe.throw(_("Duplicate unit tags detected"))

        # Unit tags must NOT already be active anywhere
        existing_tags = frappe.get_all(
            "Tracking Tag",
            filters={"tag_number": ["in", unit_tags]},
            fields=["name", "tag_number"],
        )

        if not existing_tags:
            return

        active_maps = frappe.get_all(
            "Production Item Tag Map",
            filters={
                "tracking_tag": ["in", [r["name"] for r in existing_tags]],
                "is_active": 1,
            },
            fields=["tracking_tag"],
        )

        if active_maps:
            used = []
            for m in active_maps:
                for r in existing_tags:
                    if r["name"] == m["tracking_tag"]:
                        used.append(r["tag_number"])

            if used:
                frappe.throw(
                    _("Unit tag(s) already in use: {0}. Please scan unused unit tags.")
                    .format(", ".join(sorted(set(used))))
                )

    # ------------------------------------------------------------------
    # Response builder (Android contract)
    # ------------------------------------------------------------------

    def _build_component_response(
        self,
        *,
        bundle_pi: dict,
        unit_tags: list[str],
        ctx: DecoupleCoupleContext,
    ) -> dict:
        component_name = frappe.get_value(
            "Tracking Component",
            bundle_pi["component"],
            "component_name",
        )

        total_required = bundle_pi["quantity"]
        already_scanned = 1 + len(unit_tags)
        pending = max(total_required - len(unit_tags), 0)

        return {
            "componentId": bundle_pi["component"],
            "componentName": component_name,

            "totalTags": total_required + 1,  # bundle + units
            "alreadyScanned": already_scanned,
            "pending": pending,

            "scannedTags": [ctx.bundle_tag] + unit_tags,

            "productionUnits": [
                {
                    "tag": bundle_pi["tracking_tag"],
                    "quantity": bundle_pi["quantity"],
                    "productionItemNumber": bundle_pi["production_item_number"],
                    "productionItemName": bundle_pi["name"],
                    "productionType": bundle_pi["type"],
                }
            ],

            "totalUnits": bundle_pi["quantity"],
        }

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------

    def _get_bundle_pi(self, bundle_tag: str) -> dict:
        tag_id = frappe.db.get_value(
            "Tracking Tag",
            {"tag_number": bundle_tag},
            "name",
        )

        if not tag_id:
            frappe.throw(_("Invalid bundle tag"))

        pi = frappe.db.get_value(
            "Production Item",
            {"tracking_tag": tag_id},
            [
                "name",
                "component",
                "quantity",
                "production_item_number",
                "tracking_tag",
                "type",
                "status",
                "tracking_order",
                "bundle_configuration",
            ],
            as_dict=True,
        )

        if not pi:
            frappe.throw(_("Bundle tag is not mapped to any Production Item"))

        # Must be MAIN component bundle
        is_main = frappe.db.get_value(
            "Tracking Component",
            pi["component"],
            "is_main",
        )

        if not is_main or pi["quantity"] <= 1:
            frappe.throw(_("Unlink / Link allowed only for MAIN bundle items"))

        return pi
