"""The Pinout page's pure row filter ``data/webview/pinout/filter.js`` under node (skipped
without node)."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from untitled3000.core.paths import package_data_dir

NODE = shutil.which("node")
FILTER = package_data_dir() / "webview" / "pinout" / "filter.js"

SCRIPT = r"""
const f = require(process.argv[1]);
const rows = [
  {gpio: 4, search: "gpio4 gpio 4 adc2_ch0 t0 rtc", has: ["adc", "touch", "pwm"],
   used: true, free: false},
  {gpio: 14, search: "gpio14 gpio 14 flash", has: ["adc"], used: false, free: false},
  {gpio: 23, search: "gpio23 gpio 23 led", has: ["pwm"], used: false, free: true},
];
const g = (flt) => f.filterRows(rows, flt).map(r => r.gpio);
console.log(JSON.stringify({
  none: g({}),
  number: g({text: "4"}),
  gpioWord: g({text: "GPIO14"}),
  substring: g({text: "flash"}),
  tokens: g({text: "adc rtc"}),
  noMatch: g({text: "adc led"}),
  used: g({used: true}),
  free: g({free: true}),
  caps: g({caps: ["adc"]}),
  capsAnd: g({caps: ["adc", "touch"]}),
  combined: g({text: "led", free: true, caps: ["pwm"]}),
}));
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_filter() -> None:
    assert NODE is not None
    r = subprocess.run(
        [NODE, "-e", SCRIPT, str(FILTER)], capture_output=True, text=True, timeout=30, check=False
    )
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {
        "none": [4, 14, 23],
        "number": [4],
        "gpioWord": [14],
        "substring": [14],
        "tokens": [4],
        "noMatch": [],
        "used": [4],
        "free": [23],
        "caps": [4, 14],
        "capsAnd": [4],
        "combined": [23],
    }
