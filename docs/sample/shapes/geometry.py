"""Plane shapes with an area and a perimeter."""

from __future__ import annotations

import math
from dataclasses import dataclass


class Shape:
    """Base class: every shape knows its name, area and perimeter."""

    name = "shape"

    def area(self) -> float:
        raise NotImplementedError

    def perimeter(self) -> float:
        raise NotImplementedError


@dataclass
class Rectangle(Shape):
    width: float
    height: float
    name = "rectangle"

    def area(self) -> float:
        return self.width * self.height

    def perimeter(self) -> float:
        return 2 * (self.width + self.height)


@dataclass
class Circle(Shape):
    radius: float
    name = "circle"

    def area(self) -> float:
        return math.pi * self.radius**2

    def perimeter(self) -> float:
        return 2 * math.pi * self.radius


def total_area(shapes: list[Shape]) -> float:
    """Sum of the areas of ``shapes``."""
    return sum(s.area() for s in shapes)


def largest(shapes: list[Shape]) -> Shape | None:
    """The shape with the biggest area, or None for an empty list."""
    return max(shapes, key=lambda s: s.area(), default=None)
