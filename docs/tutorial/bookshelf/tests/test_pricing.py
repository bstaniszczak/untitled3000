import pytest

from books.pricing import format_price, with_vat


@pytest.mark.parametrize(
    ("net", "gross"),
    [
        (1000, 1050),
        (1999, 2099),
        (0, 0),
    ],
)
def test_with_vat(net: int, gross: int) -> None:
    assert with_vat(net) == gross


def test_format_price() -> None:
    assert format_price(2099) == "20.99 €"
    assert format_price(5) == "0.05 €"
