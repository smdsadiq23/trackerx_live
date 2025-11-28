import frappe


def _get_parents_from_switch_log(child_pi_name: str) -> list[str]:
    """
    Helper: given a child production_item, find all 'from_production_items'
    that are parents of this production_item in Switch Log.
    """
    if not child_pi_name:
        return []

    # All switch logs where this PI is in 'to_production_items'
    switch_log_names = frappe.get_all(
        "Switch Log Production Item",
        filters={
            "parenttype": "Switch Log",
            "parentfield": "to_production_items",
            "production_item": child_pi_name,
        },
        pluck="parent",
    )
    if not switch_log_names:
        return []

    parent_pis = frappe.get_all(
        "Switch Log Production Item",
        filters={
            "parent": ["in", switch_log_names],
            "parenttype": "Switch Log",
            "parentfield": "from_production_items",
        },
        pluck="production_item",
    )

    # Deduplicate + drop None
    return list({p for p in parent_pis if p})


def _get_parent_from_bundle_config(pi_name: str) -> str | None:
    """
    Helper: resolve parent via Tracking Order Bundle Configuration:

      Production Item.bundle_configuration -> TOBC.parent_production_item
    """
    if not pi_name:
        return None

    bc_name = frappe.db.get_value("Production Item", pi_name, "bundle_configuration")
    if not bc_name:
        return None

    parent_pi = frappe.db.get_value(
        "Tracking Order Bundle Configuration",
        bc_name,
        "parent_production_item",
    )
    return parent_pi or None


def get_all_parent_production_items(production_item_name):
    """
    Recursively find all parent production items.

    Sources of truth:

      1) Switch Log:
         - where this PI appears in 'to_production_items'
         - parents are 'from_production_items' of those logs

      2) Tracking Order Bundle Configuration:
         - PI.bundle_configuration -> TOBC.parent_production_item

    No heuristics on tracking_order/component/size/etc.,
    so we don't accidentally pull siblings as parents.
    """
    all_parents: list[str] = []
    visited: set[str] = set()

    def _walk(pi_name: str):
        if not pi_name or pi_name in visited:
            return

        visited.add(pi_name)

        # 1) Parents via Switch Log
        for parent_name in _get_parents_from_switch_log(pi_name):
            if parent_name and parent_name not in all_parents:
                all_parents.append(parent_name)
                _walk(parent_name)

        # 2) Parent via Bundle Configuration parent_production_item
        parent_pi = _get_parent_from_bundle_config(pi_name)
        if parent_pi and parent_pi not in all_parents:
            all_parents.append(parent_pi)
            _walk(parent_pi)

    _walk(production_item_name)
    return all_parents


def get_all_parent_production_items_detailed(production_item_name):
    """
    Recursively find all parent production items with relationship details.

    Each result dict can come from:
      - Switch Log (relation_type = 'Switch Log')
      - Bundle Configuration (relation_type = 'Bundle Configuration')

    Returns:
        list[dict]: [
          {
            "production_item": <parent_pi>,
            "relation_type": "Switch Log" | "Bundle Configuration",
            "switch_log": <Switch Log name or None>,
            "switch_type": <switch_type or None>,
            "switched_on": <datetime or None>,
            "switched_by": <user or None>,
            "level": <int recursion depth>
          },
          ...
        ]
    """
    results: list[dict] = []
    visited: set[str] = set()

    def _walk(pi_name: str, level: int = 0):
        if not pi_name or pi_name in visited:
            return

        visited.add(pi_name)

        # --- 1) Switch Log relationships ---
        switch_logs = frappe.get_all(
            "Switch Log Production Item",
            filters={
                "parenttype": "Switch Log",
                "parentfield": "to_production_items",
                "production_item": pi_name,
            },
            pluck="parent",
        )

        for sl_name in switch_logs:
            switch_log = frappe.get_doc("Switch Log", sl_name)

            parent_items = frappe.get_all(
                "Switch Log Production Item",
                filters={
                    "parent": sl_name,
                    "parenttype": "Switch Log",
                    "parentfield": "from_production_items",
                },
                pluck="production_item",
            )

            for parent_name in parent_items:
                if not parent_name:
                    continue
                results.append({
                    "production_item": parent_name,
                    "relation_type": "Switch Log",
                    "switch_log": sl_name,
                    "switch_type": switch_log.switch_type,
                    "switched_on": switch_log.switched_on,
                    "switched_by": switch_log.switched_by,
                    "level": level,
                })
                _walk(parent_name, level + 1)

        # --- 2) Bundle Configuration relationship ---
        parent_pi = _get_parent_from_bundle_config(pi_name)
        if parent_pi:
            results.append({
                "production_item": parent_pi,
                "relation_type": "Bundle Configuration",
                "switch_log": None,
                "switch_type": None,
                "switched_on": None,
                "switched_by": None,
                "level": level,
            })
            _walk(parent_pi, level + 1)

    _walk(production_item_name)

    # Deduplicate (by parent + relation_type + switch_log)
    unique_results = []
    seen = set()
    for r in results:
        key = (r["production_item"], r["relation_type"], r.get("switch_log"))
        if key in seen:
            continue
        seen.add(key)
        unique_results.append(r)

    return unique_results
