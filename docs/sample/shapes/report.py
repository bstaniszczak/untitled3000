"""Print a small table of shapes."""

from __future__ import annotations

from shapes.geometry import Circle, Rectangle, Shape, total_area


def format_row(shape: Shape) -> str:
    return f"{shape.name:<10} {shape.area():>8.2f} {shape.perimeter():>8.2f}"


def format_table(shapes: list[Shape]) -> str:
    lines = [f"{'shape':<10} {'area':>8} {'perim.':>8}"]
    lines += [format_row(s) for s in shapes]
    lines.append(f"{'total':<10} {total_area(shapes):>8.2f}")
    return "\n".join(lines)


def main() -> None:
    shapes: list[Shape] = [Rectangle(3, 4), Circle(1.5), Rectangle(2, 2)]
    print(format_table(shapes))


if __name__ == "__main__":
    main()
