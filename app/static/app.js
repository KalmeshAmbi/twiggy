"use strict";

const $ = (id) => document.getElementById(id);
const currency = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
const statusName = (value) => value.toLowerCase().replaceAll("_", " ");
const rupees = (value) => currency.format(value);
const views = ["chat", "browse", "orders", "profile"];
let view = "browse";
let pendingView = null;
let pendingDish = null;
let cuisine = "";
let browseRequest = 0;
const cuisines = ["Biryani", "South Indian", "North Indian", "Chinese", "Street Food", "Desserts", "Healthy", "Seafood"];
let signedIn = false;
let signupMode = true;
let conversationId = crypto.randomUUID();
let browseRestaurant = null;
let page = 1;
let currentCart = null;
let checkout = null;
let checkoutSource = "cart";
let deliveryProfile = null;
const paymentNames = { COD: "Cash on delivery", CARD: "Demo card", UPI: "Demo UPI" };
let tracking = null;
let orderEvents = null;
let sending = false;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function action(text, handler, className) {
  const button = element("button", text, className);
  button.type = "button";
  button.addEventListener("click", () => guarded(handler));
  return button;
}

function showMessage(node, text) {
  node.textContent = text || "";
  node.hidden = !text;
}

async function guarded(callback) {
  showMessage($("notice"), "");
  try {
    await callback();
  } catch (error) {
    showMessage($("notice"), error.message);
  }
}

function csrfToken() {
  const cookie = document.cookie.split("; ").find((part) => part.startsWith("twiggy_csrf="));
  return cookie ? decodeURIComponent(cookie.slice("twiggy_csrf=".length)) : "";
}

async function api(url, method = "GET", body) {
  const headers = {};
  if (method !== "GET") headers["X-CSRF-Token"] = csrfToken();
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const reply = await fetch("/api" + url, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await reply.json();
  if (!reply.ok) {
    if (reply.status === 401) signedIn = false;
    const error = new Error(data.message || data.detail?.[0]?.msg || "The request failed.");
    error.code = data.code;
    throw error;
  }
  return data;
}

function requireAccount(next = null) {
  pendingView = next;
  if (!$("account").open) $("account").showModal();
}
$("account").addEventListener("close", () => {
  if (!signedIn) {
    pendingView = null;
    pendingDish = null;
  }
});
$("account-mode").addEventListener("click", () => {
  signupMode = !signupMode;
  $("account-title").textContent = signupMode ? "Create an account" : "Welcome back";
  $("account-submit").textContent = signupMode ? "Create account" : "Sign in";
  $("account-mode").textContent = signupMode ? "I already have an account" : "Create an account";
  $("account-city").hidden = !signupMode;
  $("account-form").elements.password.autocomplete = signupMode ? "new-password" : "current-password";
  showMessage($("account-error"), "");
});
$("account-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  showMessage($("account-error"), "");
  const submit = $("account-submit");
  submit.disabled = true;
  try {
    const values = new FormData(event.currentTarget);
    const body = { email: values.get("email"), password: values.get("password") };
    if (signupMode) body.profile = { city: values.get("city") };
    await api(signupMode ? "/auth/signup" : "/auth/login", "POST", body);
    event.target.reset();
    signedIn = true;
    $("account").close();
    await setup();
    if (pendingView) await openView(pendingView);
    pendingView = null;
    if (pendingDish) {
      const dish = pendingDish;
      pendingDish = null;
      await addDish(dish);
    }
  } catch (error) {
    showMessage($("account-error"), error.message);
  } finally {
    submit.disabled = false;
  }
});

function drawers(name) {
  const open = name === "cart";
  $("cart").classList.toggle("open", open);
  $("cart-toggle").setAttribute("aria-expanded", String(open));
  $("scrim").hidden = !open;
  if (open) $("close-cart").focus();
}
$("cart-toggle").addEventListener("click", () => {
  if (!signedIn) return requireAccount("cart");
  drawers($("cart").classList.contains("open") ? null : "cart");
});
$("close-cart").addEventListener("click", () => { drawers(null); $("cart-toggle").focus(); });
$("scrim").addEventListener("click", () => drawers(null));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("scrim").hidden) {
    drawers(null);
    $("cart-toggle").focus();
  }
});
async function openView(next) {
  if (next !== "browse" && !signedIn) return requireAccount(next === "profile" ? null : next);
  if (next === "cart") return drawers("cart");
  view = next;
  document.body.classList.toggle("chat-open", next === "chat");
  if (next === "chat") $("message").focus();
  if (next === "browse") window.scrollTo(0, 0);
  drawers(null);
  for (const key of views) $(key).hidden = key !== next;
  document.querySelectorAll("nav [data-view]").forEach((button) => {
    if (button.dataset.view === next) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  if (next === "browse") await browse();
  if (next === "orders") await listOrders();
  if (next === "profile") await loadProfile();
}
document.querySelectorAll("[data-view]").forEach((button) => {
  button.addEventListener("click", () => guarded(() => {
    if (button.dataset.view === "browse") {
      browseRestaurant = null;
      cuisine = "";
      $("query").value = "";
    }
    return openView(button.dataset.view);
  }));
});

function cartLine(item) {
  const card = element("div", undefined, "line-item");
  card.append(element("h3", item.name), element("p", item.restaurantName, "muted"));
  const row = element("div", undefined, "row");
  const controls = element("div", undefined, "quantity");
  const decrease = action("−", () => changeCart("/cart/items/" + item.dishId + "/decrement", "POST", { quantity: 1 }));
  decrease.setAttribute("aria-label", "Decrease " + item.name + " quantity");
  const increase = action("+", () => changeCart("/cart/items/" + item.dishId, "PUT", { quantity: item.quantity + 1 }));
  increase.disabled = item.quantity >= 50;
  increase.setAttribute("aria-label", "Increase " + item.name + " quantity");
  controls.append(decrease, element("span", item.quantity), increase);
  row.append(controls, element("strong", rupees(item.lineTotal)));
  card.append(row, action("Remove", () => changeCart("/cart/items/" + item.dishId, "DELETE")));
  return card;
}

function showCart(cart) {
  currentCart = cart;
  $("total").textContent = rupees(cart.total);
  $("bag-count").textContent = cart.items.reduce((total, item) => total + item.quantity, 0);
  $("preview-cart").disabled = !cart.checkoutEligible;
  $("cart-limit").hidden = cart.spendingLimit == null;
  $("cart-limit").replaceChildren();
  if (cart.spendingLimit != null) {
    $("cart-limit").append(
      element("span", "Spending limit " + rupees(cart.spendingLimit)),
      action("Remove limit", () => changeCart("/cart/budget", "DELETE"))
    );
  }
  const items = $("cart-items");
  items.replaceChildren(...cart.items.map(cartLine));
  if (!cart.items.length) items.append(element("p", "Your cart is empty.", "muted"));
  for (const warning of cart.warnings) items.append(element("p", warning, "muted"));
  if (cart.etaMinutes !== null) items.append(element("p", "Estimated delivery " + cart.etaMinutes + " min", "muted"));
}

async function changeCart(url, method, body) {
  showCart(await api(url, method, body));
}

async function addDish(item) {
  if (!signedIn) {
    pendingDish = item;
    return requireAccount();
  }
  try {
    await changeCart("/cart/items", "POST", { dishId: item.dishId, quantity: 1 });
  } catch (error) {
    if (error.code !== "RESTAURANT_SWITCH") throw error;
    if (window.confirm("Switch restaurants and replace the items in your bag?")) {
      await changeCart("/cart", "PUT", { items: [{ dishId: item.dishId, quantity: 1 }] });
    } else return;
  }
  if (view !== "chat") drawers("cart");
  else showMessage($("notice"), item.name + " added to your cart.");
}

function dishCard(item) {
  const card = element("article", undefined, "card");
  const diet = item.jainFriendly ? "Jain" : ({ veg: "Vegetarian", egg: "Egg", nonveg: "Non-vegetarian" })[item.vegType];
  card.append(element("span", diet, "diet" + (item.vegType === "veg" ? " green" : "")),
              element("h3", item.name));
  card.append(action(item.restaurantName, async () => {
    browseRestaurant = { id: item.restaurantId, name: item.restaurantName };
    $("query").value = "";
    await openView("browse");
    $("browse-heading").focus();
  }, "subtle"));
  card.append(element("p", item.etaMinutes + " min · ★ " + item.rating + " · Spice " + item.spiceLevel + "/5"));
  const tags = item.allergens?.map((tag) => tag.replaceAll("_", " ")).join(", ");
  if (tags) card.append(element("p", "Contains " + tags, "muted"));
  if (item.allergens === null) card.append(element("p", "Allergen data unavailable", "muted"));
  const foot = element("footer", undefined, "row");
  const button = action(item.available ? "Add" : "Closed", () => addDish(item));
  button.disabled = !item.available;
  button.setAttribute("aria-label", item.available ? "Add " + item.name : item.name + " unavailable");
  foot.append(element("strong", rupees(item.price)), button);
  card.append(foot);
  return card;
}

function photo(name) {
  const index = cuisines.indexOf(name);
  const image = element("span", undefined, "food-photo");
  image.style.backgroundPosition = (index % 3) * 50 + "% " + Math.floor(index / 3) * 50 + "%";
  return image;
}

for (const name of cuisines) {
  const button = action(name, async () => {
    cuisine = cuisine === name ? "" : name;
    $("query").value = "";
    await browse();
  });
  button.prepend(photo(name));
  button.dataset.cuisine = name;
  $("cuisines").append(button);
}

function restaurantCard(item) {
  const button = action("", async () => {
    browseRestaurant = {id: item.restaurantId, name: item.restaurantName};
    $("query").value = "";
    await browse();
    $("browse-heading").focus();
    window.scrollTo(0, 0);
  }, "restaurant");
  const picture = photo(item.cuisine);
  picture.append(element("span", item.available ? item.etaMinutes + " min" : "Closed", "eta"));
  const title = element("div", undefined, "row");
  title.append(element("strong", item.restaurantName), element("span", "★ " + item.restaurantRating.toFixed(1), "rating"));
  button.append(picture, title, element("span", item.cuisine + " · " + rupees(item.price) + " per dish", "muted"));
  return button;
}

async function browse(append = false) {
  const request = ++browseRequest;
  if (!append) {
    page = 1;
    $("dishes").replaceChildren(element("p", "Loading menus…"));
  }
  const query = $("query").value.trim();
  const grouped = !browseRestaurant && !query;
  const filters = new URLSearchParams({
    query, openNow: String($("search").elements.openNow.checked),
    page: String(page), pageSize: "24", sort: $("sort").value, grouped: String(grouped),
  });
  if ($("search").elements.veg.checked) filters.set("veg", "true");
  if (cuisine && !browseRestaurant) filters.set("cuisine", cuisine);
  const target = !signedIn ? "/catalogue" : browseRestaurant ? "/restaurants/" + browseRestaurant.id + "/menu" : "/restaurants";
  if (!signedIn && browseRestaurant) filters.set("query", browseRestaurant.name + " " + query);
  $("hero").hidden = !!browseRestaurant;
  $("categories").hidden = !!browseRestaurant;
  $("browse-heading").textContent = browseRestaurant?.name || (query ? "Search results" : cuisine || "Restaurants near you");
  $("back-browse").hidden = !browseRestaurant && !cuisine && !query;
  $("next-page").hidden = true;
  for (const button of $("cuisines").children) {
    button.setAttribute("aria-pressed", String(button.dataset.cuisine === cuisine));
  }
  let result;
  try {
    result = await api(target + "?" + filters);
  } catch (error) {
    if (request !== browseRequest) return;
    $("dishes").replaceChildren(action("Retry loading dishes", () => browse()));
    throw error;
  }
  if (request !== browseRequest) return;
  if (!append) $("dishes").replaceChildren();
  if (!result.total) {
    const empty = element("div", undefined, "empty");
    empty.append(element("p", "No matching dishes right now."), action("Show closed restaurants", async () => {
      $("search").elements.openNow.checked = false;
      await browse();
    }));
    if (!$("search").elements.openNow.checked) empty.lastChild.remove();
    $("dishes").append(empty);
  }
  $("dishes").append(...result.dishes.map(grouped ? restaurantCard : dishCard));
  $("next-page").hidden = page * result.pageSize >= result.total;
}
$("search").addEventListener("submit", (event) => { event.preventDefault(); guarded(() => browse()); });
$("search").addEventListener("change", (event) => {
  if (event.target.id !== "query") guarded(() => browse());
});
$("next-page").addEventListener("click", () => guarded(async () => { page += 1; await browse(true); }));
$("back-browse").addEventListener("click", () => guarded(async () => {
  browseRestaurant = null;
  cuisine = "";
  $("query").value = "";
  await browse();
}));
$("quick-ask").addEventListener("submit", (event) => {
  event.preventDefault();
  $("message").value = $("quick-message").value;
  guarded(async () => {
    await openView("chat");
    if (signedIn) $("composer").requestSubmit();
  });
});

function previewCard(data) {
  const node = element("div", undefined, "checkout-box");
  const list = element("ul");
  for (const item of data.items) {
    list.append(element("li", item.quantity + " × " + item.name + " at " + rupees(item.price) + " · " + rupees(item.lineTotal)));
  }
  const expiry = new Date(data.expiresAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  node.append(list,
    element("p", "Subtotal " + rupees(data.subtotal) + " · Fees " + rupees(data.fees)),
    element("p", "Payable total " + rupees(data.total) + " · " + data.etaMinutes + " min"),
    element("p", "Delivery to " + data.deliveryAddress),
    element("p", "Payment · " + paymentNames[data.paymentMethod]),
    element("p", "Approval expires at " + expiry + ". This order is simulated.", "muted"));
  if (data.requiresAdditionalConfirmation) node.append(element("p", "This order requires a second approval."));
  return node;
}

function checkoutStep(title, step) {
  $("checkout-title").textContent = title;
  for (const id of ["delivery-form", "payment-form", "demo-form", "place"]) {
    $(id).hidden = id !== step;
  }
  $("change-payment").hidden = step !== "demo-form" && step !== "place";
  showMessage($("checkout-error"), "");
  if (!$("checkout").open) $("checkout").showModal();
}

function choosePayment() {
  const address = deliveryProfile.address + ", " + deliveryProfile.city + " " + deliveryProfile.pin;
  $("checkout-content").replaceChildren(
    element("p", "Deliver to " + address),
    element("strong", "Total " + rupees(currentCart.total)),
    action("Edit address", showAddress, "address-edit")
  );
  checkoutStep("Choose payment", "payment-form");
}

function showAddress() {
  const form = $("delivery-form");
  form.elements.address.value = deliveryProfile.address;
  form.elements.pin.value = deliveryProfile.pin;
  $("delivery-hint").textContent = currentCart.deliveryIssue || "Enter an address within the selected city.";
  $("checkout-content").replaceChildren();
  checkoutStep("Delivery address · " + deliveryProfile.city, "delivery-form");
  form.elements.address.focus();
}

async function startCheckout(source) {
  checkoutSource = source;
  checkout = null;
  $("payment-form").reset();
  await loadProfile();
  showCart(await api("/cart"));
  if (currentCart.deliveryIssue) showAddress();
  else if (currentCart.checkoutEligible) choosePayment();
  else throw new Error(currentCart.warnings.join(" ") || "Add a dish to your cart first.");
}

$("preview-cart").addEventListener("click", () => guarded(() => startCheckout("cart")));
$("delivery-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button");
  button.disabled = true;
  try {
    showCart(await api("/profile/address", "PUT", {
      city: deliveryProfile.city, address: form.elements.address.value.trim(),
      pin: form.elements.pin.value.trim(),
    }));
    await loadProfile();
    if (!currentCart.checkoutEligible) throw new Error(currentCart.warnings.join(" "));
    if (checkoutSource === "chat") {
      $("checkout").close();
      await send("preview");
    } else choosePayment();
  } catch (error) {
    showMessage($("checkout-error"), error.message);
  } finally {
    button.disabled = false;
  }
});

$("change-payment").addEventListener("click", () => {
  checkout = null;
  $("demo-form").reset();
  choosePayment();
});

async function reviewPayment(method) {
  if (checkoutSource === "chat") {
    $("checkout").close();
    await send("pay by " + method);
    return;
  }
  checkout = await api("/orders/preview", "POST", {paymentMethod: method});
  $("checkout-content").replaceChildren(previewCard(checkout));
  $("place").textContent = "Confirm order";
  checkoutStep("Review your order", "place");
}

$("payment-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const method = event.currentTarget.elements.method.value;
  if (method === "COD") {
    try { await reviewPayment(method); }
    catch (error) { showMessage($("checkout-error"), error.message); }
    return;
  }
  $("demo-form").reset();
  for (const type of ["upi", "card"]) {
    const section = $("demo-" + type);
    section.hidden = type !== method.toLowerCase();
    for (const field of section.querySelectorAll("input")) field.disabled = section.hidden;
  }
  checkoutStep(paymentNames[method] + " · " + rupees(currentCart.total), "demo-form");
});

$("fill-demo").addEventListener("click", () => {
  for (const field of $("demo-form").querySelectorAll("input:enabled")) {
    field.value = field.placeholder;
  }
});
$("demo-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const method = $("payment-form").elements.method.value;
  if (!form.reportValidity()) return;
  form.reset();
  try { await reviewPayment(method); }
  catch (error) { showMessage($("checkout-error"), error.message); }
});

$("place").addEventListener("click", async () => {
  if (!checkout || $("place").disabled) return;
  $("place").disabled = true;
  showMessage($("checkout-error"), "");
  try {
    const body = { confirmationId: checkout.confirmationId };
    if (checkout.challengeId) body.challengeId = checkout.challengeId;
    const result = await api("/orders", "POST", body);
    if (result.code === "ADDITIONAL_CONFIRMATION") {
      checkout.challengeId = result.challengeId;
      $("checkout-title").textContent = "Confirm high-value order";
      $("change-payment").hidden = true;
      $("checkout-content").replaceChildren(element("p", result.warning));
      $("place").textContent = "Confirm " + rupees(result.total) + " order";
      return;
    }
    checkout = null;
    $("checkout").close();
    drawers(null);
    showCart(await api("/cart"));
    await openView("orders");
    await trackOrder(result.orderId, true);
  } catch (error) {
    showMessage($("checkout-error"), error.message);
  } finally {
    $("place").disabled = false;
  }
});
$("checkout").addEventListener("close", () => {
  if ($("checkout").open) return;
  checkout = null;
  $("demo-form").reset();
});

async function listOrders() {
  const list = $("order-list");
  list.replaceChildren(element("p", "Loading orders…", "muted"));
  const orders = await api("/orders");
  list.replaceChildren();
  if (!orders.length) list.append(element("p", "You haven’t placed an order yet.", "muted"));
  for (const order of orders) {
    const row = element("div", undefined, "order-row row");
    row.append(element("strong", rupees(order.total)), element("span", statusName(order.status), "status"),
               action("Track order", () => trackOrder(order.orderId)));
    list.append(row);
  }
}

async function trackOrder(id, confirmed = false) {
  if (confirmed || tracking !== id) {
    $("tracking-title").textContent = confirmed ? "Order confirmed" : "Delivery status";
  }
  tracking = id;
  const data = await api("/orders/" + id);
  if (tracking !== id) return;
  const timeline = element("ol", undefined, "timeline");
  for (const event of data.timeline) {
    timeline.append(element("li", statusName(event.status) + " · " + new Date(event.at).toLocaleTimeString()));
  }
  $("track-content").replaceChildren(element("p", statusName(data.status), "status"),
    element("p", "Order " + id.slice(0, 8) + " · " + rupees(data.total)),
    element("p", "Delivery to " + data.deliveryAddress),
    element("p", "Payment · " + paymentNames[data.paymentMethod]), timeline);
  if (data.cancellationEligible) $("track-content").append(action("Cancel order", async () => {
    if (!window.confirm("Cancel this simulated order?")) return;
    await api("/orders/" + id + "/cancel", "POST");
    await trackOrder(id);
  }));
  if (!$("track-dialog").open) $("track-dialog").showModal();
}
$("track-dialog").addEventListener("close", () => { tracking = null; });

async function loadProfile() {
  const profile = await api("/profile");
  deliveryProfile = profile;
  $("city-label").textContent = profile.city;
  for (const [key, value] of Object.entries(profile)) {
    $("profile-form").elements[key].value = Array.isArray(value) ? value.join(", ") : value ?? "";
  }
}

$("profile-form").elements.city.addEventListener("change", () => {
  const fields = $("profile-form").elements;
  for (const name of ["address", "pin", "lat", "lng"]) fields[name].value = "";
});
$("profile-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const body = Object.fromEntries(new FormData(event.currentTarget));
  body.allergens = body.allergens.split(",").map((tag) => tag.trim()).filter(Boolean);
  for (const key of ["lat", "lng", "budget"]) body[key] = body[key] === "" ? null : Number(body[key]);
  guarded(async () => {
    showCart(await api("/profile", "PUT", body));
    browseRestaurant = null;
    await loadProfile();
    showMessage($("notice"), "Profile saved.");
  });
});
$("issue-token").addEventListener("click", () => guarded(async () => {
  $("token-output").textContent = (await api("/profile/tokens", "POST")).token;
}));
$("revoke-tokens").addEventListener("click", () => guarded(async () => {
  await api("/profile/tokens", "DELETE");
  $("token-output").textContent = "";
  showMessage($("notice"), "MCP tokens revoked.");
}));
$("clear-memory").addEventListener("click", () => guarded(async () => {
  await api("/profile/memory", "DELETE");
  showMessage($("notice"), "Preference memory cleared.");
}));
$("logout").addEventListener("click", () => guarded(async () => {
  await api("/auth/logout", "POST");
  location.reload();
}));

function bubble(text, role) {
  const node = element("p", text, role === "user" ? "user-message" : "reply");
  $("messages").append(node);
  $("messages").scrollTop = $("messages").scrollHeight;
  return node;
}

async function refreshHistory() {
  const list = await api("/chat/conversations");
  $("recent").replaceChildren();
  if (!list.length) $("recent").textContent = "Your conversations will appear here.";
  for (const item of list) {
    $("recent").append(action(item.title, async () => {
      if (sending) return;
      conversationId = item.id;
      const messages = await api("/chat/conversations/" + item.id);
      await openView("chat");
      $("messages").replaceChildren();
      for (const message of messages) bubble(message.content, message.role);
    }));
  }
}
$("new-chat").addEventListener("click", () => guarded(async () => {
  if (sending) return;
  conversationId = crypto.randomUUID();
  await openView("chat");
  $("messages").replaceChildren(element("p", "Hi, I’m Genie. What would you like to eat or talk about?", "greeting"));
  $("message").focus();
}));

function showCheckoutEvent(type, data) {
  const warning = type === "warning";
  const node = warning ? element("div", data.warning, "checkout-box") : previewCard(data);
  const button = action(warning ? "Confirm high-value order" : "Confirm this order", async () => {
    if (sending) return;
    button.disabled = true;
    await send(warning ? "confirm high-value order" : "confirm order");
  }, "primary");
  node.append(button);
  $("messages").append(node);
  $("messages").scrollTop = $("messages").scrollHeight;
}

async function streamTurn(message, turnId) {
  const response = await fetch("/api/chat", {
    method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken() },
    body: JSON.stringify({ message, conversationId, turnId }),
  });
  if (!response.ok || !response.body) throw new Error("Genie could not connect. Try again.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "", reply = null, spoken = "", done = false;
  while (true) {
    const chunk = await reader.read();
    buffer += decoder.decode(chunk.value, { stream: !chunk.done });
    let divider;
    while ((divider = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, divider);
      buffer = buffer.slice(divider + 2);
      const lines = frame.split("\n");
      const type = lines.find((line) => line.startsWith("event: "))?.slice(7);
      const payload = lines.find((line) => line.startsWith("data: "))?.slice(6);
      if (!payload) continue;
      const data = JSON.parse(payload);
      if (type === "text") {
        if (!reply) reply = bubble("", "assistant");
        reply.append(document.createTextNode(data.delta));
        $("messages").scrollTop = $("messages").scrollHeight;
        spoken += data.delta;
        continue;
      }
      reply = null;
      if (type === "error") bubble(data.message, "assistant");
      if (type === "cart") showCart(data);
      if (type === "dishes") {
        const grid = element("div", undefined, "grid");
        grid.append(...data.dishes.map(dishCard));
        if (data.dishes.length) $("messages").append(grid);
      }
      if (type === "payment_required" || type === "address_required") {
        const label = type === "address_required" ? "Add delivery address" : "Choose payment method";
        $("messages").append(action(label, () => startCheckout("chat"), "primary"));
        $("messages").scrollTop = $("messages").scrollHeight;
      }
      if (type === "preview" || type === "warning") showCheckoutEvent(type, data);
      if (type === "order") $("messages").append(action("View order confirmation", () => trackOrder(data.orderId, true)));
      if (type === "done") done = true;
    }
    if (chunk.done) break;
  }
  if (!done) throw new Error("The reply was interrupted. Retry this turn to recover its result.");
  if (spoken && $("speech-output").checked && "speechSynthesis" in window) {
    window.speechSynthesis.speak(new SpeechSynthesisUtterance(spoken));
  }
}

async function send(message, retryId) {
  if (sending || !message.trim()) return;
  if (!signedIn) return requireAccount();
  sending = true;
  const button = $("composer").querySelector(".send");
  const turnId = retryId || crypto.randomUUID();
  button.disabled = true;
  $("messages").setAttribute("aria-busy", "true");
  if (!retryId) {
    $("messages").querySelectorAll(".checkout-box button").forEach((button) => { button.disabled = true; });
    bubble(message, "user");
  }
  const busy = element("p", "Genie is working…", "muted");
  $("messages").append(busy);
  try {
    await streamTurn(message, turnId);
    await Promise.all([refreshHistory(), api("/cart").then(showCart)]);
  } catch (error) {
    bubble(error.message, "assistant");
    const retry = action("Retry this turn", async () => { retry.remove(); await send(message, turnId); });
    $("messages").append(retry);
  } finally {
    busy.remove();
    $("messages").removeAttribute("aria-busy");
    sending = false;
    button.disabled = false;
  }
}
$("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  if (sending) return;
  const message = $("message").value;
  $("message").value = "";
  guarded(() => send(message));
});
const hour = Number(new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata", hour: "numeric", hourCycle: "h23",
}).format(new Date()));
const meal = hour < 11 ? "breakfast" : hour < 15 ? "lunch" : hour < 18 ? "snack" : "dinner";
const suggestion = element("button", "Ideas for " + meal);
suggestion.type = "button";
suggestion.dataset.prompt = "Suggest a " + meal + " that fits my preferences";
document.querySelector(".prompts").prepend(suggestion);
document.querySelectorAll("[data-prompt]").forEach((button) => {
  button.addEventListener("click", () => {
    $("message").value = button.dataset.prompt;
    $("message").focus();
  });
});

const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (SpeechRecognition) {
  $("mic").hidden = false;
  $("mic").addEventListener("click", () => {
    const recognition = new SpeechRecognition();
    recognition.lang = "en-IN";
    recognition.onresult = (event) => {
      $("message").value = event.results[0][0].transcript;
      $("message").focus();
    };
    recognition.onerror = () => showMessage($("notice"), "Speech input is unavailable. You can type your message.");
    recognition.start();
  });
}

async function setup() {
  try {
    await loadProfile();
  } catch (error) {
    if (error.code !== "UNAUTHORIZED") throw error;
    await browse();
    return;
  }
  signedIn = true;
  $("profile-link").textContent = "Profile";
  if (view === "browse") await browse();
  await Promise.all([api("/cart").then(showCart), refreshHistory()]);
  if (orderEvents) orderEvents.close();
  orderEvents = new EventSource("/api/events");
  orderEvents.addEventListener("order", (event) => {
    const data = JSON.parse(event.data);
    if (view === "orders") guarded(listOrders);
    if (tracking === data.orderId) guarded(() => trackOrder(data.orderId));
    if (view === "chat" && Date.now() - Date.parse(data.at) < 10000) {
      const alert = action("Order " + statusName(data.status), () => trackOrder(data.orderId));
      $("messages").append(alert);
    }
  });
}
setup().catch((error) => {
  if (!$("account").open) showMessage($("notice"), error.message);
});
