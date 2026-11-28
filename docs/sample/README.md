# Shapes

A tiny sample project: plane shapes with an **area** and a **perimeter**, and a report
that prints them as a table. It is used for the screenshots in the documentation.

## Shapes

| Shape     | Parameters      | Area      |
|-----------|-----------------|-----------|
| Rectangle | width, height   | w · h     |
| Circle    | radius          | π · r²    |

## Usage

```python
from shapes.geometry import Circle, Rectangle, total_area

print(total_area([Rectangle(3, 4), Circle(1.5)]))
```

## How it fits together

```mermaid
flowchart LR
    report[report.py] --> geometry[geometry.py]
    tests[test_geometry.py] --> geometry
```

- [ ] Add a triangle
- [x] Print a table
