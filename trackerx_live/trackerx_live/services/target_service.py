from datetime import datetime, timedelta, time as dtime
import random
import abc
import math
import frappe

from trackerx_live.trackerx_live.utils.clean_param import _clean_kwargs

_INPUT_KEYS = ("physical_cell", "operation", "workstation", "device_id", "period")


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

        if isinstance(value, _time):
            return value

        if isinstance(value, _dt):
            return value.time()

        if isinstance(value, _td):
            total_seconds = int(value.total_seconds())
            hours = (total_seconds // 3600) % 24
            minutes = (total_seconds % 3600) // 60
            seconds = total_seconds % 60
            return _time(hour=hours, minute=minutes, second=seconds)

        if isinstance(value, str):
            for fmt in ("%H:%M:%S", "%H:%M"):
                try:
                    return _dt.strptime(value, fmt).time()
                except ValueError:
                    continue
            return None

        return None

    @staticmethod
    def get_physical_cell_hours(physical_cell: str):
        """
        Return (start_time, end_time) for the given Physical Cell as time objects.
        """
        if not physical_cell:
            return None, None

        doc = frappe.db.get_value(
            "Physical Cell",
            {"cell_number": physical_cell},
            ["start_time", "end_time"],
            as_dict=True
        )

        if not doc:
            return None, None

        start = LiveTargetService._normalize_to_time(doc.start_time)
        end = LiveTargetService._normalize_to_time(doc.end_time)

        return start, end

    def _add_physical_cell_time_filter(self, inputs: dict, conditions: list, values: dict):
        """
        Restrict query to full hourly blocks that fall within the Physical Cell
        working window, rounded to full hours.
        """
        physical_cell = inputs.get("physical_cell")
        if not physical_cell:
            return

        cell_start, cell_end = self.get_physical_cell_hours(physical_cell)
        if not (cell_start and cell_end):
            return

        if cell_end <= cell_start:
            return

        start_hour = dtime(cell_start.hour, 0, 0)

        if cell_end.minute or cell_end.second:
            dummy_dt = datetime.combine(datetime.today().date(), cell_end) + timedelta(hours=1)
            end_hour = dtime(dummy_dt.hour, 0, 0)
        else:
            end_hour = dtime(cell_end.hour, 0, 0)

        start_str = start_hour.strftime("%H:%M:%S")
        end_str = end_hour.strftime("%H:%M:%S")

        conditions.append("TIME(`from_time`) >= %(cell_start_hour)s")
        conditions.append("TIME(`to_time`)   <= %(cell_end_hour)s")

        values["cell_start_hour"] = start_str
        values["cell_end_hour"] = end_str

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    def get_total_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        inputs = _clean_kwargs(inputs, *_INPUT_KEYS)

        conditions = ["`from_time` < %(to_date)s", "`to_time` > %(from_date)s"]
        values = {"from_date": from_date, "to_date": to_date}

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
        return (result[0].get("total_target") or 0.0) if result else 0.0

    def get_hourly_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> dict:
        inputs = _clean_kwargs(inputs, *_INPUT_KEYS)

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

        return hourly_targets

    def get_defective_unit_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        inputs = _clean_kwargs(inputs, *_INPUT_KEYS)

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
        return (result[0].get("limit_value") or 0.0) if result else 0.0

    def get_defects_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        inputs = _clean_kwargs(inputs, *_INPUT_KEYS)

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
        return (result[0].get("limit_value") or 0.0) if result else 0.0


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
        return math.ceil(random.uniform(1000.0, 5000.0))

    def get_hourly_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> dict:
        hourly_targets = {}
        current_time = from_date.replace(minute=0, second=0, microsecond=0)
        end_time = to_date.replace(minute=0, second=0, microsecond=0)

        while current_time <= end_time:
            hourly_targets[current_time] = random.uniform(50.0, 250.0)
            current_time += timedelta(hours=1)

        return hourly_targets

    def get_defective_unit_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        return math.ceil(random.uniform(10.0, 50.0))

    def get_defects_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        return math.ceil(random.uniform(20.0, 100.0))