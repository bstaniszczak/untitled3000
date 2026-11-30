// The demo preview: shows the tab's text, counts messages, reports that it loaded.
// Handlers are registered once the document is parsed: u3k.onMessage delivers the messages
// that waited for the page right away, inside the call, and this script is in <head>.
function start() {
  const text = document.getElementById("text");
  const counter = document.getElementById("count");
  let count = 0;
  u3k.onMessage((msg) => {
    count += 1;
    if (msg && msg.kind === "text") {
      text.textContent = msg.text;
      u3k.setState({ chars: msg.text.length });
    }
    counter.textContent = String(count);
  });
  u3k.post({ kind: "loaded", state: u3k.state, dark: u3k.theme.dark });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", start);
} else {
  start();
}
