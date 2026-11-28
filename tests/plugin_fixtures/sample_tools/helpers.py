"""A second module of the sample plugin, imported relatively."""

from __future__ import annotations


def greet(greeting: str, name: str) -> str:
    return f"{greeting}, {name}!"
