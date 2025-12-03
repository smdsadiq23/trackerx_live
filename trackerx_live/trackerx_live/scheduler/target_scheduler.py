# trackerx_live/scheduler/target_scheduler.py
from __future__ import annotations

import frappe
from frappe.utils import now_datetime, get_datetime, flt
from datetime import timedelta, time
import traceback
import logging

logger = frappe.logger("target_scheduler")
logger.setLevel(logging.WARNING)

# WIP helpers (kept but commented out as requested)
from trackerx_live.trackerx_live.api.live_dashboard import get_wip, get_cell_wip


@frappe.whitelist()
def run_every_min():
    """Scheduler entrypoint - runs every minute"""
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
                timeout=1800,
                is_async=True,
                cell_name=c.get("name"),
                minute_from=minute_from,
                minute_to=minute_to,
                hour_from=hour_from,
                hour_to=hour_to,
            )
        logger.info(f"Enqueued {len(cells)} tasks for window {minute_from} - {minute_to}")
    except Exception:
        logger.error(f"Scheduler failed: {traceback.format_exc()}")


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
                logger.info(f"Cell {cell_name} is in break ({b_start}-{b_end}). Skipping.")
                return

        # === CHECK WORKING WINDOW ===
        cell_start = _parse_time(cell.get("start_time"))
        cell_end = _parse_time(cell.get("end_time"))
        if cell_start and cell_end and not _time_in_range(now_time, cell_start, cell_end):
            logger.info(f"Cell {cell_name} outside working window. Skipping.")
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
            logger.info(f"No Running style for the cell {cell_name}. Skipping.")
            return
        style = running_style.item

        # === GET PRODUCTION TARGET CONFIG ===
        pt_filters = {"physical_cell": cell_name, "is_active": 1, "style": style}
        pt_list = frappe.get_all(
            "Production Target Configuration",
            filters=pt_filters,
            fields=["name", "hour_target", "start", "end", "style", "operator", "sam"],
            order_by="modified desc",
            limit=1
        )
        if not pt_list:
            logger.info(f"No active Production Target Configuration for {cell_name} / style {style}")
            return

        hour_target = flt(pt_list[0].get("hour_target") or 0)
        cell_sam = flt(pt_list[0].get("sam") or 0)
        if hour_target <= 0:
            logger.info(f"hour_target <= 0 for {cell_name} / style {style}")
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
            logger.info(f"No operations configured for {cell_name}")
            return

        # === PROCESS EACH OPERATION ===
        for operation, workstations in op_ws.items():
            ws_list = list(workstations) if workstations else [None]
            num_ws = len(ws_list)
            per_ws_target_rate = per_minute_per_operation / num_ws if num_ws else per_minute_per_operation

            op_doc = frappe.get_cached_doc("Operation", operation) if operation else None
            allowed_unit_pct = flt(op_doc.get("custom_allowed_defective_unit_limit") or 0) if op_doc else 0
            allowed_defects_pct = flt(op_doc.get("custom_allowed_defects_limit") or 0) if op_doc else 0

            # ✅ WIP COMMENTED OUT AS REQUESTED
            # try:
            #     op_wip = flt(get_wip(workstation=None, operation=operation, physical_cell=cell_name) or 0)
            # except Exception:
            #     logger.error(f"get_wip failed for cell {cell_name}, operation {operation}: {traceback.format_exc()}")
            #     op_wip = 0.0
            # 
            # try:
            #     cell_wip = flt(get_cell_wip(workstation=None, operation=None, physical_cell=cell_name) or 0)
            # except Exception:
            #     logger.error(f"get_cell_wip failed for cell {cell_name}: {traceback.format_exc()}")
            #     cell_wip = 0.0
            
            op_wip = 0.0
            cell_wip = 0.0

            for ws in ws_list:
                # ✅ ONLY CURRENT MINUTE PRODUCTION (FASTEST)
                if ws:
                    ws_clause = "AND sl.workstation = %s"
                    params = (cell_name, operation, ws, minute_from, minute_to)
                else:
                    ws_clause = "AND sl.workstation IS NOT NULL"
                    params = (cell_name, operation, minute_from, minute_to)

                # ✅ OPTIMIZED: COUNT instead of SUM+JOIN
                count_sql = f"""
                    SELECT COUNT(*) as output_count
                    FROM `tabItem Scan Log` sl
                    WHERE sl.physical_cell = %s
                      AND sl.operation = %s
                      {ws_clause}
                      AND sl.scan_time >= %s
                      AND sl.scan_time < %s
                      AND sl.log_status = 'Completed'
                      AND sl.status IN ('Pass','SP Pass','Counted')
                """
                try:
                    res = frappe.db.sql(count_sql, params)
                    produced_qty = flt(res[0][0]) if res and res[0] else 0.0
                except Exception:
                    produced_qty = 0.0

                defective_unit_limit = produced_qty * (allowed_unit_pct / 100.0)
                defects_limit = produced_qty * (allowed_defects_pct / 100.0)

                # ✅ UPSERT HOURLY TARGET (INCREMENTAL)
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
                        ["name", "target", "output", "produced_minutes", "available_minutes", "target_minutes"],
                    )

                    if existing:
                        name = existing[0]
                        prev_target = flt(existing[1] or 0)
                        prev_output = flt(existing[2] or 0)
                        prev_produced_minutes = flt(existing[3] or 0)
                        prev_available_minutes = flt(existing[4] or 0)
                        prev_target_minutes = flt(existing[5] or 0)
                        
                        new_target = prev_target + per_ws_target_rate
                        new_output = prev_output + produced_qty
                        new_produced_minutes = prev_produced_minutes + (produced_qty * cell_sam)
                        new_available_minutes = prev_available_minutes + attendance_count
                        new_target_minutes = prev_target_minutes + (per_ws_target_rate * cell_sam)

                        frappe.db.set_value("Hourly Target", name, {
                            "target": round(new_target, 2),
                            "output": new_output,
                            "defective_unit_limit": defective_unit_limit,
                            "defects_limit": defects_limit,
                            "cell_sam": cell_sam,
                            "no_of_operators": attendance_count,
                            "working_time_in_mins": (minute_from.minute + 1),
                            "produced_minutes": new_produced_minutes,
                            "available_minutes": new_available_minutes,
                            "target_minutes": new_target_minutes,
                            "operation_wip_qty": op_wip,
                            "cell_wip_qty": cell_wip,
                        })
                    else:
                        new_record = frappe.new_doc("Hourly Target")
                        new_record.update({
                            "physical_cell": cell_name,
                            "operation": operation,
                            "workstation": ws,
                            "company": frappe.defaults.get_user_default("Company") or None,
                            "from_time": hours_from,
                            "to_time": hours_to,
                            "target": per_ws_target_rate,
                            "output": produced_qty,
                            "defective_unit_limit": defective_unit_limit,
                            "defects_limit": defects_limit,
                            "cell_sam": cell_sam,
                            "no_of_operators": attendance_count,
                            "working_time_in_mins": (minute_from.minute + 1),
                            "produced_minutes": produced_qty * cell_sam,
                            "available_minutes": attendance_count,
                            "target_minutes": per_ws_target_rate * cell_sam,
                            "operation_wip_qty": op_wip,
                            "cell_wip_qty": cell_wip,
                        })
                        new_record.insert(ignore_permissions=True)

                    frappe.db.commit()
                except Exception:
                    logger.error(f"Failed upsert for {cell_name} {operation} {ws}: {traceback.format_exc()}")

    except Exception:
        logger.error(f"Error processing cell {cell_name}: {traceback.format_exc()}")


def _parse_time(value):
    if not value:
        return None
    if isinstance(value, time):
        return value
    if isinstance(value, timedelta):
        from datetime import datetime
        return (datetime.min + value).time()
    if isinstance(value, str):
        from datetime import datetime
        for fmt in ("%H:%M:%S", "%H:%M"):
            try:
                return datetime.strptime(value, fmt).time()
            except Exception:
                continue
    return None


def _time_in_range(now_time: time, start: time, end: time) -> bool:
    if start is None or end is None:
        return False
    if start <= end:
        return start <= now_time < end
    return now_time >= start or now_time < end