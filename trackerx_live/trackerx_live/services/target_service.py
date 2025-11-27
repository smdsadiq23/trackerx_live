from datetime import datetime, timedelta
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
    def get_defective_unit_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> dict:
        pass

    @abc.abstractmethod
    def get_defects_limit(self, inputs: dict, from_date: datetime, to_date: datetime) -> dict:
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


    from datetime import time

    @staticmethod
    def get_physical_cell_hours(physical_cell: str):
        if not physical_cell:
            return None, None

        doc = frappe.db.get_value(
            "Physical Cell",
            {"cell_name": physical_cell},
            ["start_time", "end_time"],
            as_dict=True
        )

        if not doc:
            return None, None

        # Ensure they are time objects (Frappe usually returns this)
        start = doc.start_time
        end = doc.end_time

        if isinstance(start, str):
            from datetime import datetime as dt
            start = dt.strptime(start, "%H:%M:%S").time()
        if isinstance(end, str):
            from datetime import datetime as dt
            end = dt.strptime(end, "%H:%M:%S").time()

        return start, end

    def _add_physical_cell_time_filter(self, inputs: dict, conditions: list, values: dict):
        """
        Adds time-of-day overlap conditions based on Physical Cell operating hours.
        Converts time objects to 'HH:MM:SS' strings for SQL compatibility.
        """
        if not inputs.get("physical_cell"):
            return

        cell_start, cell_end = self.get_physical_cell_hours(inputs["physical_cell"])
        if not (cell_start and cell_end):
            return

        # Only handle non-overnight shifts
        if cell_end > cell_start:
            # Convert time objects to 'HH:MM:SS' strings
            start_str = cell_start.strftime("%H:%M:%S")
            end_str = cell_end.strftime("%H:%M:%S")
            
            conditions.append("TIME(`from_time`) < %(cell_end_str)s")
            conditions.append("TIME(`to_time`) > %(cell_start_str)s")
            values["cell_start_str"] = start_str
            values["cell_end_str"] = end_str     


    def get_total_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> float:
        """
        Returns the sum of 'target' from Hourly Target based on filters and date range using SQL.
        Respects Physical Cell operating hours (e.g., 09:15–17:30).
        """
        conditions = ["`from_time` < %(to_date)s", "`to_time` > %(from_date)s"]
        values = {"from_date": from_date, "to_date": to_date}

        # Optional filters
        for key in ["physical_cell", "operation", "workstation"]:
            if key in inputs and inputs[key]:
                conditions.append(f"`{key}` = %({key})s")
                values[key] = inputs[key]

        # Apply Physical Cell operating hours filter
        self._add_physical_cell_time_filter(inputs, conditions, values)

        where_clause = " AND ".join(conditions)
        query = f"""
            SELECT SUM(target) as total_target
            FROM `tabHourly Target`
            WHERE {where_clause}
        """
        result = frappe.db.sql(query, values, as_dict=True)
        return result[0]["total_target"] or 0.0


    def get_hourly_target(self, inputs: dict, from_date: datetime, to_date: datetime) -> dict:
        """
        Returns hour-wise target for the given filters and date range.
        Distributes each record's target evenly across the hours it covers.
        Respects Physical Cell operating hours.
        """
        conditions = ["`from_time` < %(to_date)s", "`to_time` > %(from_date)s"]
        values = {"from_date": from_date, "to_date": to_date}

        # Add optional filters
        for key in ["physical_cell", "operation", "workstation"]:
            if key in inputs and inputs[key]:
                conditions.append(f"`{key}` = %({key})s")
                values[key] = inputs[key]

        # Apply Physical Cell operating hours filter
        self._add_physical_cell_time_filter(inputs, conditions, values)

        where_clause = " AND ".join(conditions)
        query = f"""
            SELECT from_time, to_time, target
            FROM `tabHourly Target`
            WHERE {where_clause}
        """
        results = frappe.db.sql(query, values, as_dict=True)

        # Prepare hourly buckets
        hourly_targets = {}
        current_time = from_date.replace(minute=0, second=0, microsecond=0)
        while current_time <= to_date:
            hourly_targets[current_time] = 0.0
            current_time += timedelta(hours=1)

        # Distribute each target across hours it spans
        for row in results:
            start = max(from_date, row["from_time"])
            end = min(to_date, row["to_time"])

            if end <= start:
                continue

            # Calculate number of hours covered
            total_hours = (end - start).total_seconds() / 3600.0
            if total_hours <= 0:
                continue

            target_per_hour = row["target"] / total_hours

            # Assign to each hour bucket
            hour_pointer = start.replace(minute=0, second=0, microsecond=0)
            while hour_pointer < end:
                next_hour = hour_pointer + timedelta(hours=1)
                overlap = (min(end, next_hour) - max(start, hour_pointer)).total_seconds() / 3600.0
                if overlap > 0:
                    hourly_targets[hour_pointer] += target_per_hour * overlap
                hour_pointer = next_hour

        return hourly_targets

    
    def get_defective_unit_limit(self, inputs, from_date, to_date):
        """
        Returns the sum of 'target' from Hourly Target based on filters and date range using SQL.
        """
        conditions = ["`from_time` < %(to_date)s", "`to_time` > %(from_date)s"]
        values = {"from_date": from_date, "to_date": to_date}

        # Optional filters
        for key in ["physical_cell", "operation", "workstation"]:
            if key in inputs and inputs[key]:
                conditions.append(f"`{key}` = %({key})s")
                values[key] = inputs[key]

        where_clause = " AND ".join(conditions)

        query = f"""
            SELECT SUM(defective_unit_limit) as limit
            FROM `tabHourly Target`
            WHERE {where_clause}
        """
    
    def get_defects_limit(self, inputs, from_date, to_date):
        """
        Returns the sum of 'target' from Hourly Target based on filters and date range using SQL.
        """
        conditions = ["`from_time` < %(to_date)s", "`to_time` > %(from_date)s"]
        values = {"from_date": from_date, "to_date": to_date}

        # Optional filters
        for key in ["physical_cell", "operation", "workstation"]:
            if key in inputs and inputs[key]:
                conditions.append(f"`{key}` = %({key})s")
                values[key] = inputs[key]

        where_clause = " AND ".join(conditions)

        query = f"""
            SELECT SUM(defects_limit) as limit
            FROM `tabHourly Target`
            WHERE {where_clause}
        """
    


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
        while current_time <= to_date:
            # Simulate a live data point
            hourly_targets[current_time] = random.uniform(50.0, 250.0)
            current_time += timedelta(hours=1)
        return hourly_targets
    

