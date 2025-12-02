# trackerx_live/scheduler/target_scheduler.py
from __future__ import annotations

import frappe
from frappe.utils import now_datetime, get_datetime, flt
from datetime import timedelta, datetime, time
import traceback
import logging

logger = frappe.logger("target_scheduler")
logger.setLevel(logging.INFO)

# WIP helpers
from trackerx_live.trackerx_live.api.live_dashboard import get_wip, get_cell_wip


@frappe.whitelist()
def run_every_min():
    """Scheduler entrypoint - runs every minute"""
    current_time = now_datetime()
    
    try:
        # Get all cells except the excluded one
        cells = frappe.get_all(
            "Physical Cell",
            fields=["name"],
            filters=[["name", "!=", "QR/Barcode Cut Bundle Activation"]],
        )
        
        for cell in cells:
            frappe.enqueue(
                "trackerx_live.trackerx_live.scheduler.target_scheduler.process_cell_for_hour",
                queue="long",
                timeout=600,
                is_async=True,
                cell_name=cell.get("name"),
                current_time=current_time,
            )
        
        logger.info(f"Enqueued {len(cells)} tasks for {current_time}")
    except Exception:
        logger.error(f"Scheduler failed: {traceback.format_exc()}")


def process_cell_for_hour(cell_name, current_time):
    """Process cell for the entire hour up to current minute"""
    try:
        if isinstance(current_time, str):
            current_time = get_datetime(current_time)
        
        cell = frappe.get_cached_doc("Physical Cell", cell_name)
        
        # Get cell working hours
        cell_start = _parse_time(cell.get("start_time"))
        cell_end = _parse_time(cell.get("end_time"))
        
        # Calculate hour boundaries
        hour_start = current_time.replace(minute=0, second=0, microsecond=0)
        hour_end = hour_start + timedelta(hours=1)
        
        # Get all breaks for this cell
        breaks = []
        for br in (cell.get("cell_breaks") or []):
            b_start = _parse_time(
                br.get("break_start") or br.get("from") or br.get("start")
            )
            b_end = _parse_time(br.get("break_end") or br.get("to") or br.get("end"))
            if b_start and b_end:
                breaks.append((b_start, b_end))
        
        # Calculate effective minutes for this hour up to current time
        effective_minutes = _calculate_effective_minutes(
            current_time, 
            hour_start, 
            hour_end, 
            cell_start, 
            cell_end, 
            breaks
        )
        
        logger.info(f"Cell {cell_name}: {effective_minutes} effective minutes at {current_time}")
        
        if effective_minutes <= 0:
            logger.info(
                f"Cell {cell_name} has no effective minutes for this hour. Skipping."
            )
            return
        
        # Get attendance for the hour
        attendance_query = """
            SELECT COALESCE(value, 0) AS total_count
            FROM `tabOperator Attendance`
            WHERE physical_cell = %s
            AND hour = %s
        """
        result = frappe.db.sql(attendance_query, (cell.name, hour_start), as_dict=True)
        attendance_count = result[0].total_count if result else 0
        
        # Get running style
        from trackerx_live.trackerx_live.api.live_dashboard import get_running_style
        running_style = get_running_style(
            workstation=None, operation=None, physical_cell=cell.name
        )
        
        if not running_style or not getattr(running_style, "item", None):
            logger.info(f"No Running style for cell {cell_name}. Ignoring.")
            return
        
        style = running_style.item
        
        # Get production target configuration
        pt_filters = {"physical_cell": cell_name, "is_active": 1, "style": style}
        pt_list = frappe.get_all(
            "Production Target Configuration",
            filters=pt_filters,
            fields=["name", "hour_target", "start", "end", "style", "operator", "sam"],
            order_by="modified desc",
        )
        
        if not pt_list:
            logger.info(
                f"No active Production Target Configuration for {cell_name} / style {style}"
            )
            return
        
        hour_target = flt(pt_list[0].get("hour_target") or 0)
        cell_sam = flt(pt_list[0].get("sam") or 0)
        
        logger.info(f"Cell {cell_name}: Hour target = {hour_target}, SAM = {cell_sam}")
        
        if hour_target <= 0:
            logger.info(f"hour_target <= 0 for {cell_name} / style {style}")
            return
        
        # Calculate PROPORTIONAL target for effective minutes
        # Example: 144/hour, 10 effective minutes = (10/60) * 144 = 24
        proportional_target = (effective_minutes / 60.0) * hour_target
        
        # Get operations for this cell
        rows = frappe.get_all(
            "Physical Cell Operation",
            filters={"parent": cell_name},
            fields=["operation", "workstation"],
        ) or []
        
        op_ws = {}
        for r in rows:
            op = r.get("operation")
            ws = r.get("workstation")
            if not op:
                continue
            op_ws.setdefault(op, set())
            if ws:
                op_ws[op].add(ws)
        
        if not op_ws:
            logger.info(f"no operations configured for {cell_name}")
            return
        
        logger.info(f"Cell {cell_name}: {len(op_ws)} operations found")
        
        # Process each operation
        for operation, workstations in op_ws.items():
            ws_list = list(workstations) if workstations else [None]
            num_ws = len(ws_list)
            
            # ✅ CORRECT: Each operation handles the FULL proportional target
            # (since all operations process all units in a sequential cell)
            op_target = proportional_target
            
            # Then divide among workstations for this operation
            per_ws_target = op_target / num_ws if num_ws > 0 else op_target
            
            logger.info(f"Operation {operation}: {num_ws} workstations, target per WS = {per_ws_target}")
            
            
            # Get operation details
            op_doc = frappe.get_cached_doc("Operation", operation) if operation else None
            allowed_unit_pct = flt(
                op_doc.get("custom_allowed_defective_unit_limit") or 0
            )
            allowed_defects_pct = flt(
                op_doc.get("custom_allowed_defects_limit") or 0
            )
            
            # Get WIP for this operation and cell
            try:
                op_wip = flt(
                    get_wip(
                        workstation=None,
                        operation=operation,
                        physical_cell=cell_name,
                    )
                    or 0
                )
            except Exception:
                logger.error(
                    f"get_wip failed for cell {cell_name}, operation {operation}: {traceback.format_exc()}"
                )
                op_wip = 0.0
            
            try:
                cell_wip = flt(
                    get_cell_wip(
                        workstation=None,
                        operation=None,
                        physical_cell=cell_name,
                    )
                    or 0
                )
            except Exception:
                logger.error(
                    f"get_cell_wip failed for cell {cell_name}: {traceback.format_exc()}"
                )
                cell_wip = 0.0
            
            # Process each workstation
            for ws in ws_list:
                # Calculate produced quantity for the effective period
                if ws:
                    workstation_clause = "AND sl.workstation = %s"
                    params = (cell_name, operation, ws, hour_start, current_time)
                else:
                    workstation_clause = "AND sl.workstation IS NOT NULL"
                    params = (cell_name, operation, hour_start, current_time)
                
                sql = f"""
                    SELECT COALESCE(SUM(pi.quantity), 0) as output_count
                    FROM `tabItem Scan Log` sl
                    LEFT JOIN `tabProduction Item` pi ON pi.name = sl.production_item
                    WHERE sl.physical_cell = %s
                      AND sl.operation = %s
                      {workstation_clause}
                      AND sl.scan_time >= %s
                      AND sl.scan_time <= %s
                      AND sl.log_status = 'Completed'
                      AND sl.status IN ('Pass','SP Pass','Counted')
                """
                
                try:
                    res = frappe.db.sql(sql, params)
                    produced_qty = (
                        flt(res[0][0])
                        if res and res[0] and res[0][0] is not None
                        else 0.0
                    )
                except Exception:
                    try:
                        cond = {
                            "physical_cell": cell_name,
                            "operation": operation,
                            "scan_time": [">=", hour_start, "<=", current_time],
                            "log_status": "Completed",
                        }
                        if ws:
                            cond["workstation"] = ws
                        produced_qty = flt(frappe.db.count("Item Scan Log", cond))
                    except Exception:
                        produced_qty = 0.0
                
                # Calculate limits based on produced quantity
                defective_unit_limit = produced_qty * (allowed_unit_pct / 100.0)
                defects_limit = produced_qty * (allowed_defects_pct / 100.0)
                
                # Calculate minutes-based metrics
                available_minutes = attendance_count * effective_minutes
                target_minutes = per_ws_target * cell_sam
                produced_minutes = produced_qty * cell_sam
                
                logger.info(f"WS {ws}: Produced = {produced_qty}, Target = {per_ws_target}")
                
                # Create or update hourly target record
                _update_hourly_target(
                    cell_name=cell_name,
                    operation=operation,
                    workstation=ws,
                    hour_start=hour_start,
                    hour_end=hour_end,
                    target=per_ws_target,  # This should now be correct
                    defective_unit_limit=defective_unit_limit,
                    defects_limit=defects_limit,
                    output=produced_qty,
                    cell_sam=cell_sam,
                    attendance_count=attendance_count,
                    effective_minutes=effective_minutes,
                    available_minutes=available_minutes,
                    target_minutes=target_minutes,
                    produced_minutes=produced_minutes,
                    op_wip=op_wip,
                    cell_wip=cell_wip
                )
        
        frappe.db.commit()
        
    except Exception:
        logger.error(f"Error processing cell {cell_name}: {traceback.format_exc()}")


def _calculate_effective_minutes(current_time, hour_start, hour_end, 
                                cell_start_time, cell_end_time, breaks):
    """
    Calculate effective working minutes for this hour up to current time,
    accounting for cell working hours and breaks.
    """
    if not cell_start_time or not cell_end_time:
        return 0
    
    # If current time is beyond hour end, cap it
    if current_time > hour_end:
        current_time = hour_end
    
    # If cell starts mid-hour, adjust hour_start
    cell_start_dt = datetime.combine(hour_start.date(), cell_start_time)
    cell_end_dt = datetime.combine(hour_start.date(), cell_end_time)
    
    # Handle overnight shifts (end < start)
    if cell_end_dt < cell_start_dt:
        cell_end_dt += timedelta(days=1)
    
    # Adjust for hour boundaries
    if cell_start_dt < hour_start:
        cell_start_dt = hour_start
    
    # Calculate actual start time (max of hour_start and cell_start)
    actual_start = max(hour_start, cell_start_dt)
    
    # If we haven't reached cell start time yet, return 0
    if current_time < actual_start:
        return 0
    
    # Calculate working minutes
    total_minutes = 0
    minute_dt = actual_start.replace(second=0, microsecond=0)
    
    while minute_dt < current_time:
        minute_time = minute_dt.time()
        
        # Check if in any break period
        in_break = False
        for break_start, break_end in breaks:
            if _time_in_range(minute_time, break_start, break_end):
                in_break = True
                break
        
        if not in_break:
            total_minutes += 1
        
        minute_dt += timedelta(minutes=1)
    
    return total_minutes


def _update_hourly_target(cell_name, operation, workstation, hour_start, hour_end,
                         target, defective_unit_limit, defects_limit, output,
                         cell_sam, attendance_count, effective_minutes,
                         available_minutes, target_minutes, produced_minutes,
                         op_wip, cell_wip):
    """Create or update hourly target record"""
    try:
        # Try to find existing record
        existing = frappe.db.get_value(
            "Hourly Target",
            {
                "physical_cell": cell_name,
                "operation": operation,
                "workstation": workstation,
                "from_time": hour_start,
                "to_time": hour_end,
            },
            ["name"],
            as_dict=True
        )
        
        if existing:
            # Update existing record
            frappe.db.set_value(
                "Hourly Target",
                existing.name,
                {
                    "target": target,
                    "defective_unit_limit": defective_unit_limit,
                    "defects_limit": defects_limit,
                    "output": output,
                    "cell_sam": cell_sam,
                    "no_of_operators": attendance_count,
                    "working_time_in_mins": effective_minutes,
                    "available_minutes": available_minutes,
                    "target_minutes": target_minutes,
                    "produced_minutes": produced_minutes,
                    "operation_wip_qty": op_wip,
                    "cell_wip_qty": cell_wip,
                    "modified": now_datetime()
                }
            )
            logger.info(f"Updated Hourly Target {existing.name} with target {target}")
        else:
            # Create new record
            new_record = frappe.new_doc("Hourly Target")
            new_record.physical_cell = cell_name
            new_record.operation = operation
            new_record.workstation = workstation
            new_record.company = frappe.defaults.get_user_default("Company") or None
            new_record.from_time = hour_start
            new_record.to_time = hour_end
            new_record.target = target
            new_record.defective_unit_limit = defective_unit_limit
            new_record.defects_limit = defects_limit
            new_record.output = output
            new_record.cell_sam = cell_sam
            new_record.no_of_operators = attendance_count
            new_record.working_time_in_mins = effective_minutes
            new_record.available_minutes = available_minutes
            new_record.target_minutes = target_minutes
            new_record.produced_minutes = produced_minutes
            new_record.operation_wip_qty = op_wip
            new_record.cell_wip_qty = cell_wip
            new_record.insert(ignore_permissions=True)
            logger.info(f"Created new Hourly Target with target {target}")
    
    except Exception:
        logger.error(
            f"Failed upsert for {cell_name} {operation} {workstation}: {traceback.format_exc()}"
        )
        raise


def _parse_time(value):
    """Normalize time values to datetime.time"""
    if not value:
        return None
    
    if isinstance(value, time):
        return value
    
    if isinstance(value, timedelta):
        return (datetime.min + value).time()
    
    if isinstance(value, str):
        for fmt in ("%H:%M:%S", "%H:%M"):
            try:
                return datetime.strptime(value, fmt).time()
            except Exception:
                continue
    
    return None


def _time_in_range(now_time: time, start: time, end: time) -> bool:
    """Check if time is within range"""
    if start is None or end is None:
        return False
    
    if start <= end:
        return start <= now_time < end
    
    return now_time >= start or now_time < end