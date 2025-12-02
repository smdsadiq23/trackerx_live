# trackerx_live/scheduler/target_scheduler.py
from __future__ import annotations

import frappe
from frappe.utils import now_datetime, get_datetime, flt
from datetime import timedelta
import traceback
import logging

logger = frappe.logger("target_scheduler")
logger.setLevel(logging.INFO)

# WIP helpers
from trackerx_live.trackerx_live.api.live_dashboard import get_wip, get_cell_wip


# Prefer frappe.enqueue for background tasks
@frappe.whitelist()
def run_every_min():
    minute_from = now_datetime().replace(second=0, microsecond=0)
    minute_to = minute_from + timedelta(minutes=1)
    hour_from = minute_from.replace(minute=0)
    hour_to = hour_from + timedelta(hours=1)

    try:
        cells = frappe.get_all(
            "Physical Cell",
            fields=["name"],
            filters=[["name", "!=", "QR/Barcode Cut Bundle Activation"]],
        )
        for c in cells:
            frappe.enqueue(
                "trackerx_live.trackerx_live.scheduler.target_scheduler.calculate_cell_target_enqueue",
                queue="long",
                timeout=600,
                is_async=True,
                cell_name=c.get("name"),
                minute_from=minute_from,
                minute_to=minute_to,
                hour_from=hour_from,
                hour_to=hour_to,
            )
        frappe.logger("target_scheduler").info(
            f"Enqueued {len(cells)} tasks for window {minute_from} - {minute_to}"
        )
    except Exception:
        frappe.logger("target_scheduler").error(
            f"Scheduler failed: {traceback.format_exc()}"
        )


def calculate_cell_target_enqueue(cell_name, minute_from, minute_to, hour_from, hour_to):
    """Wrapper to handle string-to-datetime conversion."""
    try:
        if isinstance(minute_from, str):
            minute_from = get_datetime(minute_from)
        if isinstance(minute_to, str):
            minute_to = get_datetime(minute_to)
        if isinstance(hour_from, str):
            hour_from = get_datetime(hour_from)
        if isinstance(hour_to, str):
            hour_to = get_datetime(hour_to)
    except Exception:
        pass

    calculate_cell_target(cell_name, minute_from, minute_to, hour_from, hour_to)


def calculate_cell_target(cell_name: str, minute_from, minute_to, hours_from, hours_to):
    try:
        cell = frappe.get_cached_doc("Physical Cell", cell_name)
        now_time = minute_from.time()

        # === CHECK BREAKS ===
        for br in (cell.get("cell_breaks") or []):
            b_start = _parse_time(
                br.get("break_start") or br.get("from") or br.get("start")
            )
            b_end = _parse_time(br.get("break_end") or br.get("to") or br.get("end"))
            if b_start and b_end and _time_in_range(now_time, b_start, b_end):
                frappe.logger("target_scheduler").info(
                    f"Cell {cell_name} is in break ({b_start}-{b_end}). Skipping."
                )
                return

        # === CHECK WORKING WINDOW ===
        cell_start = _parse_time(cell.get("start_time"))
        cell_end = _parse_time(cell.get("end_time"))
        if cell_start and cell_end and not _time_in_range(now_time, cell_start, cell_end):
            frappe.logger("target_scheduler").info(
                f"Cell {cell_name} outside working window. Skipping."
            )
            return

        # === GET ATTENDANCE ===
        attendance_query = """
            SELECT COALESCE(value, 0) AS total_count
            FROM `tabOperator Attendance`
            WHERE physical_cell = %s
            AND hour = %s
        """
        result = frappe.db.sql(attendance_query, (cell.name, hours_from), as_dict=True)
        attendance_count = result[0].total_count if result else 0

        # === GET RUNNING STYLE ===
        from trackerx_live.trackerx_live.api.live_dashboard import get_running_style
        running_style = get_running_style(
            workstation=None, operation=None, physical_cell=cell.name
        )
        if not running_style or not getattr(running_style, "item", None):
            frappe.logger("target_scheduler").info(
                f"No Running style for the cell {cell_name}. Skipping."
            )
            return
        style = running_style.item

        # === GET PRODUCTION TARGET CONFIG ===
        pt_filters = {"physical_cell": cell_name, "is_active": 1, "style": style}
        pt_list = frappe.get_all(
            "Production Target Configuration",
            filters=pt_filters,
            fields=["name", "hour_target", "start", "end", "style", "operator", "sam"],
            order_by="modified desc",
        )
        if not pt_list:
            frappe.logger("target_scheduler").info(
                f"No active Production Target Configuration for {cell_name} / style {style}"
            )
            return

        hour_target = flt(pt_list[0].get("hour_target") or 0)
        cell_sam = flt(pt_list[0].get("sam") or 0)
        if hour_target <= 0:
            frappe.logger("target_scheduler").info(
                f"hour_target <= 0 for {cell_name} / style {style}"
            )
            return

        per_minute_per_operation = hour_target / 60.0

        # === GET OPERATIONS ===
        rows = frappe.get_all(
            "Physical Cell Operation",
            filters={"parent": cell_name},
            fields=["operation", "workstation"],
        ) or []
        op_ws = {}
        for r in rows:
            op = r.get("operation")
            ws = r.get("workstation")
            if op:
                op_ws.setdefault(op, set())
                if ws:
                    op_ws[op].add(ws)

        if not op_ws:
            frappe.logger("target_scheduler").info(f"No operations configured for {cell_name}")
            return

        # === PROCESS EACH OPERATION ===
        for operation, workstations in op_ws.items():
            ws_list = list(workstations) if workstations else [None]
            num_ws = len(ws_list)
            per_ws_target_rate = per_minute_per_operation / num_ws if num_ws else per_minute_per_operation

            op_doc = frappe.get_cached_doc("Operation", operation) if operation else None
            allowed_unit_pct = flt(op_doc.get("custom_allowed_defective_unit_limit") or 0) if op_doc else 0
            allowed_defects_pct = flt(op_doc.get("custom_allowed_defects_limit") or 0) if op_doc else 0

            # === WIP SNAPSHOTS (as before) ===
            try:
                op_wip = flt(get_wip(workstation=None, operation=operation, physical_cell=cell_name) or 0)
            except Exception:
                frappe.logger("target_scheduler").error(
                    f"get_wip failed for cell {cell_name}, operation {operation}: {traceback.format_exc()}"
                )
                op_wip = 0.0

            try:
                cell_wip = flt(get_cell_wip(workstation=None, operation=None, physical_cell=cell_name) or 0)
            except Exception:
                frappe.logger("target_scheduler").error(
                    f"get_cell_wip failed for cell {cell_name}: {traceback.format_exc()}"
                )
                cell_wip = 0.0

            for ws in ws_list:
                # === TOTAL PRODUCED FROM HOUR START TO minute_to ===
                if ws:
                    ws_clause = "AND sl.workstation = %s"
                    params = (cell_name, operation, ws, hours_from, minute_to)
                else:
                    ws_clause = "AND sl.workstation IS NOT NULL"
                    params = (cell_name, operation, hours_from, minute_to)

                sql = f"""
                    SELECT COALESCE(SUM(pi.quantity), 0) as output_count
                    FROM `tabItem Scan Log` sl
                    LEFT JOIN `tabProduction Item` pi ON pi.name = sl.production_item
                    WHERE sl.physical_cell = %s
                      AND sl.operation = %s
                      {ws_clause}
                      AND sl.scan_time >= %s
                      AND sl.scan_time < %s
                      AND sl.log_status = 'Completed'
                      AND sl.status IN ('Pass','SP Pass','Counted')
                """
                try:
                    res = frappe.db.sql(sql, params)
                    total_produced = flt(res[0][0]) if res and res[0] and res[0][0] is not None else 0.0
                except Exception:
                    try:
                        cond = {
                            "physical_cell": cell_name,
                            "operation": operation,
                            "scan_time": [">=", hours_from, "<", minute_to],
                            "log_status": "Completed",
                        }
                        if ws:
                            cond["workstation"] = ws
                        total_produced = flt(frappe.db.count("Item Scan Log", cond))
                    except Exception:
                        total_produced = 0.0

                # === CALCULATE CUMULATIVE TARGET ===
                # Integer minutes elapsed in this hour (1 to 60)
                elapsed_minutes = minute_from.minute + 1  # e.g., 14:00 → 1, 14:59 → 60

                cumulative_target = elapsed_minutes * per_ws_target_rate
                defective_unit_limit = total_produced * (allowed_unit_pct / 100.0)
                defects_limit = total_produced * (allowed_defects_pct / 100.0)

                # === UPSERT HOURLY TARGET ===
                try:
                    existing = frappe.db.get_value(
                        "Hourly Target",
                        {
                            "physical_cell": cell_name,
                            "operation": operation,
                            "workstation": ws,
                            "from_time": hours_from,
                            "to_time": hours_to,
                        },
                        ["name"],
                    )

                    if existing:
                        name = existing[0]
                        produced_minutes = total_produced * cell_sam
                        available_minutes = attendance_count * elapsed_minutes
                        target_minutes = cumulative_target * cell_sam

                        frappe.db.sql("""
                            UPDATE `tabHourly Target`
                            SET
                                `target` = %s,
                                `output` = %s,
                                `defective_unit_limit` = %s,
                                `defects_limit` = %s,
                                `cell_sam` = %s,
                                `cell_sam_per_minutes` = %s,
                                `no_of_operators` = %s,
                                `working_time_in_mins` = %s,
                                `produced_minutes` = %s,
                                `available_minutes` = %s,
                                `target_minutes` = %s,
                                `operation_wip_qty` = %s,
                                `cell_wip_qty` = %s
                            WHERE name = %s
                        """, (
                            cumulative_target,
                            total_produced,
                            defective_unit_limit,
                            defects_limit,
                            cell_sam,
                            cell_sam,  # no averaging — just current SAM
                            attendance_count,
                            elapsed_minutes,
                            produced_minutes,
                            available_minutes,
                            target_minutes,
                            op_wip,
                            cell_wip,
                            name,
                        ))
                    else:
                        new_record = frappe.new_doc("Hourly Target")
                        new_record.update({
                            "physical_cell": cell_name,
                            "operation": operation,
                            "workstation": ws,
                            "company": frappe.defaults.get_user_default("Company") or None,
                            "from_time": hours_from,
                            "to_time": hours_to,
                            "target": cumulative_target,
                            "output": total_produced,
                            "defective_unit_limit": defective_unit_limit,
                            "defects_limit": defects_limit,
                            "cell_sam": cell_sam,
                            "cell_sam_per_minutes": cell_sam,
                            "no_of_operators": attendance_count,
                            "working_time_in_mins": elapsed_minutes,
                            "produced_minutes": total_produced * cell_sam,
                            "available_minutes": attendance_count * elapsed_minutes,
                            "target_minutes": cumulative_target * cell_sam,
                            "operation_wip_qty": op_wip,
                            "cell_wip_qty": cell_wip,
                        })
                        new_record.insert(ignore_permissions=True)

                    frappe.db.commit()
                except Exception:
                    frappe.logger("target_scheduler").error(
                        f"Failed upsert for {cell_name} {operation} {ws}: {traceback.format_exc()}"
                    )

    except Exception:
        frappe.logger("target_scheduler").error(
            f"Error processing cell {cell_name}: {traceback.format_exc()}"
        )


# === Helpers (unchanged) ===
from datetime import datetime as _dt, time as _dt_time, timedelta as _dt_timedelta


def _parse_time(value):
    if not value:
        return None
    if isinstance(value, _dt_time):
        return value
    if isinstance(value, _dt_timedelta):
        return (_dt.min + value).time()
    if isinstance(value, str):
        for fmt in ("%H:%M:%S", "%H:%M"):
            try:
                return _dt.strptime(value, fmt).time()
            except Exception:
                continue
    return None


def _time_in_range(now_time: _dt_time, start: _dt_time, end: _dt_time) -> bool:
    if start is None or end is None:
        return False
    if start <= end:
        return start <= now_time < end
    return now_time >= start or now_time < end