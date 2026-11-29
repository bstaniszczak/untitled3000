"""Prices are stored in cents and shown with VAT."""

VAT_RATE = 0.05  # books have a reduced rate


def with_vat(cents: int, rate: float = VAT_RATE) -> int:
    """The gross price: the net price plus VAT, rounded to the nearest cent."""
    return round(cents * (1 + rate))


def format_price(cents: int) -> str:
    """Show a price in cents as euros: ``1999`` becomes ``"19.99 €"``."""
    return f"{cents // 100}.{cents % 100:02d} €"
