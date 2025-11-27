from datetime import datetime, timedelta, time as dtime
import random
import abc
import math
import frappe


class TargetService(abc.ABC):

    @abc.abstractmethod
    def get_total_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        pass

    @abc.abstractmethod
    def get_hourly_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> dict:
        pass

    @abc.abstractmethod
    def get_defective_unit_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        pass

    @abc.abstractmethod
    def get_defects_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        pass


class LiveTargetService(TargetService):

    _instance = None
    _initialized = False

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(LiveTargetService, cls).__new__(cls)
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    @staticmethod
    def _debug_log(title: str, data):
        """Helper to log debug info safely."""
        try:
            msg = frappe.as_json(data, indent=2, sort_keys=True)
        except Exception:
            msg = str(data)
        frappe.log_error(message=msg, title=title)

    @staticmethod
    def _normalize_to_time(value):
        """
        Normalize various DB types to a time-of-day (datetime.time).

        Handles:
        - datetime.time  -> returned as-is
        - datetime       -> .time()
        - str            -> parsed as HH:MM or HH:MM:SS
        - timedelta      -> converted from midnight (Duration field)
        - None           -> None
        """
        from datetime import time as _time, datetime as _dt, timedelta as _td

        if value is None:
            return None

        # Already a time
        if isinstance(value, _time):
            return value

        # Datetime -> take .time()
        if isinstance(value, _dt):
            return value.time()

        # Duration / timedelta -> offset from midnight
        if isinstance(value, _td):
            total_seconds = int(value.total_seconds())
            hours = (total_seconds // 3600) % 24
            minutes = (total_seconds % 3600) // 60
            seconds = total_seconds % 60
            return _time(hour=hours, minute=minutes, second=seconds)

        # String -> parse best effort
        if isinstance(value, str):
            for fmt in ("%H:%M:%S", "%H:%M"):
                try:
                    return _dt.strptime(value, fmt).time()
                except ValueError:
                    continue
            # Last-resort: log and return None
            LiveTargetService._debug_log(
                "LiveTargetService::_normalize_to_time (parse_error)",
                {"value": value},
            )
            return None

        # Unknown type -> log and return None
        LiveTargetService._debug_log(
            "LiveTargetService::_normalize_to_time (unknown_type)",
            {"value": str(value), "type": str(type(value))},
        )
        return None

    @staticmethod
    def get_physical_cell_hours(physical_cell: str):
        """
        Return (start_time, end_time) for the given Physical Cell.

        Assumes "Physical Cell" Doctype has fields:
        - cell_number  (used as key)
        - start_time   (Time / Duration)
        - end_time     (Time / Duration)
        """
        if not physical_cell:
            return None, None

        doc = frappe.db.get_value(
            "Physical Cell",
            {"cell_number": physical_cell},   # <-- IMPORTANT: correct field
            ["start_time", "end_time"],
            as_dict=True
        )

        if not doc:
            LiveTargetService._debug_log(
                "LiveTargetService::get_physical_cell_hours (no_doc)",
                {"physical_cell": physical_cell},
            )
            return None, None

        raw_start = doc.start_time
        raw_end = doc.end_time

        start = LiveTargetService._normalize_to_time(raw_start)
        end = LiveTargetService._normalize_to_time(raw_end)

        LiveTargetService._debug_log(
            "LiveTargetService::get_physical_cell_hours",
            {
                "physical_cell": physical_cell,
                "raw_start": str(raw_start),
                "raw_end": str(raw_end),
                "start_normalized": str(start),
                "end_normalized": str(end),
                "start_type": str(type(raw_start)),
                "end_type": str(type(raw_end)),
            },
        )
        return start, end

    def _add_physical_cell_time_filter(self, inputs: dict, conditions: list, values: dict):
        """
        Restrict query to full hourly blocks that fall within the Physical Cell
        working window, rounded to full hours.

        Example:
        - cell_start = 09:15 -> use 09:00 as lower bound
        - cell_end   = 17:30 -> use 18:00 as upper bound

        We then include only rows where:
        TIME(from_time) >= cell_start_hour
        AND TIME(to_time)   <= cell_end_hour
        """
        self._debug_log(
            "LiveTargetService::_add_physical_cell_time_filter (before)",
            {
                "inputs": inputs,
                "conditions_before": list(conditions),
                "values_before": dict(values),
            },
        )

        physical_cell = inputs.get("physical_cell")
        if not physical_cell:
            self._debug_log(
                "LiveTargetService::_add_physical_cell_time_filter (no_physical_cell)",
                {"inputs": inputs},
            )
            return

        cell_start, cell_end = self.get_physical_cell_hours(physical_cell)
        if not (cell_start and cell_end):
            self._debug_log(
                "LiveTargetService::_add_physical_cell_time_filter (no_cell_hours)",
                {
                    "physical_cell": physical_cell,
                    "cell_start": str(cell_start),
                    "cell_end": str(cell_end),
                },
            )
            return

        # Only handle non-overnight shifts for now
        if cell_end <= cell_start:
            self._debug_log(
                "LiveTargetService::_add_physical_cell_time_filter (overnight_or_invalid)",
                {
                    "physical_cell": physical_cell,
                    "cell_start": str(cell_start),
                    "cell_end": str(cell_end),
                    "message": "End <= Start; skipping time filter",
                },
            )
            return

        # Floor start to previous hour: e.g. 09:15 -> 09:00
        start_hour = dtime(cell_start.hour, 0, 0)

        # Ceil end to next hour if it has minutes/seconds: 17:30 -> 18:00
        if cell_end.minute or cell_end.second:
            dummy_dt = datetime.combine(datetime.today().date(), cell_end) + timedelta(hours=1)
            end_hour = dtime(dummy_dt.hour, 0, 0)
        else:
            # Exactly on the hour, keep as-is: 17:00 -> 17:00
            end_hour = dtime(cell_end.hour, 0, 0)

        start_str = start_hour.strftime("%H:%M:%S")
        end_str = end_hour.strftime("%H:%M:%S")

        # Only include hourly rows fully inside [start_hour, end_hour]
        conditions.append("TIME(`from_time`) >= %(cell_start_hour)s")
        conditions.append("TIME(`to_time`)   <= %(cell_end_hour)s")

        values["cell_start_hour"] = start_str
        values["cell_end_hour"] = end_str

        self._debug_log(
            "LiveTargetService::_add_physical_cell_time_filter (after)",
            {
                "physical_cell": physical_cell,
                "raw_cell_start": str(cell_start),
                "raw_cell_end": str(cell_end),
                "cell_start_hour_floor": start_str,
                "cell_end_hour_ceil": end_str,
                "conditions_after": list(conditions),
                "values_after": dict(values),
            },
        )

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    def get_total_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        """
        Returns the sum of 'target' from Hourly Target based on filters and date range using SQL.
        For Physical Cell:
          - if cell starts at 09:15, we include 09:00–10:00 (and subsequent hours)
          - if cell ends at 17:30, we include 17:00–18:00
        No prorata distribution; we take full hourly blocks.
        """
        conditions = ["`from_time` < %(to_date)s", "`to_time` > %(from_date)s"]
        values = {"from_date": from_date, "to_date": to_date}

        # Optional filters
        for key in ["physical_cell", "operation", "workstation"]:
            if inputs.get(key):
                conditions.append(f"`{key}` = %({key})s")
                values[key] = inputs[key]

        self._add_physical_cell_time_filter(inputs, conditions, values)

        where_clause = " AND ".join(conditions)
        query = f"""
            SELECT SUM(target) AS total_target
            FROM `tabHourly Target`
            WHERE {where_clause}
        """

        result = frappe.db.sql(query, values, as_dict=True)
        total = (result[0].get("total_target") or 0.0) if result else 0.0

        self._debug_log(
            "LiveTargetService::get_total_target",
            {
                "inputs": inputs,
                "from_date": from_date.isoformat() if from_date else None,
                "to_date": to_date.isoformat() if to_date else None,
                "where_clause": where_clause,
                "values": values,
                "raw_result": result,
                "total_target": total,
            },
        )

        return total

    def get_hourly_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> dict:
        """
        Returns hour-wise target for the given filters and date range.
        Assumes each row in `tabHourly Target` represents a 1-hour block.
        """
        conditions = ["`from_time` < %(to_date)s", "`to_time` > %(from_date)s"]
        values = {"from_date": from_date, "to_date": to_date}

        for key in ["physical_cell", "operation", "workstation"]:
            if inputs.get(key):
                conditions.append(f"`{key}` = %({key})s")
                values[key] = inputs[key]

        self._add_physical_cell_time_filter(inputs, conditions, values)

        where_clause = " AND ".join(conditions)
        query = f"""
            SELECT from_time, to_time, target
            FROM `tabHourly Target`
            WHERE {where_clause}
        """

        rows = frappe.db.sql(query, values, as_dict=True)

        hourly_targets = {}
        current_time = from_date.replace(minute=0, second=0, microsecond=0)
        end_time = to_date.replace(minute=0, second=0, microsecond=0)

        while current_time <= end_time:
            hourly_targets[current_time] = 0.0
            current_time += timedelta(hours=1)

        for row in rows:
            bucket_start = row["from_time"].replace(minute=0, second=0, microsecond=0)
            if bucket_start not in hourly_targets:
                hourly_targets[bucket_start] = 0.0
            hourly_targets[bucket_start] += row["target"] or 0.0

        hourly_preview = []
        for idx, (k, v) in enumerate(sorted(hourly_targets.items(), key=lambda x: x[0])):
            if idx >= 24:
                break
            hourly_preview.append({"hour": k.isoformat(), "target": v})

        self._debug_log(
            "LiveTargetService::get_hourly_target",
            {
                "inputs": inputs,
                "from_date": from_date.isoformat() if from_date else None,
                "to_date": to_date.isoformat() if to_date else None,
                "where_clause": where_clause,
                "values": values,
                "row_count": len(rows),
                "rows_sample": rows[:10],
                "hourly_targets_preview": hourly_preview,
            },
        )

        return hourly_targets

    def get_defective_unit_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        conditions = ["`from_time` < %(to_date)s", "`to_time` > %(from_date)s"]
        values = {"from_date": from_date, "to_date": to_date}

        for key in ["physical_cell", "operation", "workstation"]:
            if inputs.get(key):
                conditions.append(f"`{key}` = %({key})s")
                values[key] = inputs[key]

        self._add_physical_cell_time_filter(inputs, conditions, values)

        where_clause = " AND ".join(conditions)
        query = f"""
            SELECT SUM(defective_unit_limit) AS limit_value
            FROM `tabHourly Target`
            WHERE {where_clause}
        """

        result = frappe.db.sql(query, values, as_dict=True)
        limit_value = (result[0].get("limit_value") or 0.0) if result else 0.0

        self._debug_log(
            "LiveTargetService::get_defective_unit_limit",
            {
                "inputs": inputs,
                "from_date": from_date.isoformat() if from_date else None,
                "to_date": to_date.isoformat() if to_date else None,
                "where_clause": where_clause,
                "values": values,
                "raw_result": result,
                "limit_value": limit_value,
            },
        )

        return limit_value

    def get_defects_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        conditions = ["`from_time` < %(to_date)s", "`to_time` > %(from_date)s"]
        values = {"from_date": from_date, "to_date": to_date}

        for key in ["physical_cell", "operation", "workstation"]:
            if inputs.get(key):
                conditions.append(f"`{key}` = %({key})s")
                values[key] = inputs[key]

        self._add_physical_cell_time_filter(inputs, conditions, values)

        where_clause = " AND ".join(conditions)
        query = f"""
            SELECT SUM(defects_limit) AS limit_value
            FROM `tabHourly Target`
            WHERE {where_clause}
        """

        result = frappe.db.sql(query, values, as_dict=True)
        limit_value = (result[0].get("limit_value") or 0.0) if result else 0.0

        self._debug_log(
            "LiveTargetService::get_defects_limit",
            {
                "inputs": inputs,
                "from_date": from_date.isoformat() if from_date else None,
                "to_date": to_date.isoformat() if to_date else None,
                "where_clause": where_clause,
                "values": values,
                "raw_result": result,
                "limit_value": limit_value,
            },
        )

        return limit_value


class ConfigTargetService(TargetService):

    _instance = None
    _initialized = False

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(ConfigTargetService, cls).__new__(cls)
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True

    def get_total_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        total = math.ceil(random.uniform(1000.0, 5000.0))
        frappe.log_error(
            message=f"ConfigTargetService::get_total_target -> {total}",
            title="ConfigTargetService Debug",
        )
        return total

    def get_hourly_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> dict:
        hourly_targets = {}
        current_time = from_date.replace(minute=0, second=0, microsecond=0)
        end_time = to_date.replace(minute=0, second=0, microsecond=0)

        while current_time <= end_time:
            hourly_targets[current_time] = random.uniform(50.0, 250.0)
            current_time += timedelta(hours=1)

        try:
            preview = [
                {"hour": k.isoformat(), "target": v}
                for k, v in list(sorted(hourly_targets.items(), key=lambda x: x[0]))[:10]
            ]
            frappe.log_error(
                message=frappe.as_json(preview, indent=2),
                title="ConfigTargetService::get_hourly_target",
            )
        except Exception:
            pass

        return hourly_targets

    def get_defective_unit_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        limit_val = math.ceil(random.uniform(10.0, 50.0))
        frappe.log_error(
            message=f"ConfigTargetService::get_defective_unit_limit -> {limit_val}",
            title="ConfigTargetService Debug",
        )
        return limit_val

    def get_defects_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        limit_val = math.ceil(random.uniform(20.0, 100.0))
        frappe.log_error(
            message=f"ConfigTargetService::get_defects_limit -> {limit_val}",
            title="ConfigTargetService Debug",
        )
        return limit_val
