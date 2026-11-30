// The demo preview: shows the tab's text, counts messages, reports that it loaded.
let count = 0;
u3k.onMessage((msg) => {
  count += 1;
  if (msg && msg.kind === "text") {
    document.getElementById("text").textContent = msg.text;
    u3k.setState({ chars: msg.text.length });
  }
  document.getElementById("count").textContent = String(count);
});
window.addEventListener("DOMContentLoaded", () => {
  u3k.post({ kind: "loaded", state: u3k.state, dark: u3k.theme.dark });
});
