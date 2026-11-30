export const add = (a, b) => a + b;

export function item(text) {
  const li = document.createElement("li");
  li.textContent = text;
  return li;
}
