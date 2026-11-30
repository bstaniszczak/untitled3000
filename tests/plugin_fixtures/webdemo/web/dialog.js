// The demo dialog: shows u3k.data.question, closes with {answer} (Enter / OK) or null.
import { add } from "./lib/util.js";

const answer = document.getElementById("answer");
document.getElementById("question").textContent = (u3k.data && u3k.data.question) || "?";
document.getElementById("ok").addEventListener("click", () => u3k.close({ answer: answer.value }));
document.getElementById("cancel").addEventListener("click", () => u3k.close(null));
answer.addEventListener("keydown", (e) => {
  if (e.key === "Enter") u3k.close({ answer: answer.value });
});
u3k.onMessage((msg) => {
  if (msg && msg.kind === "fill") answer.value = msg.text;
  if (msg && msg.kind === "submit") u3k.close({ answer: answer.value, sum: add(1, 1) });
});
u3k.post({ kind: "dialog_ready", data: u3k.data });
