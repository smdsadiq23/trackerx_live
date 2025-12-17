import frappe
import math
from datetime import datetime, timedelta
from frappe.utils import now_datetime, today, get_datetime, nowdate

from trackerx_live.trackerx_live.utils.sequence_of_operation import (
    _outsourced_ops_for_ckp_with_fallback,
)

# ----- small helpers for WIP / route logic ----- #

GOOD_WIP_STATUSES = {"Activated", "Counted", "Pass", "SP Pass", "Unlink Link"}


def _norm(s):
    return s.strip().lower() if isinstance(s, str) else None


def _get_op_map_parenttype() -> str:
    """
    Helper: return the parenttype ("Cut Kit Plan" or "Work Order")
    based on TrackerX Live Settings.op_map_source.
    """
    try:
        settings = frappe.get_single("TrackerX Live Settings")
        src = (getattr(settings, "op_map_source", None) or "Cut Kit Plan").strip()
    except Exception:
        src = "Cut Kit Plan"

    if src == "Work Order":
        return "Work Order"
    return "Cut Kit Plan"


def _get_cell_ckp_and_ends(physical_cell: str):
    """
    Resolve the *route parent* (Cut Kit Plan OR Work Order, depending on
    TrackerX Live Settings.op_map_source) and configured first/last operation
    for a given Physical Cell via child table:
      `Physical Cell First and Last Operation`.

    Returns: (route_parent_name, first_operation, last_operation)
    """
    if not physical_cell:
        return None, None, None

    parenttype = _get_op_map_parenttype()

    rows = frappe.get_all(
        "Physical Cell First and Last Operation",
        filters={"physical_cell": physical_cell, "parenttype": parenttype},
        fields=["parent", "first_operation", "last_operation"],
        order_by="modified desc",
        limit=1,
    )
    if not rows:
        return None, None, None

    row = rows[0]
    return row.get("parent"), row.get("first_operation"), row.get("last_operation")


def _get_inhouse_route_ops_for_cell(route_parent: str, physical_cell: str):
    """
    Build an ordered list of in-house operations for this cell & route parent
    (Cut Kit Plan OR Work Order), using Operation Map + Physical Cell Operation,
    ignoring outsourced ops.

    - Take only operations mapped to this Physical Cell (Physical Cell Operation).
    - Filter Operation Map rows of that parent for those operations.
    - Drop outsourced operations using _outsourced_ops_for_ckp_with_fallback.
    - Return a de-duplicated list ordered by sequence_no.
    """
    if not route_parent or not physical_cell:
        return []

    # Operations configured for this cell
    cell_ops = frappe.get_all(
        "Physical Cell Operation",
        filters={"parent": physical_cell},
        pluck="operation",
    )
    if not cell_ops:
        return []

    outsourced_norms = _outsourced_ops_for_ckp_with_fallback(route_parent) or set()

    opmap_rows = frappe.get_all(
        "Operation Map",
        filters={"parent": route_parent, "operation": ["in", cell_ops]},
        fields=["operation", "sequence_no"],
        order_by="sequence_no asc",
    )
    if not opmap_rows:
        return []

    route_ops = []
    seen_norms = set()
    for r in opmap_rows:
        op = r.get("operation")
        if not op:
            continue
        n = _norm(op)
        if not n:
            continue
        if n in outsourced_norms:
            continue
        if n in seen_norms:
            continue
        seen_norms.add(n)
        route_ops.append(op)

    return route_ops


def _prev_inhouse_op_for_cell(route_parent: str, physical_cell: str, operation: str):
    """
    Given a route parent (CKP or Work Order) + Physical Cell + current operation,
    return the previous in-house operation in that cell's route (ignoring outsourced ops).
    """
    route_ops = _get_inhouse_route_ops_for_cell(route_parent, physical_cell)
    if not route_ops:
        return None

    target_norm = _norm(operation)
    prev_op = None
    for op in route_ops:
        if _norm(op) == target_norm:
            return prev_op
        prev_op = op
    return None


@frappe.whitelist()
def get_production_count(**kwargs):
    """
    API to get production count based on Item Scan Log

    Parameters:
    - period: 'current_hour', 'last_one_hour', 'today' (default: 'today')
    - device_id: string or list of device IDs
    - workstation: string or list of workstations
    - operation: string or list of operations
    - physical_cell: string or list of physical cells

    Returns:
    {
        "data": {
            "output_count": 0,
            "ie_target": "",
            "full_ie_target": "",
            "plan_target": "",
            "color": "RED"
        }
    }
    """
    try:
        # Get parameters
        period = kwargs.get('period', 'today')
        device_id = kwargs.get('device_id')
        workstation = kwargs.get('workstation')
        operation = kwargs.get('operation')
        physical_cell = kwargs.get('physical_cell')

        # Build filters
        filters = build_filters(period, device_id, workstation, operation, physical_cell, status_filter='Pass')

        inputs = {
            "period": period,
            "device_id": device_id,
            "workstation": workstation,
            "operation": operation,
            "physical_cell": physical_cell
        }

        # Get production count
        output_count = get_output_count(filters)

        # Calculate other targets (placeholder functions for future integration)
        ie_target = get_ie_target(inputs)
        full_ie_target = get_full_ie_target(inputs)
        plan_target = get_plan_target(inputs)
        output_color = get_output_color(output_count, ie_target, full_ie_target, plan_target)

        return {
            "data": {
                "output_count": output_count,
                "ie_target": ie_target,
                "full_ie_target": full_ie_target,
                "plan_target": plan_target,
                "color": output_color
            }
        }

    except Exception as e:
        frappe.log_error(f"Error in get_production_count: {str(e)}")
        return {
            "data": {
                "output_count": 0,
                "ie_target": "",
                "full_ie_target": "",
                "plan_target": "",
                "color": "RED"
            },
            "error": str(e)
        }


def build_filters(period, device_id=None, workstation=None, operation=None, physical_cell=None, status_filter=None):
    """Build filters for the query based on input parameters"""
    filters = {
        'log_status': 'Completed'
    }

    # Add status filter if provided
    if status_filter:
        if isinstance(status_filter, list):
            filters['status'] = ['in', status_filter]
        else:
            filters['status'] = status_filter

    # Add time-based filters
    time_filters = get_time_filters(period)
    filters.update(time_filters)

    # Add optional filters
    if device_id:
        if isinstance(device_id, str):
            filters['device_id'] = device_id
        elif isinstance(device_id, list):
            filters['device_id'] = ['in', device_id]

    if workstation:
        if isinstance(workstation, str):
            filters['workstation'] = workstation
        elif isinstance(workstation, list):
            filters['workstation'] = ['in', workstation]

    if operation:
        if isinstance(operation, str):
            filters['operation'] = operation
        elif isinstance(operation, list):
            filters['operation'] = ['in', operation]

    if physical_cell:
        if isinstance(physical_cell, str):
            filters['physical_cell'] = physical_cell
        elif isinstance(physical_cell, list):
            filters['physical_cell'] = ['in', physical_cell]

    return filters


def get_start_and_end_time(period):
    """Get time-based filters based on period"""
    current_time = now_datetime()

    if period == 'current_hour':
        # Current hour only
        start_time = current_time.replace(minute=0, second=0, microsecond=0)
        end_time = start_time + timedelta(hours=1)
        if end_time > current_time:
            end_time = current_time
        return start_time, end_time

    elif period == 'last_one_hour':
        # Last one hour from now
        start_time = current_time - timedelta(hours=1)
        return start_time, current_time

    elif period == 'today':
        # Today from midnight to end of day
        start_time = current_time.replace(hour=0, minute=0, second=0, microsecond=0)
        end_time = start_time.replace(hour=23, minute=59, second=59, microsecond=999999)
        return start_time, end_time

    else:
        # Default to today
        start_time = current_time.replace(hour=0, minute=0, second=0, microsecond=0)
        end_time = start_time.replace(hour=23, minute=59, second=59, microsecond=999999)
        return start_time, end_time


def get_time_filters(period):
    """Get time-based filters compatible with Frappe ORM"""
    current_time = now_datetime()

    if period == 'current_hour':
        # Only current hour (from hour start to hour end)
        start_time = current_time.replace(minute=0, second=0, microsecond=0)
        end_time = start_time + timedelta(hours=1)
        # If end_time is in future, cap it at current_time
        if end_time > current_time:
            end_time = current_time
        return {
            'logged_time': ['between', [start_time, end_time]]
        }

    elif period == 'last_one_hour':
        # Last complete hour from now
        start_time = current_time - timedelta(hours=1)
        return {
            'logged_time': ['between', [start_time, current_time]]
        }

    elif period == 'today':
        # Today from midnight to 23:59:59
        start_time = current_time.replace(hour=0, minute=0, second=0, microsecond=0)
        end_time = start_time.replace(hour=23, minute=59, second=59, microsecond=999999)
        return {
            'logged_time': ['between', [start_time, end_time]]
        }

    else:
        # Default to today
        start_time = current_time.replace(hour=0, minute=0, second=0, microsecond=0)
        end_time = start_time.replace(hour=23, minute=59, second=59, microsecond=999999)
        return {
            'logged_time': ['between', [start_time, end_time]]
        }


def get_output_count(filters):
    """Calculate the total production count based on filters"""
    try:
        # Get all Item Scan Log records that match the filters
        scan_logs = frappe.get_all(
            'Item Scan Log',
            filters=filters,
            fields=['production_item']
        )

        if not scan_logs:
            return 0

        # Get unique production items
        production_items = list({log.production_item for log in scan_logs if log.production_item})

        # Calculate total quantity
        total_quantity = 0

        for item in production_items:
            # Get quantity from Production Item
            item_doc = frappe.get_doc('Production Item', item)
            quantity = item_doc.get('quantity', 1)  # Default to 1 if quantity field doesn't exist
            total_quantity += quantity

        return total_quantity

    except Exception as e:
        frappe.log_error(f"Error in get_output_count: {str(e)}")
        return 0


# Placeholder functions for future integration
def get_ie_target(inputs):
    """
    Placeholder function to calculate IE Target
    To be implemented based on your business logic
    """
    start_time, end_time = get_start_and_end_time(inputs["period"])
    from trackerx_live.trackerx_live.services.target_service import LiveTargetService
    target_service = LiveTargetService()
    return math.ceil(target_service.get_total_target(inputs=inputs, from_date=start_time, to_date=end_time))


def get_full_ie_target(inputs):
    """
    Placeholder function to calculate Full IE Target
    To be implemented based on your business logic
    """
    start_time, end_time = get_start_and_end_time(inputs["period"])
    from trackerx_live.trackerx_live.services.target_service import LiveTargetService
    target_service = LiveTargetService()
    return math.ceil(target_service.get_total_target(inputs=inputs, from_date=start_time, to_date=end_time))


def get_plan_target(filters):
    """
    Placeholder function to calculate Plan Target
    To be implemented based on your business logic
    """
    return ""


def get_output_color(output_count, ie_target, full_ie_target=None, plan_target=None):
    """
    Placeholder function to determine output color
    To be implemented based on your business logic

    Possible values: RED, YELLOW, GREEN, WHITE
    """
    # Default logic - can be customized later
    if output_count == 0:
        return "RED"
    elif ie_target == 0:
        return "GREEN"
    else:
        production_percentage = output_count * 100 / ie_target
        threshold = get_threshold_percentage()
        if production_percentage >= 100:
            return "GREEN"
        elif production_percentage >= threshold:
            return "YELLOW"
        else:
            return "RED"


def get_threshold_percentage():
    return 90


# Alternative API endpoint for direct HTTP calls
@frappe.whitelist(allow_guest=False, methods=['GET', 'POST'])
def production_count_api():
    """
    HTTP API endpoint for production count
    Can be called via: /api/method/your_app.your_module.api.production_count_api
    """
    # Get parameters from request
    if frappe.request.method == 'GET':
        kwargs = frappe.request.args
    else:
        kwargs = frappe.request.json or {}

    return get_production_count(**kwargs)


# Utility function to validate and convert parameters
def validate_parameters(kwargs):
    """Validate and convert input parameters"""
    validated = {}

    # Validate period
    valid_periods = ['current_hour', 'last_one_hour', 'today']
    period = kwargs.get('period', 'today')
    if period not in valid_periods:
        period = 'today'
    validated['period'] = period

    # Convert string lists to actual lists for multi-value parameters
    multi_value_params = ['device_id', 'workstation', 'operation', 'physical_cell']
    for param in multi_value_params:
        value = kwargs.get(param)
        if value:
            if isinstance(value, str) and ',' in value:
                # Convert comma-separated string to list
                validated[param] = [v.strip() for v in value.split(',')]
            else:
                validated[param] = value

    return validated


# Example usage function for testing
def test_production_count():
    """Test function to demonstrate API usage"""

    # Test 1: Get today's count for all
    result1 = get_production_count(period='today')
    print("Today's total count:", result1)

    # Test 2: Get current hour count for specific workstation
    result2 = get_production_count(
        period='current_hour',
        workstation='WS001'
    )
    print("Current hour count for WS001:", result2)

    # Test 3: Get last hour count for multiple operations
    result3 = get_production_count(
        period='last_one_hour',
        operation=['OP001', 'OP002']
    )
    print("Last hour count for multiple operations:", result3)

    return [result1, result2, result3]


@frappe.whitelist()
def get_defective_unit_count(**kwargs):
    try:
        period = kwargs.get('period', 'today')
        device_id = kwargs.get('device_id')
        workstation = kwargs.get('workstation')
        operation = kwargs.get('operation')
        physical_cell = kwargs.get('physical_cell')
        inputs = {k: v for k, v in locals().items() if k in ['period', 'device_id', 'workstation', 'operation', 'physical_cell']}

        defect_statuses = ['QC Rework', 'QC Rejected', 'QC Recut', 'SP Rework', 'SP Rejected', 'SP Recut']
        filters = build_filters(period, device_id, workstation, operation, physical_cell, status_filter=defect_statuses)
        defective_count = frappe.db.count('Item Scan Log', filters)

        # Safely get limit
        try:
            limit_val = get_defective_unit_limit(inputs)
            limit = math.floor(limit_val) if limit_val is not None else 0
        except Exception:
            limit = 0

        return {
            "data": {
                "defective_unit_count": defective_count,
                "limit": limit,
                "color": get_defective_unit_threshold(defective_count, limit)
            }
        }
    except Exception as e:
        frappe.log_error(f"Error in get_defective_unit_count: {str(e)}")
        return {
            "data": {
                "defective_unit_count": 0,
                "limit": 0,
                "color": "WHITE"
            },
            "error": str(e)
        }


def get_defective_unit_limit(inputs):
    start_time, end_time = get_start_and_end_time(inputs["period"])
    from trackerx_live.trackerx_live.services.target_service import LiveTargetService
    target_service = LiveTargetService()
    return math.floor(target_service.get_defective_unit_limit(inputs=inputs, from_date=start_time, to_date=end_time)) or 0


def get_defects_limit(inputs):
    start_time, end_time = get_start_and_end_time(inputs["period"])
    from trackerx_live.trackerx_live.services.target_service import LiveTargetService
    target_service = LiveTargetService()
    return math.floor(target_service.get_defects_limit(inputs=inputs, from_date=start_time, to_date=end_time)) or 0


def get_defective_unit_threshold(defective_count, limit):
    if limit == 0:
        return "GREEN"

    threshold = get_threshold_percentage()
    defective_percentage = defective_count * 100 / limit

    if defective_percentage >= 100:
        return "RED"

    elif defective_percentage >= threshold:
        return "YELLOW"

    else:
        return "GREEN"


@frappe.whitelist()
def get_defects_count(**kwargs):
    """
    API to get total defects count based on child table entries

    Parameters:
    - period: 'current_hour', 'last_one_hour', 'today' (default: 'today')
    - device_id: string or list of device IDs
    - workstation: string or list of workstations
    - operation: string or list of operations
    - physical_cell: string or list of physical cells

    Returns count of defect entries in the child table
    """
    try:
        # Get parameters
        period = kwargs.get('period', 'today')
        device_id = kwargs.get('device_id')
        workstation = kwargs.get('workstation')
        operation = kwargs.get('operation')
        physical_cell = kwargs.get('physical_cell')

        inputs = {
            "period": period,
            "device_id": device_id,
            "workstation": workstation,
            "operation": operation,
            "physical_cell": physical_cell
        }

        # Build filters for Item Scan Log
        filters = build_filters(period, device_id, workstation, operation, physical_cell)

        # Get Item Scan Log records that match the filters
        scan_logs = frappe.get_all(
            'Item Scan Log',
            filters=filters,
            fields=['name']
        )

        if not scan_logs:
            return {
                "data": {
                    "defects_count": 0,
                    "limit": 0,
                    "color": "GREEN"
                }
            }

        # Get defect count from child table
        parent_names = [log.name for log in scan_logs]
        defects_count = frappe.db.count(
            'Item Scan Log Defect',
            {'parent': ['in', parent_names]}
        )

        limit = math.floor(get_defects_limit(inputs=inputs))

        return {
            "data": {
                "defects_count": defects_count,
                "limit": limit,
                "color": get_defective_unit_threshold(defects_count, limit)
            }
        }

    except Exception as e:
        frappe.log_error(f"Error in get_defects_count: {str(e)}")
        return {
            "data": {
                "defects_count": 0,
                "limit": 0,
                "color": "WHITE"
            },
            "error": str(e)
        }


@frappe.whitelist()
def get_top_defects_last_hour(**kwargs):
    """
    API to get top defects in the last 1 hour

    Parameters:
    - device_id: string or list of device IDs
    - workstation: string or list of workstations
    - operation: string or list of operations
    - physical_cell: string or list of physical cells

    Returns list of defects ordered by frequency (most used first)
    """
    try:
        # Get parameters
        device_id = kwargs.get('device_id')
        workstation = kwargs.get('workstation')
        operation = kwargs.get('operation')
        physical_cell = kwargs.get('physical_cell')

        # Build filters for last 1 hour
        filters = build_filters('last_one_hour', device_id, workstation, operation, physical_cell)

        # Get Item Scan Log records from last hour
        scan_logs = frappe.get_all(
            'Item Scan Log',
            filters=filters,
            fields=['name']
        )

        if not scan_logs:
            return {
                "data": {
                    "top_defects": []
                }
            }

        # Get defects from child table with frequency count
        parent_names = [log.name for log in scan_logs]

        defects_data = frappe.db.sql("""
            SELECT 
                defect,
                defect_code,
                defect_description,
                defect_type,
                severity,
                COUNT(*) as frequency
            FROM `tabItem Scan Log Defect`
            WHERE parent IN %(parent_names)s
                AND defect IS NOT NULL
            GROUP BY defect, defect_code, defect_description, defect_type, severity
            ORDER BY frequency DESC
        """, {'parent_names': parent_names}, as_dict=True)

        return {
            "data": {
                "top_defects": defects_data
            }
        }

    except Exception as e:
        frappe.log_error(f"Error in get_top_defects_last_hour: {str(e)}")
        return {
            "data": {
                "top_defects": []
            },
            "error": str(e)
        }


@frappe.whitelist()
def get_output_line_graph(**kwargs):
    """
    API to get hourly output count for today (line graph data)
    """
    try:
        # --- Input params ---
        device_id = kwargs.get('device_id')
        workstation = kwargs.get('workstation')
        operation = kwargs.get('operation')
        physical_cell = kwargs.get('physical_cell')
        period = kwargs.get('period', 'today')

        inputs = {
            "period": period,
            "device_id": device_id,
            "workstation": workstation,
            "operation": operation,
            "physical_cell": physical_cell
        }

        # --- Get Hourly Target from LiveTargetService ---
        from trackerx_live.trackerx_live.services.target_service import LiveTargetService
        start_time, end_time = get_start_and_end_time(period)
        target_service = LiveTargetService()
        hourly_target = target_service.get_hourly_target(inputs=inputs, from_date=start_time, to_date=end_time)
        # hourly_target: dict like {datetime(2025,10,21,8,0): 100.0, ...}

        # --- Base Filters ---
        filters = {'log_status': 'Completed', 'status': 'Pass'}

        # Optional filters
        for field, val in {"device_id": device_id, "workstation": workstation, "operation": operation,
                           "physical_cell": physical_cell}.items():
            if val:
                if isinstance(val, list):
                    filters[field] = ["in", val]
                else:
                    filters[field] = val

        # --- Today's time window ---
        from frappe.utils import get_time
        today_start = get_datetime(today() + " 00:00:00")
        current_time = now_datetime()

        # --- Get Physical Cell timings ---
        cell_start, cell_end = None, None
        if physical_cell:
            cell_doc = frappe.get_doc("Physical Cell", physical_cell)
            start_time_obj = get_time(cell_doc.start_time)
            end_time_obj = get_time(cell_doc.end_time)

            cell_start = datetime.combine(today_start.date(), start_time_obj)
            cell_end = datetime.combine(today_start.date(), end_time_obj)
            # Handle cross-midnight scenario
            if cell_end <= cell_start:
                cell_end += timedelta(days=1)

        # --- Collect Hourly Data ---
        hourly_data = []

        for hour in range(24):
            hour_start = today_start + timedelta(hours=hour)
            hour_end = hour_start + timedelta(hours=1)

            # Skip future hours
            if hour_start > current_time:
                break

            # Adjust end time for ongoing hour
            if hour_end > current_time:
                hour_end = current_time

            # Build hour filter
            hour_filters = filters.copy()
            hour_filters['logged_time'] = ['between', [hour_start, hour_end]]

            # Fetch scan logs
            scan_logs = frappe.get_all('Item Scan Log', filters=hour_filters, fields=['production_item'])
            hour_count = 0
            if scan_logs:
                production_items = list({log.production_item for log in scan_logs if log.production_item})
                for item in production_items:
                    try:
                        item_doc = frappe.get_doc('Production Item', item)
                        hour_count += item_doc.get('quantity', 1)
                    except Exception:
                        hour_count += 1

            # --- Get target for this hour ---
            target_value = 0
            for target_time, value in hourly_target.items():
                if target_time.hour == hour:
                    target_value = value
                    break

            # --- Cell timing filter logic ---
            in_cell_timing = (
                cell_start is None or
                (cell_start <= hour_start < cell_end)
            )
            include_hour = in_cell_timing or hour_count > 0

            if include_hour:
                hourly_data.append({
                    "hour": f"{hour:02d}:00",
                    "hour_label": f"{hour:02d}:00-{(hour + 1) % 24:02d}:00",
                    "output_count": hour_count,
                    "target": target_value
                })

        total_today = sum([h['output_count'] for h in hourly_data])

        return {
            "data": {
                "hourly_output": hourly_data,
                "total_today": total_today
            }
        }

    except Exception as e:
        frappe.log_error(f"Error in get_output_line_graph: {str(e)}")
        return {
            "data": {
                "hourly_output": [],
                "total_today": 0
            },
            "error": str(e)
        }


# HTTP API endpoints for all the new functions
@frappe.whitelist(allow_guest=False, methods=['GET', 'POST'])
def defective_unit_count_api():
    """HTTP API endpoint for defective unit count"""
    if frappe.request.method == 'GET':
        kwargs = frappe.request.args
    else:
        kwargs = frappe.request.json or {}

    return get_defective_unit_count(**kwargs)


@frappe.whitelist(allow_guest=False, methods=['GET', 'POST'])
def defects_count_api():
    """HTTP API endpoint for defects count"""
    if frappe.request.method == 'GET':
        kwargs = frappe.request.args
    else:
        kwargs = frappe.request.json or {}

    return get_defects_count(**kwargs)


@frappe.whitelist(allow_guest=False, methods=['GET', 'POST'])
def top_defects_api():
    """HTTP API endpoint for top defects"""
    if frappe.request.method == 'GET':
        kwargs = frappe.request.args
    else:
        kwargs = frappe.request.json or {}

    return get_top_defects_last_hour(**kwargs)


@frappe.whitelist(allow_guest=False, methods=['GET', 'POST'])
def output_line_graph_api():
    """HTTP API endpoint for output line graph"""
    if frappe.request.method == 'GET':
        kwargs = frappe.request.args
    else:
        kwargs = frappe.request.json or {}

    return get_output_line_graph(**kwargs)


@frappe.whitelist()
def tv_dashboards_display_time():
    timings = {
        "hourly_output_display_time": frappe.db.get_single_value("TrackerX Live Settings", "hourly_output_display_time") or 0,
        "top_5_defects_display_time": frappe.db.get_single_value("TrackerX Live Settings", "top_5_defects_display_time") or 0,
        "efficiency_screen_display_time": frappe.db.get_single_value("TrackerX Live Settings", "efficiency_screen_display_time") or 0,
        "capacity_screen_display_time": frappe.db.get_single_value("TrackerX Live Settings", "capacity_screen_display_time") or 0,
    }
    return {
        "status": "success",
        "data": timings
    }


@frappe.whitelist()
def get_rft_wip_style_operators_count(**kwargs):
    period = kwargs.get('period', 'today')
    device_id = kwargs.get('device_id')
    workstation = kwargs.get('workstation')
    operation = kwargs.get('operation')
    physical_cell = kwargs.get('physical_cell')

    running_fg = get_running_style(workstation, operation, physical_cell)

    return {
        "status": "success",
        "data": {
            "rft": get_rft(workstation, operation, physical_cell),
            "wip": get_wip(workstation, operation, physical_cell),
            "cell_wip": get_cell_wip(workstation, operation, physical_cell),
            "style": running_fg.style,
            "operator": get_operator_count(workstation, operation, physical_cell)
        }
    }


def get_rft(workstation=None, operation=None, physical_cell=None):
    """
    Calculate Right First Time (RFT) percentage for given filters.

    RFT % = (First-Time Good Pieces / Total Produced Pieces) * 100

    - First-Time Good Pieces: sum of Production Item.quantity for items whose
      *first* COMPLETED log today (with status in Pass + defect statuses)
      is 'Pass'.
    - Total Produced Pieces: sum of Production Item.quantity for all such items.
    """

    # Time filter: today
    current_time = now_datetime()
    start_time = current_time.replace(hour=0, minute=0, second=0, microsecond=0)
    end_time = current_time.replace(hour=23, minute=59, second=59, microsecond=999999)

    # Base filters on Item Scan Log
    base_filters = {
        "logged_time": ["between", [start_time, end_time]],
        "log_status": "Completed",
    }
    if workstation:
        base_filters["workstation"] = workstation
    if operation:
        base_filters["operation"] = operation
    if physical_cell:
        base_filters["physical_cell"] = physical_cell

    defect_statuses = [
        "QC Rework", "QC Rejected", "QC Recut",
        "SP Rework", "SP Rejected", "SP Recut",
    ]
    all_statuses = ["Pass"] + defect_statuses

    try:
        # Sorted so the first row per production_item is the earliest status today
        rows = frappe.get_all(
            "Item Scan Log",
            filters={**base_filters, "status": ["in", all_statuses]},
            fields=["production_item", "status", "logged_time", "creation"],
            order_by="production_item asc, logged_time asc, creation asc",
            limit=100000,
        )
    except Exception:
        return 0.0

    if not rows:
        return 0.0

    # Map: production_item -> first status seen today
    first_status_by_pi = {}
    for r in rows:
        pi = r.get("production_item")
        if not pi:
            continue
        if pi not in first_status_by_pi:
            first_status_by_pi[pi] = r.get("status")

    if not first_status_by_pi:
        return 0.0

    # Fetch quantities for all involved Production Items in one query
    pi_names = list(first_status_by_pi.keys())
    qty_map = {}
    for pi_row in frappe.get_all(
        "Production Item",
        filters={"name": ["in", pi_names]},
        fields=["name", "quantity"]
    ):
        # default to 1 if quantity is null/0
        qty_map[pi_row.name] = pi_row.quantity or 1

    total_qty = 0
    good_qty = 0

    for pi, first_status in first_status_by_pi.items():
        qty = qty_map.get(pi, 1) or 1  # safety fallback = 1
        total_qty += qty
        if first_status == "Pass":
            good_qty += qty

    if total_qty == 0:
        return 0.0

    return round((good_qty / total_qty) * 100, 2)


def get_wip(workstation, operation, physical_cell):
    """
    Operation WIP (inter-cell aware).

    For a given operation:

      WIP(op) = number of Production Items that:
        1) Have at least one COMPLETED log at ANY non-outsourced
           previous operation in the Operation Map
           (for the configured route source: CKP or Work Order)
           with status in GOOD_WIP_STATUSES; AND
        2) Do NOT have ANY COMPLETED log at this operation yet
           (even if that log is a defect status).

    Notes:
      - Previous operations are derived purely from Operation Map
        (parent = Cut Kit Plan OR Work Order, based on settings),
        ignoring outsourced operations defined in
        'Cut Kit Operations' (production_type = 'Outsourced').
      - physical_cell is ignored here on purpose so that WIP works
        across cells (e.g., cutting → sewing).
      - If `workstation` is provided, we only look at current-op
        scans done at that workstation; previous-op scans are
        aggregated across all workstations.
    """
    import frappe

    if not operation:
        return 0

    parenttype = _get_op_map_parenttype()

    # 1) Find previous in-house operations from Operation Map (global, not per cell),
    #    but restricted to the configured parenttype (CKP vs Work Order).
    opmap_rows = frappe.get_all(
        "Operation Map",
        filters={"next_operation": operation},
        fields=["operation", "parent", "parenttype"],
    )
    if not opmap_rows:
        return 0

    prev_ops = set()
    for r in opmap_rows:
        if r.get("parenttype") != parenttype:
            continue

        prev_op = r.get("operation")
        route_parent = r.get("parent")
        if not prev_op or not route_parent:
            continue

        # Check if this prev_op is marked as Outsourced under this parent
        is_outsourced = frappe.db.exists(
            "Cut Kit Operations",
            {
                "parent": route_parent,
                "operation": prev_op,
                "production_type": "Outsourced",
            },
        )
        if is_outsourced:
            continue

        prev_ops.add(prev_op)

    if not prev_ops:
        # No in-house previous operation for this op under the configured route source
        return 0

    # 2) All items that have "good" completed logs at *any* previous op
    prev_filters = {
        "operation": ["in", list(prev_ops)],
        "log_status": "Completed",
        "status": ["in", list(GOOD_WIP_STATUSES)],
    }
    prev_rows = frappe.get_all(
        "Item Scan Log",
        filters=prev_filters,
        fields=["production_item"],
        distinct=True,
    )
    prev_items = {r.get("production_item") for r in prev_rows if r.get("production_item")}
    if not prev_items:
        return 0

    # 3) Items that already have ANY completed log at the current op
    #    (any status, including defects → not WIP)
    curr_filters = {
        "operation": operation,
        "log_status": "Completed",
        "production_item": ["in", list(prev_items)],
    }
    # Optional slice by current workstation
    if workstation:
        curr_filters["workstation"] = workstation

    curr_rows = frappe.get_all(
        "Item Scan Log",
        filters=curr_filters,
        fields=["production_item"],
        distinct=True,
    )
    curr_items = {r.get("production_item") for r in curr_rows if r.get("production_item")}

    # 4) WIP = good at previous op, not yet scanned at current op
    wip_items = prev_items - curr_items
    return len(wip_items)


def get_cell_wip(workstation, operation, physical_cell):
    """
    Cell WIP (queue inside the whole cell).

    Definition:
      - Use Physical Cell's FIRST and LAST operations (for the configured
        route source: CKP or Work Order) to define the cell window.
      - Cell WIP = pieces that:
          • have a COMPLETED log at the FIRST in-house operation
            with status in GOOD_WIP_STATUSES; AND
          • do NOT have ANY completed log at the LAST in-house operation yet.

    - Outsourced operations are ignored:
      if first/last ops configured for the cell are outsourced, we fall back
      to the first / last *in-house* operations in that cell's route.
    """
    if not physical_cell:
        return 0

    route_parent, first_op, last_op = _get_cell_ckp_and_ends(physical_cell)
    if not route_parent:
        return 0

    outsourced_norms = _outsourced_ops_for_ckp_with_fallback(route_parent) or set()

    # If configured ends missing or outsourced, fall back to first/last in-house ops
    if not first_op or not last_op or _norm(first_op) in outsourced_norms or _norm(last_op) in outsourced_norms:
        route_ops = _get_inhouse_route_ops_for_cell(route_parent, physical_cell)
        if len(route_ops) < 2:
            return 0
        first_op, last_op = route_ops[0], route_ops[-1]

    # 1) Items that "entered" the cell = good completed at FIRST op
    first_filters = {
        "physical_cell": physical_cell,
        "operation": first_op,
        "log_status": "Completed",
        "status": ["in", list(GOOD_WIP_STATUSES)],
    }
    first_rows = frappe.get_all(
        "Item Scan Log",
        filters=first_filters,
        fields=["production_item"],
        distinct=True,
    )
    entered_items = {r.get("production_item") for r in first_rows if r.get("production_item")}
    if not entered_items:
        return 0

    # 2) Items that have already "exited" the cell = completed at LAST op
    last_filters = {
        "physical_cell": physical_cell,
        "operation": last_op,
        "log_status": "Completed",
        "production_item": ["in", list(entered_items)],
    }
    last_rows = frappe.get_all(
        "Item Scan Log",
        filters=last_filters,
        fields=["production_item"],
        distinct=True,
    )
    finished_items = {r.get("production_item") for r in last_rows if r.get("production_item")}

    # 3) Cell WIP = items that have entered but not yet finished
    wip_items = entered_items - finished_items
    return len(wip_items)


def get_running_style(workstation, operation, physical_cell):
    result = frappe.db.sql("""
            SELECT 
                itm.custom_style_master as style,
                itm.name as item
            FROM `tabItem Scan Log` sl
            INNER JOIN `tabProduction Item` pi on pi.name = sl.production_item
            INNER JOIN `tabTracking Order` tor on tor.name = pi.tracking_order
            INNER JOIN `tabItem` itm on itm.name = tor.item
            WHERE sl.physical_cell = %(physical_cell)s
            AND DATE(sl.creation) = CURDATE()
            ORDER BY sl.creation DESC LIMIT 1
        """, {'physical_cell': physical_cell}, as_dict=True)

    if not result:
        result = frappe.db.sql("""
            SELECT 
                itm.custom_style_master as style,
                itm.name as item
            FROM `tabItem Scan Log` sl
            INNER JOIN `tabProduction Item` pi on pi.name = sl.production_item
            INNER JOIN `tabTracking Order` tor on tor.name = pi.tracking_order
            INNER JOIN `tabItem` itm on itm.name = tor.item
            WHERE sl.physical_cell = %(physical_cell)s
            AND DATE(sl.creation) >= DATE_SUB(CURDATE(), INTERVAL 1 MONTH)
            ORDER BY sl.creation DESC LIMIT 1
        """, {'physical_cell': physical_cell}, as_dict=True)

    if not result:
        return None
    return result[0]


def get_operator_count(workstation=None, operation=None, physical_cell=None):
    if not physical_cell:
        frappe.throw("Physical Cell is required")

    today_val = nowdate()
    current_hour = now_datetime().hour  # timezone-aware

    results = frappe.db.sql("""
        SELECT value, hour
        FROM `tabOperator Attendance`
        WHERE physical_cell = %s AND DATE(hour) = %s
        ORDER BY hour ASC
    """, (physical_cell, today_val), as_dict=True)

    if not results:
        fallback = frappe.db.sql(
            "SELECT operator_count FROM `tabPhysical Cell` WHERE name = %s",
            (physical_cell,),
            as_dict=True,
        )
        fallback_count = fallback[0].operator_count if fallback else 0
        return {"count": fallback_count, "type": "plan"}

    filtered_results = [r for r in results if r.hour.hour <= current_hour]

    if not filtered_results:
        fallback = frappe.db.sql(
            "SELECT operator_count FROM `tabPhysical Cell` WHERE name = %s",
            (physical_cell,),
            as_dict=True,
        )
        fallback_count = fallback[0].operator_count if fallback else 0
        return {"count": fallback_count, "type": "plan"}

    avg_count = round(sum(r.value for r in filtered_results) / len(filtered_results))
    return {"count": avg_count, "type": ""}


'''
Efficiency apis
starts here
'''


@frappe.whitelist()
def get_efficiency_count(**kwargs):
    period = kwargs.get('period')
    if not period:
        frappe.throw("period is mandatory")

    if period not in ['today', 'current_hour', 'last_one_hour']:
        frappe.throw("Invalid period. Allowed values: today, current_hour, last_one_hour")

    workstation = kwargs.get('workstation')
    operation = kwargs.get('operation')
    physical_cell = kwargs.get('physical_cell')

    # Validate: At least one filter must be provided
    if not (physical_cell or operation or workstation):
        frappe.throw("At least one of physical_cell, operation, or workstation is required")

    # Time Period
    start_time, end_time = get_start_and_end_time(period)

    # Dynamic Filters
    filters = {
        "from_time": [">=", start_time],
        "to_time": ["<=", end_time]
    }
    if physical_cell:
        filters["physical_cell"] = physical_cell
    if operation:
        filters["operation"] = operation
    if workstation:
        filters["workstation"] = workstation

    total_produced_minutes, total_available_minutes, total_target_minutes = frappe.db.get_value(
        "Hourly Target",
        filters,
        ["SUM(produced_minutes)", "SUM(available_minutes)", "SUM(target_minutes)"]
    ) or (0, 0, 0)

    output_eff = 0
    target_eff = 0

    if total_available_minutes and total_available_minutes > 0:
        output_eff = round((total_produced_minutes / total_available_minutes) * 100, 2)
        target_eff = round((total_target_minutes / total_available_minutes) * 100, 2)

    return {
        "data": {
            "output": output_eff,
            "target": target_eff,
            "color": get_output_color(output_count=output_eff, ie_target=target_eff)
        }
    }


@frappe.whitelist()
def get_efficiency_line_graph(**kwargs):
    period = kwargs.get('period')
    if not period:
        frappe.throw("period is mandatory")

    if period not in ['today', 'current_hour', 'last_one_hour']:
        frappe.throw("Invalid period. Allowed values: today, current_hour, last_one_hour")

    workstation = kwargs.get('workstation')
    operation = kwargs.get('operation')
    physical_cell = kwargs.get('physical_cell')

    # Validate
    if not (physical_cell or operation or workstation):
        frappe.throw("At least one of physical_cell, operation, or workstation is required")

    start_time, end_time = get_start_and_end_time(period)

    # Dynamic SQL filter builder
    conditions = []
    params = []

    if physical_cell:
        conditions.append("H.physical_cell = %s")
        params.append(physical_cell)

    if operation:
        conditions.append("H.operation = %s")
        params.append(operation)

    if workstation:
        conditions.append("H.workstation = %s")
        params.append(workstation)

    conditions.append("H.from_time >= %s")
    conditions.append("H.to_time <= %s")
    params.append(start_time)
    params.append(end_time)

    where_clause = " AND ".join(conditions)

    hourly_data = frappe.db.sql(f"""
        SELECT
            H.from_time,
            H.to_time,
            H.produced_minutes,
            H.available_minutes,
            H.target_minutes
        FROM `tabHourly Target` H
        WHERE {where_clause}
        ORDER BY H.from_time ASC
    """, params, as_dict=True)

    hourly_output = []

    for row in hourly_data:
        available = row.available_minutes or 0
        produced = row.produced_minutes or 0
        target = row.target_minutes or 0

        output_eff = round((produced / available) * 100, 2) if available else 0
        target_eff = round((target / available) * 100, 2) if available else 0

        hour_label = f"{row.from_time.strftime('%H:%M')}-{row.to_time.strftime('%H:%M')}"
        hour = row.from_time.strftime('%H:%M')

        hourly_output.append({
            "hour": hour,
            "hour_label": hour_label,
            "output": output_eff,
            "target": target_eff,
            "color": get_output_color(output_count=output_eff, ie_target=target_eff)
        })

    return {
        "data": {
            "hourly_output": hourly_output
        }
    }
