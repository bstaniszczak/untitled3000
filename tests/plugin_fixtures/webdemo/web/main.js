// The demo pane: an ES module importing another, a local fetch of JSON and of a wasm file.
import { add, item } from "./lib/util.js";

const status = document.getElementById("status");
const log = document.getElementById("log");

// the page's own handler is the first one, so messages posted before the page loaded
// reach it; it reports each back for the tests
u3k.onMessage((msg) => {
  log.appendChild(item(JSON.stringify(msg)));
  u3k.post({ kind: "got", m: msg });
});

async function selfTest() {
  const report = { kind: "loaded", module: add(2, 3) === 5, origin: location.origin };
  try {
    const data = await (await fetch("./data.json")).json();
    report.json = data.answer === 42;
  } catch (e) {
    report.json = String(e);
  }
  try {
    const bytes = await (await fetch("./add.wasm")).arrayBuffer();
    const wasm = await WebAssembly.instantiate(bytes);
    report.wasm = wasm.instance.exports.add(20, 22) === 42;
  } catch (e) {
    report.wasm = String(e);
  }
  try {
    await fetch("https://example.com/");
    report.network = "reachable";
  } catch (e) {
    report.network = "blocked";
  }
  report.state = u3k.state;
  report.dark = u3k.theme.dark;
  report.bg = getComputedStyle(document.documentElement).getPropertyValue("--u3k-bg").trim();
  status.textContent = JSON.stringify(report);
  u3k.post(report);
}

document.getElementById("text").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    u3k.post({ kind: "ping", text: e.target.value });
    u3k.setState({ last: e.target.value });
  }
});

selfTest();
