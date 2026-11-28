def with_vat(cents: int, rate: float = 0.23) -> int:
    """Gross price in cents (a breakpoint target for the debugging tests)."""
    gross = cents * (1 + rate)
    return round(gross)
