from __future__ import annotations

import frappe
from frappe import _

from trackerx_live.trackerx_live.services.decouple_couple.context import DecoupleCoupleContext
from trackerx_live.trackerx_live.services.decouple_couple.bulk_scan_service import BulkScanDecoupleService
from trackerx_live.trackerx_live.utils.cell_operator_ws_util import get_cell_operator_by_ws
from trackerx_live.trackerx_live.api.activation import _reserve_pi_numbers


class DecoupleCoupleWorkflowEngine:
    """
    FINAL workflow engine for Unlink / Link

    Flow:
      INITIATE / VALIDATE  → BulkScanDecoupleService.process_input()
      SUBMIT               → bundle → unit split (DB mutation)
    """

    def __init__(self):
        self.bulk_scan_service = BulkScanDecoupleService()

    # ------------------------------------------------------------------
    # INITIATE / VALIDATE (same path, read-only)
    # ------------------------------------------------------------------

    def initiate(self, ctx: DecoupleCoupleContext) -> DecoupleCoupleContext:
        return self.bulk_scan_service.process_input(ctx)

    validate = initiate

    # ------------------------------------------------------------------
    # SUBMIT (DB mutation)
    # ------------------------------------------------------------------

    def submit(self, ctx: DecoupleCoupleContext) -> DecoupleCoupleContext:
        """
        Perform actual bundle → unit split.
        Atomic operation.
        """

        try:
            frappe.db.begin()

            # ----------------------------------------------------------
            # 1️⃣ Resolve bundle Tracking Tag → Production Item
            # ----------------------------------------------------------

            bundle_tag_id = frappe.db.get_value(
                "Tracking Tag",
                {"tag_number": ctx.bundle_tag},
                "name",
            )
            if not bundle_tag_id:
                frappe.throw(_("Invalid bundle tag"))

            bundle_pi_name = frappe.db.get_value(
                "Production Item",
                {"tracking_tag": bundle_tag_id},
                "name",
            )
            if not bundle_pi_name:
                frappe.throw(_("Invalid or inactive bundle tag"))

            bundle_pi_doc = frappe.get_doc("Production Item", bundle_pi_name)

            # Get bundle tag details to copy tag_type to unit tags
            bundle_tag_doc = frappe.get_doc("Tracking Tag", bundle_tag_id)
            bundle_tag_type = getattr(bundle_tag_doc, "tag_type", None)            

            # ----------------------------------------------------------
            # 2️⃣ Validate unit tag count
            # ----------------------------------------------------------

            unit_tags = ctx.unit_tags or []
            if len(unit_tags) != bundle_pi_doc.quantity:
                frappe.throw(
                    _("Scan exactly {0} unit tags to split this bundle")
                    .format(bundle_pi_doc.quantity)
                )

            # ----------------------------------------------------------
            # 3️⃣ Resolve workstation context
            # ----------------------------------------------------------

            ws_info = get_cell_operator_by_ws(ctx.ws_id)
            if not ws_info:
                frappe.throw(_("No operation mapped for workstation {0}").format(ctx.ws_id))

            ws_info = ws_info[0]
            operation = ws_info["operation_name"]
            physical_cell = ws_info["cell_id"]

            # ----------------------------------------------------------
            # 4️⃣ Reserve Production Item Numbers
            # ----------------------------------------------------------

            reserved_numbers = _reserve_pi_numbers(
                bundle_pi_doc.tracking_order,
                len(unit_tags),
            )

            if not reserved_numbers or len(reserved_numbers) != len(unit_tags):
                frappe.throw(_("Unable to reserve Production Item numbers"))

            created_units = []

            # ----------------------------------------------------------
            # 5️⃣ Create unit Production Items
            # ----------------------------------------------------------

            for idx, unit_tag in enumerate(unit_tags):

                # ---- Ensure Tracking Tag exists (create if NEW) ----
                unit_tag_id = frappe.db.get_value(
                    "Tracking Tag",
                    {"tag_number": unit_tag},
                    "name",
                )
                if not unit_tag_id:
                    unit_tag_doc = frappe.get_doc({
                        "doctype": "Tracking Tag",
                        "tag_number": unit_tag,
                        "tag_type": bundle_tag_type,
                        "activation_source": "App", # CHANGE THIS TO UNLINK LINK if required
                        "status": "Active",
                    })
                    unit_tag_doc.insert(ignore_permissions=True)
                    unit_tag_id = unit_tag_doc.name

                # ---- Create Production Item (MANDATORY FIELDS COPIED) ----
                pi_doc = frappe.get_doc({
                    "doctype": "Production Item",

                    # Identity
                    "production_item_number": reserved_numbers[idx],
                    "tracking_tag": unit_tag_id,
                    "tracking_order": bundle_pi_doc.tracking_order,
                    "bundle_configuration": bundle_pi_doc.bundle_configuration,
                    "component": bundle_pi_doc.component,

                    # Quantity / size
                    "quantity": 1,
                    "size": bundle_pi_doc.size,

                    # Operation context
                    "current_operation": bundle_pi_doc.current_operation,
                    "current_workstation": bundle_pi_doc.current_workstation,
                    "next_operation": bundle_pi_doc.next_operation,
                    "next_workstation": bundle_pi_doc.next_workstation,
                    "physical_cell": bundle_pi_doc.physical_cell,

                    # Device / type
                    "device_id": bundle_pi_doc.device_id,
                    "type": bundle_pi_doc.type,

                    # Status
                    "status": bundle_pi_doc.status,
                    "tracking_status": "Active",
                    "source": "Unlink Link",
                })
                pi_doc.insert(ignore_permissions=True)

                # ---- Map tag → Production Item ----
                frappe.get_doc({
                    "doctype": "Production Item Tag Map",
                    "production_item": pi_doc.name,
                    "tracking_tag": unit_tag_id,
                    "is_active": 1,
                    "linked_on": frappe.utils.now_datetime(),
                    "activated_source": "Tag Switch",
                }).insert(ignore_permissions=True)

                # ---- Switch Log (history linkage) ----
                frappe.get_doc({
                    "doctype": "Switch Log",
                    "switch_type": "Bundle to Single Unit",
                    "switched_on": frappe.utils.now_datetime(),
                    "switched_by": frappe.session.user,                                        
                    "from_production_items": [
                        {"production_item": bundle_pi_doc.name}
                    ],
                    "to_production_items": [
                        {"production_item": pi_doc.name}
                    ],
                }).insert(ignore_permissions=True)

                # ---- Auto Scan Log ----
                frappe.get_doc({
                    "doctype": "Item Scan Log",
                    "production_item": pi_doc.name,
                    "tracking_tag": unit_tag_id,
                    "operation": operation,
                    "workstation": ctx.ws_id,
                    "physical_cell": physical_cell,
                    "status": "Activated",
                    "log_status": "Completed",
                    "log_type": "Auto",
                    "quantity": 1,
                    "scan_time": frappe.utils.now_datetime(),
                    "scanned_by": frappe.session.user,                       
                }).insert(ignore_permissions=True)

                created_units.append({
                    "production_item": pi_doc.name,
                    "production_item_number": pi_doc.production_item_number,
                    "tag": unit_tag,
                })

            # ----------------------------------------------------------
            # 6️⃣ Deactivate bundle tag mapping
            # ----------------------------------------------------------

            frappe.db.set_value(
                "Production Item Tag Map",
                {
                    "production_item": bundle_pi_doc.name,
                    "tracking_tag": bundle_pi_doc.tracking_tag,
                    "is_active": 1,
                },
                {
                    "is_active": 0,
                    "deactivated_source": "Unlink Link",
                },
                update_modified=False,
            )

            # ----------------------------------------------------------
            # 7️⃣ Mark bundle as scrapped
            # ----------------------------------------------------------

            frappe.db.set_value(
                "Production Item",
                bundle_pi_doc.name,
                "status",
                "Unlink Link Scrap",
                update_modified=False,
            )

            frappe.db.commit()

            # ----------------------------------------------------------
            # 8️⃣ Output (structure preserved)
            # ----------------------------------------------------------

            ctx.decouple_couple_output = {
                "bundleProductionItem": bundle_pi_doc.name,
                "bundleQuantity": bundle_pi_doc.quantity,
                "unitItems": created_units,
            }

            return ctx

        except Exception:
            frappe.db.rollback()
            raise
