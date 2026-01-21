class DecoupleCoupleContext:

    def __init__(self, ws_id: str, bundle_tag: str, unit_tags: list[str]):
        self.ws_id = ws_id
        self.bundle_tag = bundle_tag
        self.unit_tags = unit_tags

        # Output DTOs:
        self.decouple_couple_input = None
        self.decouple_couple_output = None

        # Flags:
        self.scraping_required = False
        self.minimum_bundle_quantity = None
