// All server and restaurant text is inserted with textContent, never as HTML.
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => Object.assign(document.createElement(tag), { className: cls || "", textContent: text ?? "" });
const ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"];
const STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
let me = null, mode = "login", busy = false;
const watching = new Map();

async function api(path, options = {}) {
  if (options.body) options = { ...options, headers: { "Content-Type": "application/json" }, body: JSON.stringify(options.body) };
  const res = await fetch("/api" + path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail || res.statusText);
  return data;
}

for (const a of ALLERGENS) {
  const label = el("label");
  const box = Object.assign(el("input"), { type: "checkbox", value: a, name: "allergen" });
  label.append(box, " " + a.replace("_", " "));
  $("allergens").append(label);
}

function setMode(next) {
  mode = next;
  const form = $("auth");
  const titles = { login: "Log in", signup: "Create account", profile: "Your profile" };
  $("auth-title").textContent = $("submit").textContent = titles[mode];
  $("profile-fields").hidden = mode === "login";
  for (const label of form.querySelectorAll(".account")) label.hidden = mode === "profile";
  for (const input of form.querySelectorAll(".account input")) input.disabled = mode === "profile";
  $("toggle").textContent = mode === "login" ? "New here? Create an account" : mode === "signup" ? "Have an account? Log in" : "Back to chat";
  $("auth-error").textContent = "";
}

$("toggle").onclick = () => (mode === "profile" ? show(true) : setMode(mode === "login" ? "signup" : "login"));

function show(signedIn) {
  $("auth").hidden = signedIn;
  $("app").hidden = $("who").hidden = !signedIn;
}

$("auth").onsubmit = async (event) => {
  event.preventDefault();
  const form = event.target;
  const data = new FormData(form);
  const profile = {
    city: data.get("city"), address: data.get("address"), diet: data.get("diet"),
    allergens: data.getAll("allergen"), budget: Number(data.get("budget")),
  };
  try {
    if (mode === "profile") await api("/me", { method: "PUT", body: profile });
    else if (mode === "signup") await api("/auth/signup", { method: "POST", body: { ...profile, email: data.get("email"), password: data.get("password"), name: data.get("name") || "Friend" } });
    else await api("/auth/login", { method: "POST", body: { email: data.get("email"), password: data.get("password") } });
    form.reset();
    await boot();
  } catch (error) {
    $("auth-error").textContent = error.message;
  }
};

$("edit").onclick = () => {
  const form = $("auth");
  setMode("profile");
  for (const key of ["city", "address", "diet", "budget"]) form.elements[key].value = me[key];
  for (const box of form.querySelectorAll("[name=allergen]")) box.checked = me.allergens.includes(box.value);
  show(false);
};
$("logout").onclick = async () => { await api("/auth/logout", { method: "POST" }); location.reload(); };
$("reset").onclick = async () => { await api("/chat/reset", { method: "POST" }); $("log").replaceChildren(); renderCart(await api("/cart")); };

function append(node) {
  $("log").append(node);
  $("log").scrollTop = $("log").scrollHeight;
  return node;
}
const bubble = (role, text) => append(el("div", "msg " + role, text));

function renderCart(cart) {
  const box = $("cart");
  box.replaceChildren();
  if (!cart.items.length) return box.append(el("p", "muted", "Your cart is empty."));
  const card = el("div", "card");
  card.append(el("strong", "", cart.restaurant_name));
  for (const item of cart.items) {
    const row = el("div", "row");
    row.append(el("span", "", `${item.quantity} × ${item.name}`), el("span", "", `₹${item.line_total}`));
    card.append(row);
  }
  const total = el("div", "row");
  total.append(el("strong", "", "Total"), el("strong", "", `₹${cart.total}`));
  card.append(total, el("div", "muted", `About ${cart.eta_minutes} min`));
  for (const warning of cart.warnings) card.append(el("div", "warn", warning));
  box.append(card);
}

function renderOrder(order) {
  let card = document.getElementById(order.order_id);
  if (!card) {
    card = Object.assign(el("div", "card"), { id: order.order_id });
    $("orders").prepend(card);
  }
  const status = order.status.replaceAll("_", " ").toLowerCase();
  card.replaceChildren(el("strong", "", `${order.restaurant_name} · ₹${order.total}`), el("div", "muted", `${order.order_id} · ${status}`));
  if (order.status !== "CANCELLED") card.append(Object.assign(el("progress"), { max: STAGES.length, value: STAGES.indexOf(order.status) + 1 }));
}

function watch(order) {
  renderOrder(order);
  if (watching.has(order.order_id) || ["DELIVERED", "CANCELLED"].includes(order.status)) return;
  let last = order.status;
  const source = new EventSource(`/api/orders/${order.order_id}/events`);
  watching.set(order.order_id, source);
  source.addEventListener("status", (event) => {
    const next = JSON.parse(event.data);
    renderOrder(next);
    if (next.status !== last) bubble("genie", `Update: ${next.order_id} is ${next.status.replaceAll("_", " ").toLowerCase()}.`);
    last = next.status;
    if (["DELIVERED", "CANCELLED"].includes(next.status)) source.close();
  });
}

async function send(text) {
  if (busy || !text.trim()) return;
  busy = true;
  bubble("user", text);
  $("message").value = "";
  const trace = el("div", "trace");
  let reply = null;
  const handle = (type, data) => {
    if (type === "tool_call") {
      if (!trace.isConnected) append(trace);
      const line = el("details");
      line.append(el("summary", "", `→ ${data.name}`), el("div", "", JSON.stringify(data.args)));
      trace.append(line);
    } else if (type === "tool_result") {
      trace.append(el("div", data.ok ? "ok" : "bad", `${data.ok ? "✓" : "✗"} ${data.summary}`));
    } else if (type === "text") {
      reply ||= bubble("genie", "");
      reply.textContent += data.delta;
      $("log").scrollTop = $("log").scrollHeight;
    } else if (type === "cart") renderCart(data);
    else if (type === "order") watch(data);
    else if (type === "notice" || type === "error") bubble("genie", data.message);
  };
  try {
    const res = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: text }) });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop();
      for (const block of blocks) {
        const [head, body] = block.split("\n");
        handle(head.slice(7), JSON.parse(body.slice(6)));
      }
    }
    renderCart(await api("/cart"));
    for (const order of await api("/orders")) watch(order);
    if ($("speak").checked && reply) speechSynthesis.speak(new SpeechSynthesisUtterance(reply.textContent));
  } catch (error) {
    bubble("genie", error.message);
  } finally {
    busy = false;
  }
}

$("composer").onsubmit = (event) => { event.preventDefault(); send($("message").value); };

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (Recognition) {
  $("mic").hidden = false;
  $("mic").onclick = () => {
    const recognition = new Recognition();
    recognition.lang = "en-IN";
    recognition.onresult = (event) => send(event.results[0][0].transcript);
    recognition.onerror = () => bubble("genie", "I couldn't hear that. Check the microphone permission and try again.");
    recognition.start();
  };
}

function suggestions() {
  const hour = new Date().getHours();
  const meal = hour < 11 ? "a light breakfast" : hour < 16 ? "a light lunch" : hour < 19 ? "a snack" : hour < 23 ? "dinner under ₹350" : "a dessert under ₹200";
  $("chips").replaceChildren(...[`Get me ${meal}`, "Something spicy that arrives in 30 minutes", "My usual"].map((text) => {
    const chip = el("button", "", text);
    chip.type = "button";
    chip.onclick = () => send(text);
    return chip;
  }));
}

async function boot() {
  try {
    me = await api("/me");
  } catch {
    setMode("login");
    return show(false);
  }
  $("profile-line").textContent = [me.name, me.city, me.diet, me.allergens.length ? "no " + me.allergens.join(", ") : "", me.llm ? "" : "basic mode"].filter(Boolean).join(" · ");
  show(true);
  suggestions();
  $("log").replaceChildren();
  for (const m of me.history) bubble(m.role === "user" ? "user" : "genie", m.content);
  renderCart(await api("/cart"));
  $("orders").replaceChildren();
  for (const order of (await api("/orders")).reverse()) watch(order);
}
boot();
