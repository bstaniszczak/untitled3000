import math

from shapes.geometry import Circle, Rectangle, largest, total_area


def test_rectangle() -> None:
    r = Rectangle(3, 4)
    assert r.area() == 12
    assert r.perimeter() == 14


def test_circle() -> None:
    assert math.isclose(Circle(1).area(), math.pi)


def test_total_and_largest() -> None:
    shapes = [Rectangle(1, 1), Rectangle(2, 3)]
    assert total_area(shapes) == 7
    assert largest(shapes) == Rectangle(2, 3)
    assert largest([]) is None
