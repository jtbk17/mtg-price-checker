const searchForm = document.getElementById("search-form");
const searchInput = document.getElementById("search-input");
const searchSuggestions = document.getElementById("search-suggestions");
const searchResults = document.getElementById("search-results");
const searchError = document.getElementById("search-error");
const watchlistEl = document.getElementById("watchlist");
const goodDealsEl = document.getElementById("good-deals");
const watchlistError = document.getElementById("watchlist-error");
const refreshBtn = document.getElementById("refresh-btn");
const importInput = document.getElementById("import-input");
const importStatus = document.getElementById("import-status");
const importProgress = document.getElementById("import-progress");
const importProgressLabel = document.getElementById("import-progress-label");
const importProgressBar = document.getElementById("import-progress-bar");
const currentOwnerInput = document.getElementById("current-owner");
const knownOwnersList = document.getElementById("known-owners");
const ownerFilter = document.getElementById("owner-filter");
const sortSelect = document.getElementById("sort-select");
const portfolioValueEl = document.getElementById("portfolio-value");
const historyDialog = document.getElementById("history-dialog");
const historyTitle = document.getElementById("history-title");
const historyCanvas = document.getElementById("history-chart");
const closeHistoryBtn = document.getElementById("close-history");
const addCopiesDialog = document.getElementById("add-copies-dialog");
const addCopiesForm = document.getElementById("add-copies-form");
const addCopiesTitle = document.getElementById("add-copies-title");
const addCopiesQty = document.getElementById("add-copies-qty");
const addCopiesCost = document.getElementById("add-copies-cost");
const addCopiesError = document.getElementById("add-copies-error");
const closeAddCopiesBtn = document.getElementById("close-add-copies");
let addCopiesTargetId = null;

function showError(el, message) {
  el.textContent = message;
  el.hidden = !message;
}

function formatPrice(price) {
  if (price === null || price === undefined) return "—";
  return `$${Number(price).toFixed(2)}`;
}

// Grey Ogre Games' (GOG) trade-in offer is a fixed multiple of Card Kingdom's own
// buylist price — credit pays more than cash, as a normal LGS incentive
// to take store credit over money. Derived at display time from the CK
// buylist value we already fetch/store, rather than as its own stored
// column, since it's just that one number scaled by a constant and would
// otherwise need a migration/backfill every time the multiplier changes.
const GOG_CASH_MULTIPLIER = 1.15;
const GOG_CREDIT_MULTIPLIER = 1.38;

function gogPrice(buylistPrice, multiplier) {
  return buylistPrice == null ? null : buylistPrice * multiplier;
}

function pickDefaultVariant(variants) {
  return variants.find((v) => v.printing === "Normal") || variants[0];
}

function priceSectionHtml(variant, card) {
  return `
    <div class="price">${formatPrice(variant.cardKingdomPrice)}</div>
    <div class="meta ck-buylist">Card Kingdom buylist: ${formatPrice(variant.cardKingdomBuylist)}</div>
    <div class="meta gog-price">GOG Cash: ${formatPrice(gogPrice(variant.cardKingdomBuylist, GOG_CASH_MULTIPLIER))}</div>
    <div class="meta gog-price">GOG Credit: ${formatPrice(gogPrice(variant.cardKingdomBuylist, GOG_CREDIT_MULTIPLIER))}</div>
    ${
      variant.tcgMarketplacePrice != null
        ? `<div class="meta tcg-marketplace">TheTCGMarketplace: ${formatPrice(variant.tcgMarketplacePrice)}</div>`
        : ""
    }
    ${
      variant.tcgMarketplaceWtbPrice != null
        ? `<div class="meta tcg-wtb">TheTCGMarketplace WTB: ${formatPrice(variant.tcgMarketplaceWtbPrice)}</div>`
        : ""
    }
  `;
}

function cardMeta(card) {
  return card.setName || card.set || "";
}

function currentOwner() {
  return currentOwnerInput.value.trim();
}

async function loadOwners() {
  try {
    const owners = await fetchJSON("/api/owners");
    knownOwnersList.innerHTML = owners.map((o) => `<option value="${escapeHtml(o)}">`).join("");
    const ownerOptions =
      '<option value="">All owners</option>' +
      owners.map((o) => `<option value="${escapeHtml(o)}">${escapeHtml(o)}</option>`).join("");
    const selected = ownerFilter.value;
    ownerFilter.innerHTML = ownerOptions;
    ownerFilter.value = selected;
    // Sell plan defaults to the Shared cards (the ones being sold).
    const planSelected = sellPlanOwner.options.length > 1 ? sellPlanOwner.value : rememberedSellPlanOwner(owners);
    sellPlanOwner.innerHTML = ownerOptions;
    sellPlanOwner.value = planSelected;
  } catch (err) {
    // Non-critical — the owner dropdown just stays empty.
  }
}

let conditionOptions = ["Near Mint"];

async function loadConditions() {
  try {
    conditionOptions = await fetchJSON("/api/conditions");
  } catch (err) {
    // Non-critical — falls back to just "Near Mint".
  }
}

async function fetchJSON(url, options) {
  const resp = await fetch(url, options);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `Request failed (${resp.status})`);
  }
  return data;
}

let autocompleteTimer = null;
let autocompleteRequestId = 0;
let activeSuggestionIndex = -1;

function hideSuggestions() {
  searchSuggestions.hidden = true;
  searchSuggestions.innerHTML = "";
  activeSuggestionIndex = -1;
}

function scheduleAutocomplete() {
  clearTimeout(autocompleteTimer);
  const q = searchInput.value.trim();
  if (q.length < 2) {
    hideSuggestions();
    return;
  }
  // A native <datalist> doesn't reliably re-render its dropdown while the
  // user is still typing — it only seems to pick up fresh options after a
  // pause, which reads as "waits for a whole word." A hand-rolled dropdown
  // re-renders synchronously on every fetch, so suggestions actually track
  // each keystroke instead of just the finished word.
  autocompleteTimer = setTimeout(() => fetchAutocomplete(q), 150);
}

async function fetchAutocomplete(q) {
  const requestId = ++autocompleteRequestId;
  try {
    const names = await fetchJSON(`/api/autocomplete?q=${encodeURIComponent(q)}`);
    if (requestId !== autocompleteRequestId) return; // a newer keystroke already superseded this
    renderSuggestions(names);
  } catch (err) {
    // Non-critical — suggestions just stay as they were.
  }
}

function renderSuggestions(names) {
  activeSuggestionIndex = -1;
  if (!names.length) {
    hideSuggestions();
    return;
  }
  searchSuggestions.innerHTML = names.map((n) => `<div class="item">${escapeHtml(n)}</div>`).join("");
  searchSuggestions.hidden = false;
  searchSuggestions.querySelectorAll(".item").forEach((el, i) => {
    // mousedown (not click) + preventDefault stops the input from blurring
    // before the click registers, so selecting a suggestion doesn't race
    // against the blur handler that closes this dropdown.
    el.addEventListener("mousedown", (event) => {
      event.preventDefault();
      selectSuggestion(names[i]);
    });
  });
}

function selectSuggestion(name) {
  searchInput.value = name;
  hideSuggestions();
  searchInput.focus();
  // Suggestions come from Scryfall's own name list, so we already know the
  // exact name — search for exactly that card (Scryfall's !"..." syntax)
  // instead of the plain-text search, which does a broad fuzzy/oracle-text
  // match and would pull in dozens of loosely related cards.
  performSearch(`!"${name.replace(/"/g, '\\"')}"`);
}

function moveActiveSuggestion(delta) {
  const items = searchSuggestions.querySelectorAll(".item");
  if (!items.length) return;
  activeSuggestionIndex = (activeSuggestionIndex + delta + items.length) % items.length;
  items.forEach((el, i) => el.classList.toggle("active", i === activeSuggestionIndex));
  items[activeSuggestionIndex].scrollIntoView({ block: "nearest" });
}

function handleSearchInputKeydown(event) {
  const items = searchSuggestions.querySelectorAll(".item");
  if (searchSuggestions.hidden || !items.length) return;
  if (event.key === "ArrowDown") {
    event.preventDefault();
    moveActiveSuggestion(1);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    moveActiveSuggestion(-1);
  } else if (event.key === "Enter" && activeSuggestionIndex >= 0) {
    event.preventDefault();
    selectSuggestion(items[activeSuggestionIndex].textContent);
  } else if (event.key === "Escape") {
    hideSuggestions();
  }
}

async function performSearch(query) {
  showError(searchError, "");
  searchResults.innerHTML = "<p class=\"empty\">Searching…</p>";
  // Guards against rendering result cards before conditionOptions has
  // loaded (fired at startup, essentially always resolved by the time a
  // human finishes typing a query — but without this, a fast enough
  // search would freeze that batch of cards' condition dropdowns to just
  // "Near Mint" forever, since they're baked into the HTML at render time
  // and never re-rendered once loadConditions() actually resolves).
  await conditionsLoaded;
  try {
    const cards = await fetchJSON(`/api/search?${new URLSearchParams({ q: query }).toString()}`);
    renderSearchResults(cards);
  } catch (err) {
    searchResults.innerHTML = "";
    showError(searchError, err.message);
  }
}

async function runSearch(event) {
  event.preventDefault();
  hideSuggestions();
  await performSearch(searchInput.value.trim());
}

function renderSearchResults(cards) {
  searchResults.innerHTML = "";
  if (!cards.length) {
    searchResults.innerHTML = "<p class=\"empty\">No cards found.</p>";
    return;
  }

  cards.forEach((card) => {
    const variants = card.variants;
    let selected = pickDefaultVariant(variants);

    const el = document.createElement("div");
    el.className = "card";
    el.innerHTML = `
      ${card.imageUrl ? `<img class="card-image" src="${escapeHtml(card.imageUrl)}" alt="${escapeHtml(card.name || "")}" loading="lazy">` : ""}
      <div class="name">${escapeHtml(card.name || "Unknown card")}</div>
      <div class="meta">${escapeHtml(cardMeta(card))}</div>
      ${
        variants.length > 1
          ? `<select class="variant-select"></select>`
          : `<div class="meta">${escapeHtml(selected.printing)}</div>`
      }
      <div class="price-section"></div>
      <div class="actions">
        <select class="condition-select" title="Condition">
          ${conditionOptions.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("")}
        </select>
        <input type="number" class="qty-input" min="1" value="1" title="Quantity owned">
        <input type="number" class="cost-input" min="0" step="0.01" placeholder="Cost (optional)" title="What you paid per card">
        <button type="button" data-action="track">Track</button>
        ${card.mtgjsonId ? `<button type="button" class="secondary" data-action="history">History</button>` : ""}
      </div>
    `;

    const priceSection = el.querySelector(".price-section");
    const renderPrice = () => {
      priceSection.innerHTML = priceSectionHtml(selected, card);
    };
    renderPrice();

    if (variants.length > 1) {
      const select = el.querySelector(".variant-select");
      variants.forEach((v, i) => {
        const opt = document.createElement("option");
        opt.value = String(i);
        opt.textContent = v.printing;
        if (v === selected) opt.selected = true;
        select.appendChild(opt);
      });
      select.addEventListener("change", () => {
        selected = variants[Number(select.value)];
        renderPrice();
      });
    }

    const qtyInput = el.querySelector(".qty-input");
    const conditionSelect = el.querySelector(".condition-select");
    const costInput = el.querySelector(".cost-input");
    el.querySelector('[data-action="track"]').addEventListener("click", () =>
      trackCard(card, selected, Number(qtyInput.value) || 1, conditionSelect.value, costInput.value)
    );
    const historyBtn = el.querySelector('[data-action="history"]');
    if (historyBtn) {
      historyBtn.addEventListener("click", () => showCardHistory(card));
    }
    searchResults.appendChild(el);
  });
}

async function trackCard(card, variant, quantity, condition, cost) {
  if (!variant.variantId) {
    showError(searchError, "This card is missing a variant id and can't be tracked.");
    return;
  }
  try {
    await fetchJSON("/api/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        variantId: variant.variantId,
        cardId: card.scryfallId,
        name: card.name,
        setName: card.setName,
        printing: variant.printing,
        condition: condition || "Near Mint",
        tcgplayerId: card.tcgplayerId,
        imageUrl: card.imageUrl,
        mtgjsonId: card.mtgjsonId,
        cardKingdomPrice: variant.cardKingdomPrice,
        cardKingdomBuylist: variant.cardKingdomBuylist,
        tcgMarketplacePrice: variant.tcgMarketplacePrice,
        tcgMarketplaceWtbPrice: variant.tcgMarketplaceWtbPrice,
        purchasePrice: cost === "" || cost == null ? null : Number(cost),
        owner: currentOwner(),
        quantity: quantity || 1,
      }),
    });
    await Promise.all([loadWatchlist(), loadOwners()]);
  } catch (err) {
    showError(searchError, err.message);
  }
}

async function loadWatchlist() {
  showError(watchlistError, "");
  try {
    const params = new URLSearchParams();
    if (ownerFilter.value) params.set("owner", ownerFilter.value);
    if (sortSelect.value) params.set("sort", sortSelect.value);
    const query = params.toString();
    const items = await fetchJSON(`/api/watchlist${query ? `?${query}` : ""}`);
    renderWatchlist(items);
  } catch (err) {
    showError(watchlistError, err.message);
  }
  loadSellPlan();
}

// ---- Sell plan: a recommendation per card (same rules as the dashboard's) ----
const sellPlanEl = document.getElementById("sell-plan");
const sellPlanOwner = document.getElementById("sell-plan-owner");
const sellPlanRoute = document.getElementById("sell-plan-route");
const sellPlanTotals = document.getElementById("sell-plan-totals");
const sellPlanMore = document.getElementById("sell-plan-more");
const SELL_PLAN_PAGE = 40;
const SELL_RULES = {
  undercutSmall: 0.01, // under switchPrice
  undercutBig: 0.1, // at or above switchPrice
  switchPrice: 10,
  floorOverGog: 0.1, // never list below GOG Cash + 10%
  gogWithin: 0.15, // sell to GOG if GOG Cash * 1.15 beats the cheapest listing
  // Sell to a WTB buyer when they pay at least this share of a realistic sale
  // price: the list price, or Card Kingdom's price if that's lower — a list
  // price well above CK's (e.g. $19.89 vs $12.99) may not sell for a long
  // time, while a $12 WTB offer is money now.
  wtbShareOfSale: 0.9,
  // TheTCGMarketplace keeps this share of every sale (WTB or listing);
  // GOG pays out with none, so comparisons against GOG use what a TCGMP
  // sale actually brings in.
  tcgmpFee: 0.04,
  sanityFactor: 3, // cheapest listing vs CK price beyond 3x either way: likely a data error
};
const SELL_ROUTES = {
  listed: { label: "Listed on TCGMP", className: "delta up" },
  list: { label: "List on TCGMP", className: "tcg-marketplace" },
  wtb: { label: "Sell to WTB buyer", className: "tcg-wtb" },
  gog: { label: "Sell to GOG", className: "gog-price" },
  review: { label: "Manual review", className: "meta" },
};

function rememberedSellPlanOwner(owners) {
  let saved = null;
  try {
    saved = localStorage.getItem("sellPlanOwner");
  } catch (err) {
    // Not remembered.
  }
  if (saved !== null && (saved === "" || owners.includes(saved))) return saved;
  return owners.includes("Shared") ? "Shared" : "";
}

function sellRecommendation(item) {
  const cheapest = item.tcgmarketplace_price;
  // Already listed in our shop: report it, and whether someone's undercut us.
  if (item.tcgmarketplace_listed_qty > 0) {
    const listedPrice = item.tcgmarketplace_listed_price;
    const fresh = sellRecommendationFor(item);
    return {
      route: "listed",
      price: listedPrice,
      listedQty: item.tcgmarketplace_listed_qty,
      undercutBy: cheapest != null && cheapest < listedPrice ? cheapest : null,
      suggested: fresh.route === "list" ? fresh.price : null,
    };
  }
  return sellRecommendationFor(item);
}

function sellRecommendationFor(item) {
  const cheapest = item.tcgmarketplace_price;
  const wtb = item.tcgmarketplace_wtb_price;
  const gog = gogPrice(item.cardkingdom_buylist_price, GOG_CASH_MULTIPLIER);
  const ck = item.latest_price;
  if (cheapest == null) {
    return { route: "review", reason: "No matching Near Mint copy listed to price against" };
  }
  if (ck && (cheapest > ck * SELL_RULES.sanityFactor || cheapest < ck / SELL_RULES.sanityFactor)) {
    return { route: "review", reason: `Listing ${formatPrice(cheapest)} vs CK ${formatPrice(ck)} looks off` };
  }
  const undercut = cheapest >= SELL_RULES.switchPrice ? SELL_RULES.undercutBig : SELL_RULES.undercutSmall;
  const floor = Math.max(gog == null ? 0 : (gog * (1 + SELL_RULES.floorOverGog)) / (1 - SELL_RULES.tcgmpFee), wtb == null ? 0 : wtb);
  // Never above Card Kingdom's price: a lone high listing is one seller's ask, not proof it sells there.
  const ceiling = ck ? Math.min(cheapest - undercut, ck) : cheapest - undercut;
  const price = Math.round(Math.max(ceiling, floor, 0.01) * 100) / 100;
  const realisticSale = ck ? Math.min(price, ck) : price;
  if (wtb != null && wtb >= realisticSale * SELL_RULES.wtbShareOfSale) return { route: "wtb", price: wtb };
  if (gog != null && gog * (1 + SELL_RULES.gogWithin) > cheapest * (1 - SELL_RULES.tcgmpFee)) return { route: "gog", price: gog };
  return { route: "list", price };
}

function sellPlanCardEl({ item, rec }) {
  const el = document.createElement("div");
  el.className = "card";
  const qty = item.quantity || 1;
  const route = SELL_ROUTES[rec.route];
  const gainLoss = gainLossInfo(item);
  const action =
    rec.route === "review"
      ? `<div class="meta">${escapeHtml(rec.reason)}</div>`
      : rec.route === "listed"
      ? `<div class="price">Listed ×${rec.listedQty} at ${formatPrice(rec.price)}</div>` +
        (rec.undercutBy != null
          ? `<div class="delta down">⚠ Undercut: someone's at ${formatPrice(rec.undercutBy)}${rec.suggested != null ? ` — lower to ${formatPrice(rec.suggested)}` : ""}</div>`
          : `<div class="meta">Cheapest of the rest: ${formatPrice(item.tcgmarketplace_price)}</div>`)
      : `<div class="price">${rec.route === "list" ? "List at " : ""}${formatPrice(rec.price)}${qty > 1 ? ` <span class="meta">×${qty} = ${formatPrice(rec.price * qty)}</span>` : ""}</div>`;
  el.innerHTML = `
    ${item.image_url ? `<img class="card-image" src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.name || "")}" loading="lazy">` : ""}
    <div class="name">${escapeHtml(item.name)}${qty > 1 ? ` <span class="meta">×${qty}</span>` : ""}</div>
    <div class="meta">${escapeHtml(item.set_name || "")}</div>
    <div class="meta">${escapeHtml(item.printing || "")} · ${escapeHtml(item.condition || "Near Mint")}${item.owner ? ` · ${escapeHtml(item.owner)}` : ""}</div>
    <div class="${route.className}"><strong>${route.label}</strong></div>
    ${action}
    <div class="meta">Card Kingdom price: ${formatPrice(item.latest_price)}</div>
    ${gainLoss ? `<div class="delta ${gainLoss.direction}">${gainLoss.text}</div>` : ""}
    <div class="meta ck-buylist">Card Kingdom buylist: ${formatPrice(item.cardkingdom_buylist_price)}</div>
    <div class="meta gog-price">GOG Cash: ${formatPrice(gogPrice(item.cardkingdom_buylist_price, GOG_CASH_MULTIPLIER))}</div>
    <div class="meta gog-price">GOG Credit: ${formatPrice(gogPrice(item.cardkingdom_buylist_price, GOG_CREDIT_MULTIPLIER))}</div>
    <div class="meta tcg-marketplace">TheTCGMarketplace: ${formatPrice(item.tcgmarketplace_price)}</div>
    <div class="meta tcg-wtb">TheTCGMarketplace WTB: ${formatPrice(item.tcgmarketplace_wtb_price)}</div>
  `;
  return el;
}

let sellPlanEntries = [];

function renderSellPlan() {
  // Totals per route for the whole selection, regardless of the route filter.
  const money = (n) => `$${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  sellPlanTotals.innerHTML = Object.entries(SELL_ROUTES)
    .map(([key, { label }]) => {
      const group = sellPlanEntries.filter((e) => e.rec.route === key);
      const qtyOf = (e) => (key === "listed" ? e.rec.listedQty : e.item.quantity || 1);
      const copies = group.reduce((n, e) => n + qtyOf(e), 0);
      const value = group.reduce((n, e) => n + (e.rec.price || 0) * qtyOf(e), 0);
      const undercut = key === "listed" ? group.filter((e) => e.rec.undercutBy != null).length : 0;
      return `<div><div class="label">${escapeHtml(label)}</div><div class="value">${group.length}</div><div class="label">${copies} copies${key === "review" ? "" : ` · ${money(value)}`}${undercut ? ` · ⚠ ${undercut} undercut` : ""}</div></div>`;
    })
    .join("");
  sellPlanTotals.hidden = !sellPlanEntries.length;

  const shown = sellPlanEntries
    .filter((e) => !sellPlanRoute.value || e.rec.route === sellPlanRoute.value)
    .sort((a, b) => (b.rec.price || 0) * (b.item.quantity || 1) - (a.rec.price || 0) * (a.item.quantity || 1));
  sellPlanEl.innerHTML = "";
  if (!shown.length) {
    sellPlanEl.innerHTML = '<p class="empty">No cards for these filters.</p>';
    sellPlanMore.hidden = true;
    return;
  }
  let count = 0;
  const showNext = () => {
    shown.slice(count, count + SELL_PLAN_PAGE).forEach((entry) => sellPlanEl.appendChild(sellPlanCardEl(entry)));
    count = Math.min(count + SELL_PLAN_PAGE, shown.length);
    sellPlanMore.hidden = count >= shown.length;
    sellPlanMore.textContent = `Show more (${shown.length - count} left)`;
  };
  sellPlanMore.onclick = showNext;
  showNext();
}

// Our shop's live listings, overlaid on each card by its stored listing
// key — fetched fresh every time the Sell plan loads, so a new or changed
// listing shows up straight away rather than after the next refresh.
function withLiveListing(item, live) {
  if (!live || !item.tcgmarketplace_listing_key) return item;
  const mine = live[item.tcgmarketplace_listing_key];
  return { ...item, tcgmarketplace_listed_qty: mine ? mine.quantity : null, tcgmarketplace_listed_price: mine ? mine.price : null };
}

async function loadSellPlan() {
  try {
    const owner = sellPlanOwner.value;
    const [items, live] = await Promise.all([
      fetchJSON(`/api/watchlist${owner ? `?owner=${encodeURIComponent(owner)}` : ""}`),
      fetchJSON("/api/my-listings").then((d) => d.listings).catch(() => null),
    ]);
    sellPlanEntries = items.map((item) => withLiveListing(item, live)).map((item) => ({ item, rec: sellRecommendation(item) }));
    renderSellPlan();
  } catch (err) {
    sellPlanEl.innerHTML = `<p class="empty">Couldn't load the sell plan: ${escapeHtml(err.message)}</p>`;
  }
}

// A card is a "good deal" when buying it on TheTCGMarketplace would cost
// less than what GOG's own buylist (GOG Cash) would pay out for it —
// i.e. you could buy there and immediately cash out at GOG for a profit.
// Needs both prices to compare; a card missing either is left out rather
// than guessed at.
function goodDealInfo(item) {
  if (item.tcgmarketplace_price == null || item.cardkingdom_buylist_price == null) return null;
  const gogCash = gogPrice(item.cardkingdom_buylist_price, GOG_CASH_MULTIPLIER);
  if (gogCash == null || item.tcgmarketplace_price >= gogCash) return null;
  return { gogCash, margin: gogCash - item.tcgmarketplace_price };
}

// Only the best few deals are shown until expanded: with a large
// watchlist there can be 100+ (many worth cents), which pushed the
// watchlist itself far down the page.
const GOOD_DEALS_PREVIEW = 10;
let goodDealsExpanded = false;
const goodDealsToggle = document.getElementById("good-deals-toggle");

function renderGoodDeals(items) {
  const deals = items
    .map((item) => ({ item, deal: goodDealInfo(item) }))
    .filter((entry) => entry.deal)
    .sort((a, b) => b.deal.margin - a.deal.margin);

  goodDealsEl.innerHTML = "";
  goodDealsToggle.hidden = deals.length <= GOOD_DEALS_PREVIEW;
  goodDealsToggle.textContent = goodDealsExpanded ? "Show top 10 only" : `Show all ${deals.length} deals`;
  goodDealsToggle.onclick = () => {
    goodDealsExpanded = !goodDealsExpanded;
    renderGoodDeals(items);
  };
  if (!deals.length) {
    goodDealsEl.innerHTML = '<p class="empty">No deals right now — nothing in your inventory is currently cheaper on TheTCGMarketplace than GOG Cash.</p>';
    return;
  }

  (goodDealsExpanded ? deals : deals.slice(0, GOOD_DEALS_PREVIEW)).forEach(({ item, deal }) => {
    const el = document.createElement("div");
    el.className = "card";
    el.innerHTML = `
      ${item.image_url ? `<img class="card-image" src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.name || "")}" loading="lazy">` : ""}
      <div class="name">${escapeHtml(item.name)}</div>
      <div class="meta">${escapeHtml(item.set_name || "")}</div>
      <div class="meta">${escapeHtml(item.printing || "")} · ${escapeHtml(item.condition || "Near Mint")}${item.owner ? ` · ${escapeHtml(item.owner)}` : ""}</div>
      <div class="meta tcg-marketplace">TheTCGMarketplace: ${formatPrice(item.tcgmarketplace_price)}</div>
      <div class="meta gog-price">GOG Cash: ${formatPrice(deal.gogCash)}</div>
      <div class="price">+${formatPrice(deal.margin)} margin</div>
    `;
    goodDealsEl.appendChild(el);
  });
}

function renderWatchlist(items) {
  watchlistEl.innerHTML = "";
  renderPortfolioValue(items);
  renderGoodDeals(items);
  if (!items.length) {
    watchlistEl.innerHTML = "<p class=\"empty\">Nothing tracked yet — search above and hit Track.</p>";
    return;
  }

  items.forEach((item) => {
    const delta = deltaInfo(item.latest_price, item.previous_price);
    const gainLoss = gainLossInfo(item);
    const qty = item.quantity || 1;
    const el = document.createElement("div");
    el.className = "card";
    el.innerHTML = `
      ${item.image_url ? `<img class="card-image" src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.name || "")}" loading="lazy">` : ""}
      <div class="name">${escapeHtml(item.name)}${qty > 1 ? ` <span class="meta">×${qty}</span>` : ""}</div>
      <div class="meta">${escapeHtml(item.set_name || "")}</div>
      <div class="meta">${escapeHtml(item.printing || "")} · ${escapeHtml(item.condition || "Near Mint")}${item.owner ? ` · ${escapeHtml(item.owner)}` : ""}</div>
      <div class="price">${formatPrice(item.latest_price)}${qty > 1 && item.latest_price != null ? ` <span class="meta">(${formatPrice(item.latest_price * qty)} total)</span>` : ""}</div>
      ${delta ? `<div class="delta ${delta.direction}">${delta.text}</div>` : ""}
      ${gainLoss ? `<div class="delta ${gainLoss.direction}">${gainLoss.text}</div>` : ""}
      <div class="meta ck-buylist">Card Kingdom buylist: ${formatPrice(item.cardkingdom_buylist_price)}</div>
      <div class="meta gog-price">GOG Cash: ${formatPrice(gogPrice(item.cardkingdom_buylist_price, GOG_CASH_MULTIPLIER))}</div>
      <div class="meta gog-price">GOG Credit: ${formatPrice(gogPrice(item.cardkingdom_buylist_price, GOG_CREDIT_MULTIPLIER))}</div>
      ${item.tcgmarketplace_price != null ? `<div class="meta tcg-marketplace">TheTCGMarketplace: ${formatPrice(item.tcgmarketplace_price)}</div>` : ""}
      ${item.tcgmarketplace_wtb_price != null ? `<div class="meta tcg-wtb">TheTCGMarketplace WTB: ${formatPrice(item.tcgmarketplace_wtb_price)}</div>` : ""}
      <div class="actions">
        <button type="button" data-action="add-copies">Add more</button>
        <button type="button" data-action="history">History</button>
        <button type="button" class="secondary" data-action="remove">Remove</button>
      </div>
    `;
    el.querySelector('[data-action="add-copies"]').addEventListener("click", () =>
      openAddCopiesDialog(item)
    );
    el.querySelector('[data-action="history"]').addEventListener("click", () =>
      showHistory(item)
    );
    el.querySelector('[data-action="remove"]').addEventListener("click", () =>
      removeCard(item.id)
    );
    watchlistEl.appendChild(el);
  });
}

function renderPortfolioValue(items) {
  const total = items.reduce(
    (sum, item) => sum + (item.latest_price != null ? item.latest_price * (item.quantity || 1) : 0),
    0
  );
  const totalCards = items.reduce((sum, item) => sum + (item.quantity || 1), 0);

  // Only items with *both* a known cost and a current price go into this —
  // mixing in the full current value of uncosted items would inflate the
  // apparent gain with value that was never actually compared to a cost.
  let costBasis = 0;
  let valueOfCostedItems = 0;
  let hasCostBasis = false;
  items.forEach((item) => {
    if (item.purchase_price != null && item.latest_price != null) {
      hasCostBasis = true;
      const qty = item.quantity || 1;
      costBasis += item.purchase_price * qty;
      valueOfCostedItems += item.latest_price * qty;
    }
  });
  let gainText = "";
  if (hasCostBasis) {
    const gain = valueOfCostedItems - costBasis;
    const sign = gain > 0 ? "+" : "";
    gainText = ` — cost ${formatPrice(costBasis)}, ${sign}${gain.toFixed(2)}`;
  }

  portfolioValueEl.textContent = `Portfolio value: ${formatPrice(total)} (${totalCards} card${totalCards === 1 ? "" : "s"})${gainText}`;
}

function deltaInfo(latest, previous) {
  if (latest === null || latest === undefined || previous === null || previous === undefined) {
    return null;
  }
  const diff = latest - previous;
  if (Math.abs(diff) < 0.005) return null;
  const pct = (diff / previous) * 100;
  const direction = diff > 0 ? "up" : "down";
  const sign = diff > 0 ? "+" : "";
  return { direction, text: `${sign}${diff.toFixed(2)} (${sign}${pct.toFixed(1)}%)` };
}

function gainLossInfo(item) {
  if (item.purchase_price == null || item.latest_price == null) return null;
  const qty = item.quantity || 1;
  const perCardGain = item.latest_price - item.purchase_price;
  const totalGain = perCardGain * qty;
  const pct = (perCardGain / item.purchase_price) * 100;
  const direction = totalGain > 0 ? "up" : totalGain < 0 ? "down" : "";
  const sign = totalGain > 0 ? "+" : "";
  return {
    direction,
    text: `Cost ${formatPrice(item.purchase_price)}/ea · ${sign}${totalGain.toFixed(2)} (${sign}${pct.toFixed(1)}%)`,
  };
}

async function removeCard(id) {
  try {
    await fetchJSON(`/api/watchlist/${id}`, { method: "DELETE" });
    await loadWatchlist();
  } catch (err) {
    showError(watchlistError, err.message);
  }
}

function openAddCopiesDialog(item) {
  addCopiesTargetId = item.id;
  addCopiesTitle.textContent = `Add more copies — ${item.name} (${item.condition || "Near Mint"})`;
  addCopiesQty.value = "1";
  addCopiesCost.value = "";
  showError(addCopiesError, "");
  addCopiesDialog.showModal();
}

async function submitAddCopies(event) {
  event.preventDefault();
  const quantity = Number(addCopiesQty.value) || 0;
  const cost = addCopiesCost.value;
  try {
    await fetchJSON(`/api/watchlist/${addCopiesTargetId}/add-copies`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        quantity,
        purchasePrice: cost === "" ? null : Number(cost),
      }),
    });
    addCopiesDialog.close();
    await loadWatchlist();
  } catch (err) {
    showError(addCopiesError, err.message);
  }
}

async function refreshPrices() {
  refreshBtn.disabled = true;
  refreshBtn.textContent = "Refreshing…";
  try {
    const items = await fetchJSON("/api/refresh", { method: "POST" });
    renderWatchlist(items);
  } catch (err) {
    showError(watchlistError, err.message);
  } finally {
    refreshBtn.disabled = false;
    refreshBtn.textContent = "Refresh prices";
  }
}

async function importCsv(file, confirmRemovals = false) {
  if (!currentOwner()) {
    importStatus.hidden = false;
    importStatus.className = "error";
    importStatus.textContent = 'Enter your name in "Tracking as" above before importing, so this collection is tagged as yours.';
    currentOwnerInput.focus();
    return;
  }

  importStatus.hidden = true;
  importProgress.hidden = false;
  importProgressLabel.textContent = `Uploading ${file.name}…`;
  importProgressBar.value = 0;
  importProgressBar.max = 1;

  const formData = new FormData();
  formData.append("file", file);
  formData.append("owner", currentOwner());
  formData.append("confirmRemovals", String(confirmRemovals));

  try {
    const { jobId } = await fetchJSON("/api/watchlist/import", { method: "POST", body: formData });
    await pollImportJob(jobId, file);
  } catch (err) {
    importProgress.hidden = true;
    importStatus.hidden = false;
    importStatus.className = "error";
    importStatus.textContent = err.message;
  }
}

async function pollImportJob(jobId, file) {
  // Each phase (Scryfall lookup, Card Kingdom price lookup, saving to the
  // watchlist) has its own done/total, not one continuous 0-100% — the
  // bar resets between phases, with the label naming which one is active,
  // rather than faking a single unified percentage across very different
  // step counts.
  for (;;) {
    const job = await fetchJSON(`/api/watchlist/import/${jobId}/status`);
    importProgressLabel.textContent = `${job.phase} (${job.done}/${job.total})`;
    importProgressBar.max = job.total || 1;
    importProgressBar.value = job.done || 0;

    if (job.finished) {
      importProgress.hidden = true;
      importStatus.hidden = false;
      if (job.error) {
        importStatus.className = "error";
        importStatus.textContent = job.error;
      } else {
        const result = job.result;
        // A CSV that's missing most of what this owner already has
        // tracked gets held back rather than silently deleted — confirmed
        // live that an accidental partial/stale import can otherwise wipe
        // almost an entire collection with no warning. Re-running with
        // explicit confirmation is the only way those removals go through.
        if (result.needs_confirmation) {
          importStatus.className = "error";
          importStatus.textContent =
            `This CSV is missing ${result.pending_removal_count} card(s) you're currently tracking as ${currentOwner()} — ` +
            "importing would untrack all of them. Nothing was removed.";
          const proceed = window.confirm(
            `${result.pending_removal_count} card(s) you're tracking as ${currentOwner()} aren't in this CSV.\n\n` +
              "Untrack all of them and finish this import? This can't be undone from here."
          );
          if (proceed) {
            await importCsv(file, true);
          }
          return;
        }
        importStatus.className = result.skipped ? "error" : "status-info";
        const summary = `Imported ${result.imported} card(s)${result.skipped ? `, skipped ${result.skipped}` : ""}${result.removed ? `, removed ${result.removed} no longer in this CSV` : ""}.`;
        const errorList =
          result.errors && result.errors.length
            ? `<ul class="import-errors">${result.errors.map((e) => `<li>${escapeHtml(e)}</li>`).join("")}</ul>`
            : "";
        importStatus.innerHTML = `${escapeHtml(summary)}${errorList}`;
      }
      await Promise.all([loadWatchlist(), loadOwners()]);
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
}

async function showHistory(item) {
  try {
    const [market, buylist] = await Promise.all([
      fetchJSON(`/api/watchlist/${item.id}/history`),
      fetchJSON(`/api/watchlist/${item.id}/history?kind=buylist`),
    ]);
    historyTitle.innerHTML = `${escapeHtml(item.name)} — ${escapeHtml(item.printing || "")}
      <span class="meta"><span style="color:#5b8cff">■</span> Market &nbsp; <span style="color:#d4a24c">■</span> Buylist</span>`;
    drawSparkline(historyCanvas, [
      { data: market, color: "#5b8cff" },
      { data: buylist, color: "#d4a24c" },
    ]);
    historyDialog.showModal();
  } catch (err) {
    showError(watchlistError, err.message);
  }
}

function pointDate(point) {
  return point.date || point.recorded_at;
}

function formatDate(dateStr) {
  const d = new Date(dateStr);
  if (isNaN(d)) return "";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function drawSparkline(canvas, series) {
  const ctx = canvas.getContext("2d");
  const { width, height } = canvas;
  ctx.clearRect(0, 0, width, height);

  const usable = series.filter((s) => s.data.length >= 2);
  if (!usable.length) {
    ctx.fillStyle = "#9096a3";
    ctx.font = "14px sans-serif";
    ctx.fillText("Not enough data yet — check back after another refresh.", 12, height / 2);
    return;
  }

  const allPrices = usable.flatMap((s) => s.data.map((h) => h.price)).filter((p) => p != null);
  const min = Math.min(...allPrices);
  const max = Math.max(...allPrices);
  const padLeft = 12;
  const padRight = 12;
  const padTop = 16;
  const padBottom = 22;
  const chartHeight = height - padTop - padBottom;
  const range = max - min || 1;

  usable.forEach(({ data, color }) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    data.forEach((point, i) => {
      const x = padLeft + (i / (data.length - 1)) * (width - padLeft - padRight);
      const y = padTop + chartHeight - ((point.price - min) / range) * chartHeight;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
  });

  ctx.fillStyle = "#9096a3";
  ctx.font = "12px sans-serif";
  ctx.textAlign = "left";
  ctx.fillText(`$${min.toFixed(2)}`, 4, padTop + chartHeight);
  ctx.fillText(`$${max.toFixed(2)}`, 4, padTop);

  // Date ticks along the x-axis, positioned using whichever series has the
  // most points — series can differ slightly in length (e.g. a night with
  // no buylist price recorded), so the longest one is the closest proxy
  // for the chart's actual date range.
  const reference = usable.reduce((a, b) => (b.data.length > a.data.length ? b : a));
  const dates = reference.data.map(pointDate);
  const tickCount = Math.min(4, dates.length);
  for (let t = 0; t < tickCount; t++) {
    const idx = tickCount === 1 ? 0 : Math.round((t / (tickCount - 1)) * (dates.length - 1));
    const x = padLeft + (idx / (dates.length - 1 || 1)) * (width - padLeft - padRight);
    // Left/right-align the end ticks instead of centering, so the label
    // text stays inside the canvas instead of clipping past its edges.
    ctx.textAlign = t === 0 ? "left" : t === tickCount - 1 ? "right" : "center";
    ctx.fillText(formatDate(dates[idx]), x, height - 4);
  }
  ctx.textAlign = "left";
}

async function showCardHistory(card) {
  try {
    const data = await fetchJSON(`/api/lookup/${encodeURIComponent(card.mtgjsonId)}`);
    historyTitle.innerHTML = `${escapeHtml(data.name)} — ${escapeHtml(data.set || "")}
      <span class="meta"><span style="color:#5b8cff">■</span> Market</span>`;
    drawSparkline(historyCanvas, [{ data: data.history, color: "#5b8cff" }]);
    historyDialog.showModal();
  } catch (err) {
    showError(searchError, err.message);
  }
}

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

searchForm.addEventListener("submit", runSearch);
searchInput.addEventListener("input", scheduleAutocomplete);
searchInput.addEventListener("keydown", handleSearchInputKeydown);
searchInput.addEventListener("blur", hideSuggestions);
refreshBtn.addEventListener("click", refreshPrices);
closeHistoryBtn.addEventListener("click", () => historyDialog.close());
addCopiesForm.addEventListener("submit", submitAddCopies);
closeAddCopiesBtn.addEventListener("click", () => addCopiesDialog.close());
importInput.addEventListener("change", () => {
  if (importInput.files.length) {
    importCsv(importInput.files[0]);
    importInput.value = "";
  }
});
ownerFilter.addEventListener("change", loadWatchlist);
sortSelect.addEventListener("change", loadWatchlist);
sellPlanOwner.addEventListener("change", () => {
  try {
    localStorage.setItem("sellPlanOwner", sellPlanOwner.value);
  } catch (err) {
    // Non-critical.
  }
  loadSellPlan();
});
sellPlanRoute.addEventListener("change", renderSellPlan);

try {
  currentOwnerInput.value = localStorage.getItem("currentOwner") || "";
} catch (err) {
  // localStorage can throw in some browser contexts — just skip remembering it.
}
currentOwnerInput.addEventListener("change", () => {
  try {
    localStorage.setItem("currentOwner", currentOwnerInput.value.trim());
  } catch (err) {
    // Non-critical.
  }
});

// ---- Market deals: every card Card Kingdom buys (published by the
// nightly / on-demand GitHub jobs; see market_deals.py) ----
const marketDealsEl = document.getElementById("market-deals");
const marketDealsSub = document.getElementById("market-deals-sub");
const marketDealsTotals = document.getElementById("market-deals-totals");
const marketDealsMore = document.getElementById("market-deals-more");
const marketDealsSearch = document.getElementById("market-deals-search");
const marketDealsThreshold = document.getElementById("market-deals-threshold");
const marketDealsMinPct = document.getElementById("market-deals-min-pct");
const marketDealsSort = document.getElementById("market-deals-sort");
const marketDealsMinMargin = document.getElementById("market-deals-min-margin");
const marketDealsHideSelling = document.getElementById("market-deals-hide-selling");
let myListedKeys = new Set();
const MARKET_DEALS_PAGE = 40;
const FINISH_LABELS = { nonfoil: "Normal", foil: "Foil", etched: "Etched Foil" };
const finishHtml = (finish) => {
  const label = FINISH_LABELS[finish] || finish || "";
  if (finish === "etched") return `<span class="etched-tag">${escapeHtml(label)}</span>`;
  if (finish === "foil") return `<span class="foil-tag">${escapeHtml(label)}</span>`;
  return escapeHtml(label);
};
// What you buy below, and sell at: GOG Cash, or Card Kingdom's own buylist.
const MARKET_THRESHOLDS = {
  gog: { multiplier: GOG_CASH_MULTIPLIER, label: "GOG Cash" },
  ck: { multiplier: 1, label: "CK buylist" },
};
let marketDeals = [];
let marketDealsLoaded = false;

function marketThreshold() {
  return MARKET_THRESHOLDS[marketDealsThreshold.value] || MARKET_THRESHOLDS.gog;
}

// Re-totals a deal for the chosen threshold from its qualifying listings
// ([[price, qty]], all under GOG Cash). Null if no copy is under it.
function marketDealAt(d, threshold) {
  const sellAt = d.cardkingdom_buylist_price * threshold.multiplier;
  const listings = d.listings || (threshold.multiplier === GOG_CASH_MULTIPLIER ? [[d.cheapest_price, d.copies_under_gog_cash]] : []);
  const under = listings.filter(([price]) => price < sellAt);
  if (!under.length) return null;
  const cheapest = Math.min(...under.map(([price]) => price));
  const copies = under.reduce((n, [, qty]) => n + qty, 0);
  const cost = under.reduce((n, [price, qty]) => n + price * qty, 0);
  return {
    ...d,
    sell_at: sellAt,
    cheapest_price: cheapest,
    margin: sellAt - cheapest,
    profit_pct: cheapest > 0 ? ((sellAt - cheapest) / cheapest) * 100 : 0,
    copies_under_gog_cash: copies,
    total_cost: cost,
    total_payout: sellAt * copies,
    total_profit: sellAt * copies - cost,
  };
}

function dealListedKey(deal) {
  return `${(deal.name || "").toLowerCase()}|${(deal.set_name || "").toLowerCase()}|${FINISH_LABELS[deal.finish] || deal.finish || ""}`;
}

function marketDealCardEl(deal) {
  const el = document.createElement("div");
  const isSelling = myListedKeys.has(dealListedKey(deal));
  el.className = "card" + (isSelling ? " deal-selling" : "");
  const copies = deal.copies_under_gog_cash;
  const label = marketThreshold().label;
  el.innerHTML = `
    ${deal.image_url ? `<img class="card-image" src="${escapeHtml(deal.image_url)}" alt="${escapeHtml(deal.name || "")}" loading="lazy">` : ""}
    <div class="name">${escapeHtml(deal.name)}${isSelling ? ' <span class="selling-badge">Selling</span>' : ""}</div>
    <div class="meta">${escapeHtml(deal.set_name || "")} #${escapeHtml(deal.collector_number || "")}</div>
    <div class="meta">${finishHtml(deal.finish)} · Near Mint${deal.lang && deal.lang !== "en" ? ` · ${escapeHtml(deal.lang.toUpperCase())}` : ""}</div>
    <div class="meta tcg-marketplace">TheTCGMarketplace from: ${formatPrice(deal.cheapest_price)}</div>
    <div class="meta gog-price">${label}: ${formatPrice(deal.sell_at)}</div>
    <div class="price">+${formatPrice(deal.margin)} <span class="meta">(+${deal.profit_pct.toFixed(0)}%)</span></div>
    <div class="supply">${copies} cop${copies === 1 ? "y" : "ies"} under ${label} · ${formatPrice(deal.total_profit)} total</div>
    <div class="actions"><button type="button" class="track-purchase-btn secondary">Track purchase</button></div>
  `;
  el.querySelector(".track-purchase-btn").addEventListener("click", () => openTrackPurchaseDialog(deal));
  return el;
}

function renderMarketDeals() {
  const terms = marketDealsSearch.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const minPct = Number(marketDealsMinPct.value) || 0;
  const minMargin = Number(marketDealsMinMargin.value) || 0;
  const hideSelling = marketDealsHideSelling.checked;
  const sortKey = marketDealsSort.value;
  const threshold = marketThreshold();
  const deals = marketDeals
    .map((d) => marketDealAt(d, threshold))
    .filter((d) => d && d.profit_pct >= minPct && d.margin >= minMargin)
    .filter((d) => !hideSelling || !myListedKeys.has(dealListedKey(d)))
    .filter((d) => terms.every((t) => `${d.name || ""} ${d.set_name || ""}`.toLowerCase().includes(t)))
    .sort((a, b) => b[sortKey] - a[sortKey]);

  // Totals for exactly the deals shown: buying every qualifying copy.
  const money = (n) => `$${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const sum = (key) => deals.reduce((n, d) => n + d[key], 0);
  const cost = sum("total_cost");
  const profit = sum("total_profit");
  marketDealsTotals.innerHTML = [
    ["Cards", deals.length.toLocaleString()],
    ["Copies", sum("copies_under_gog_cash").toLocaleString()],
    ["You spend", money(cost)],
    [`Payout (${threshold.label})`, money(sum("total_payout"))],
    ["Profit", money(profit)],
    ["Return", cost > 0 ? `${((profit / cost) * 100).toFixed(0)}%` : "—"],
  ]
    .map(([label, value]) => `<div><div class="label">${escapeHtml(label)}</div><div class="value">${value}</div></div>`)
    .join("");
  marketDealsTotals.hidden = !deals.length;

  marketDealsEl.innerHTML = "";
  if (!deals.length) {
    marketDealsEl.innerHTML = '<p class="empty">No market deals for these filters.</p>';
    marketDealsMore.hidden = true;
    return;
  }
  let count = 0;
  const showNext = () => {
    deals.slice(count, count + MARKET_DEALS_PAGE).forEach((d) => marketDealsEl.appendChild(marketDealCardEl(d)));
    count = Math.min(count + MARKET_DEALS_PAGE, deals.length);
    marketDealsMore.hidden = count >= deals.length;
    marketDealsMore.textContent = `Show more (${deals.length - count} left)`;
  };
  marketDealsMore.onclick = showNext;
  showNext();
}

async function loadMarketDeals() {
  marketDealsEl.innerHTML = '<p class="empty">Loading…</p>';
  try {
    const [data, watchlist] = await Promise.all([
      fetchJSON("/api/market-deals"),
      fetchJSON("/api/watchlist").catch(() => []),
    ]);
    marketDeals = data.deals || [];
    marketDealsLoaded = true;

    // Build the set of card identifiers we're currently listing on TCGMP.
    myListedKeys = new Set(
      watchlist
        .filter((item) => item.tcgmarketplace_listed_qty > 0)
        .map((item) => `${(item.name || "").toLowerCase()}|${(item.set_name || "").toLowerCase()}|${item.printing || ""}`)
    );

    if (data.generated_at) {
      const shown = marketDeals.length < (data.total_deals || 0) ? ` (top ${marketDeals.length} shown)` : "";
      const sellingCount = marketDeals.filter((d) => myListedKeys.has(dealListedKey(d))).length;
      marketDealsSub.textContent =
        `Any card Card Kingdom buys with GOG Cash ≥ ${formatPrice(data.min_gog_cash)} (${data.checked} checked)${shown} — ` +
        `Near Mint, same-language copies only — last updated ${new Date(data.generated_at).toLocaleString()}` +
        (sellingCount > 0 ? ` · ${sellingCount} already in your Sell plan` : "");
    }
    renderMarketDeals();
  } catch (err) {
    marketDealsEl.innerHTML = `<p class="empty">Couldn't load market deals: ${escapeHtml(err.message)}</p>`;
  }
}

for (const [select, key] of [
  [marketDealsThreshold, "marketDealsThreshold"],
  [marketDealsMinPct, "marketDealsMinPct"],
  [marketDealsSort, "marketDealsSort"],
  [marketDealsMinMargin, "marketDealsMinMargin"],
]) {
  try {
    const saved = localStorage.getItem(key);
    if (saved !== null && [...select.options].some((o) => o.value === saved)) select.value = saved;
  } catch (err) {
    // Not remembered.
  }
  select.addEventListener("change", () => {
    try {
      localStorage.setItem(key, select.value);
    } catch (err) {
      // Non-critical.
    }
    renderMarketDeals();
  });
}
try {
  marketDealsHideSelling.checked = localStorage.getItem("marketDealsHideSelling") === "true";
} catch (err) { /* non-critical */ }
marketDealsHideSelling.addEventListener("change", () => {
  try { localStorage.setItem("marketDealsHideSelling", marketDealsHideSelling.checked); } catch (err) { /* non-critical */ }
  renderMarketDeals();
});

let marketDealsSearchTimer;
marketDealsSearch.addEventListener("input", () => {
  clearTimeout(marketDealsSearchTimer);
  marketDealsSearchTimer = setTimeout(renderMarketDeals, 200);
});

// ---- Auctions (published every 30 minutes by auction_deals.py) ----
const auctionsEl = document.getElementById("auctions");
const auctionsSub = document.getElementById("auctions-sub");
const auctionsFilter = document.getElementById("auctions-filter");
let auctions = [];
let auctionsLoaded = false;

function auctionTimeLeft(endsAt) {
  if (!endsAt) return "";
  const ms = new Date(endsAt) - Date.now();
  if (ms <= 0) return "Ended";
  const mins = Math.floor(ms / 60000);
  const d = Math.floor(mins / 1440);
  const h = Math.floor((mins % 1440) / 60);
  const m = mins % 60;
  return `Ends in ${d ? `${d}d ` : ""}${d || h ? `${h}h ` : ""}${m}m`;
}

function auctionCardEl(a) {
  const el = document.createElement("div");
  el.className = "card";
  const vsGog = (margin) =>
    margin == null ? "" : ` <span class="delta ${margin > 0 ? "up" : "down"}">(${margin > 0 ? "+" : "-"}${formatPrice(Math.abs(margin))} vs GOG)</span>`;
  el.innerHTML = `
    ${a.image_url ? `<img class="card-image" src="${escapeHtml(a.image_url)}" alt="${escapeHtml(a.name || "")}" loading="lazy">` : ""}
    <div class="name">${escapeHtml(a.name)}</div>
    <div class="meta">${escapeHtml(a.set_name || "")}${a.collector_number ? ` #${escapeHtml(a.collector_number)}` : ""}</div>
    <div class="meta">${finishHtml(a.finish)} · ${escapeHtml(a.condition || "")}${a.lang && a.lang !== "en" ? ` · ${escapeHtml(a.lang.toUpperCase())}` : ""}${a.graded ? " · Graded" : ""}${a.quantity > 1 ? ` · ×${a.quantity}` : ""}</div>
    <div class="${a.is_deal ? "delta up" : "meta"}"><strong>${a.is_deal ? "Deal" : a.gog_cash == null ? "No CK price" : "Not a deal"}</strong> · <span class="ends" data-ends="${escapeHtml(a.ends_at || "")}">${auctionTimeLeft(a.ends_at)}</span></div>
    ${a.next_bid != null ? `<div class="meta">${a.current_bid == null ? "Starting bid" : "Next bid"}: ${formatPrice(a.next_bid)}${vsGog(a.margin)}</div>` : ""}
    ${a.buyout_price != null ? `<div class="meta">Buyout: ${formatPrice(a.buyout_price)}${vsGog(a.buyout_margin)}</div>` : ""}
    <div class="meta gog-price">GOG Cash: ${formatPrice(a.gog_cash)}</div>
    <div class="meta ck-buylist">Card Kingdom buylist: ${formatPrice(a.cardkingdom_buylist_price)}</div>
    <div class="meta tcg-marketplace">Cheapest TheTCGMarketplace listing: ${formatPrice(a.cheapest_listing)}</div>
    ${a.seller ? `<div class="meta">Seller: ${escapeHtml(a.seller)}</div>` : ""}
  `;
  return el;
}

function renderAuctions() {
  const filter = auctionsFilter.value;
  const shown = auctions.filter(
    (a) => filter === "all" || (filter === "deals" ? a.is_deal : (a.condition || "").toUpperCase() === "NM")
  );
  auctionsEl.innerHTML = "";
  if (!shown.length) {
    auctionsEl.innerHTML = `<p class="empty">${filter === "deals" ? "No auction deals right now." : "No matching auctions."}</p>`;
    return;
  }
  shown.forEach((a) => auctionsEl.appendChild(auctionCardEl(a)));
}

async function loadAuctions() {
  auctionsEl.innerHTML = '<p class="empty">Loading…</p>';
  try {
    const data = await fetchJSON("/api/auctions");
    auctions = data.auctions || [];
    auctionsLoaded = true;
    auctionsSub.textContent =
      `${data.total_deals} deal${data.total_deals === 1 ? "" : "s"} among ${data.total_auctions} live Magic auctions — ` +
      `a deal is Near Mint and winning at the next bid (or buying out) costs less than GOG Cash — checked ${new Date(data.generated_at).toLocaleString()}`;
    renderAuctions();
  } catch (err) {
    auctionsEl.innerHTML = `<p class="empty">Couldn't load auctions: ${escapeHtml(err.message)}</p>`;
  }
}

try {
  const savedAuctionsFilter = localStorage.getItem("auctionsFilter");
  if (savedAuctionsFilter !== null && [...auctionsFilter.options].some((o) => o.value === savedAuctionsFilter)) {
    auctionsFilter.value = savedAuctionsFilter;
  }
} catch (err) {
  // Not remembered.
}
auctionsFilter.addEventListener("change", () => {
  try {
    localStorage.setItem("auctionsFilter", auctionsFilter.value);
  } catch (err) {
    // Non-critical.
  }
  renderAuctions();
});
// Keep the countdowns current without re-rendering the cards.
setInterval(() => {
  document.querySelectorAll("#auctions .ends").forEach((el) => (el.textContent = auctionTimeLeft(el.dataset.ends)));
}, 30000);

// Section buttons at the top: every panel starts closed; a button opens
// its panel (closing any other), and clicking the open one closes it.
const sectionTabs = [...document.querySelectorAll(".section-tabs .tab")];

function openSection(panelId) {
  sectionTabs.forEach((tab) => {
    const open = tab.dataset.panel === panelId;
    tab.setAttribute("aria-expanded", String(open));
    document.getElementById(tab.dataset.panel).hidden = !open;
  });
  // Market deals are fetched the first time their section is opened.
  if (panelId === "market-deals-panel" && !marketDealsLoaded) loadMarketDeals();
  // Auctions change every 30 minutes, so they're re-fetched on every open.
  if (panelId === "auctions-panel") loadAuctions();
  // Re-read our shop's listings every time the Sell plan is opened.
  if (panelId === "sell-plan-panel") loadSellPlan();
  // Reload deal orders every time that panel is opened.
  if (panelId === "deal-orders-panel") loadDealOrders();
  // Analytics loaded on first open, re-fetched on subsequent opens.
  if (panelId === "analytics-panel") loadAnalytics();
}

sectionTabs.forEach((tab) =>
  tab.addEventListener("click", () => openSection(tab.getAttribute("aria-expanded") === "true" ? null : tab.dataset.panel))
);
openSection(null);

// Owners first, so the Sell plan's owner (default Shared) is set before
// the first loadWatchlist() -> loadSellPlan().
loadOwners().then(loadWatchlist);
const conditionsLoaded = loadConditions();

// ---- Deal orders (market deal purchases pipeline) ----
const dealOrdersBadge = document.getElementById("deal-orders-badge");
const dealOrdersAwaitingSection = document.getElementById("deal-orders-awaiting");
const dealOrdersAwaitingList = document.getElementById("deal-orders-awaiting-list");
const dealOrdersReadySection = document.getElementById("deal-orders-ready");
const dealOrdersReadyList = document.getElementById("deal-orders-ready-list");
const dealOrdersEmpty = document.getElementById("deal-orders-empty");
const lotPurchaseForm = document.getElementById("lot-purchase-form");
const lotPurchasesTable = document.getElementById("lot-purchases-table");
const lotPurchasesBody = document.getElementById("lot-purchases-body");
const lotPurchasesEmpty = document.getElementById("lot-purchases-empty");

// Track purchase dialog
const trackPurchaseDialog = document.getElementById("track-purchase-dialog");
const trackPurchaseForm = document.getElementById("track-purchase-form");
const trackPurchaseCardLabel = document.getElementById("track-purchase-card-label");
const trackPurchaseQty = document.getElementById("track-purchase-qty");
const trackPurchasePrice = document.getElementById("track-purchase-price");
const trackPurchaseError = document.getElementById("track-purchase-error");
let trackPurchaseDeal = null;

function openTrackPurchaseDialog(deal) {
  trackPurchaseDeal = deal;
  const finishLabel = FINISH_LABELS[deal.finish] || deal.finish;
  trackPurchaseCardLabel.textContent = `${deal.name} · ${deal.set_name || ""} · ${finishLabel} · GOG Cash ${formatPrice(deal.sell_at)}`;
  trackPurchaseQty.value = "1";
  trackPurchasePrice.value = deal.cheapest_price != null ? deal.cheapest_price.toFixed(2) : "";
  trackPurchaseError.hidden = true;
  trackPurchaseDialog.showModal();
}

document.getElementById("track-purchase-cancel").addEventListener("click", () => trackPurchaseDialog.close());

trackPurchaseForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!trackPurchaseDeal) return;
  trackPurchaseError.hidden = true;
  const qty = parseInt(trackPurchaseQty.value, 10);
  const price = trackPurchasePrice.value !== "" ? parseFloat(trackPurchasePrice.value) : null;
  if (!qty || qty < 1) {
    trackPurchaseError.textContent = "Quantity must be at least 1.";
    trackPurchaseError.hidden = false;
    return;
  }
  const btn = document.getElementById("track-purchase-submit");
  btn.disabled = true;
  try {
    await fetchJSON("/api/market-deal-orders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: trackPurchaseDeal.name,
        set_name: trackPurchaseDeal.set_name,
        set_code: trackPurchaseDeal.set_code,
        collector_number: trackPurchaseDeal.collector_number,
        finish: trackPurchaseDeal.finish,
        lang: trackPurchaseDeal.lang,
        image_url: trackPurchaseDeal.image_url,
        purchase_price: price,
        quantity: qty,
        gog_cash: trackPurchaseDeal.sell_at,
      }),
    });
    trackPurchaseDialog.close();
    loadDealOrders();
  } catch (err) {
    trackPurchaseError.textContent = err.message || "Failed to save.";
    trackPurchaseError.hidden = false;
  } finally {
    btn.disabled = false;
  }
});

function dealOrderCardEl(order) {
  const el = document.createElement("div");
  el.className = "card" + (order.intent === "sell_gog" ? " intent-sell-gog" : order.intent === "hold" ? " intent-hold" : "");
  const profit = order.gog_cash != null && order.purchase_price != null
    ? (order.gog_cash - order.purchase_price) * order.quantity
    : null;
  const statusLabel = order.status === "purchased" ? "Awaiting pickup" : "Ready for GOG";

  el.innerHTML = `
    ${order.image_url ? `<img class="card-image" src="${escapeHtml(order.image_url)}" alt="${escapeHtml(order.name || "")}" loading="lazy">` : ""}
    <div class="name">${escapeHtml(order.name)}</div>
    <div class="meta">${escapeHtml(order.set_name || "")}${order.collector_number ? ` #${escapeHtml(order.collector_number)}` : ""}</div>
    <div class="meta finish-line">${finishHtml(order.finish)}${order.lang && order.lang !== "en" ? ` · ${escapeHtml(order.lang.toUpperCase())}` : ""}${order.quantity > 1 ? ` · ×${order.quantity}` : ""} <button type="button" class="finish-edit-btn" title="Wrong finish? Toggle it">✎</button></div>
    <div class="finish-picker" hidden>
      ${["nonfoil","foil","etched"].map((f) => `<button type="button" class="finish-opt${order.finish === f ? " active" : ""}" data-finish="${f}">${FINISH_LABELS[f] || f}</button>`).join("")}
      <p class="finish-crosscheck" hidden></p>
    </div>
    ${order.purchase_price != null ? `<div class="meta tcg-marketplace">Paid: ${formatPrice(order.purchase_price)}${order.quantity > 1 ? ` × ${order.quantity} = ${formatPrice(order.purchase_price * order.quantity)}` : ""}</div>` : ""}
    ${order.gog_cash != null ? `<div class="meta gog-price">GOG Cash: ${formatPrice(order.gog_cash)}${order.quantity > 1 ? ` × ${order.quantity} = ${formatPrice(order.gog_cash * order.quantity)}` : ""}</div>` : ""}
    ${profit != null ? `<div class="price">+${formatPrice(profit)} profit</div>` : ""}
    <div class="meta" style="margin-top:4px"><span class="deal-order-status ${order.status}">${escapeHtml(statusLabel)}</span> · ${new Date(order.purchased_at).toLocaleDateString()}</div>
    <div class="actions" id="deal-order-actions-${order.id}"></div>
  `;

  const actions = el.querySelector(`#deal-order-actions-${order.id}`);
  const finishPicker = el.querySelector(".finish-picker");
  const finishLine = el.querySelector(".finish-line");
  const crosscheck = el.querySelector(".finish-crosscheck");

  el.querySelector(".finish-edit-btn").addEventListener("click", () => {
    finishPicker.hidden = !finishPicker.hidden;
  });

  finishPicker.querySelectorAll(".finish-opt").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const newFinish = btn.dataset.finish;
      if (newFinish === order.finish) { finishPicker.hidden = true; return; }
      btn.disabled = true;
      try {
        const updated = await fetchJSON(`/api/market-deal-orders/${order.id}/finish`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ finish: newFinish }),
        });
        order.finish = updated.finish;
        finishLine.innerHTML = `${finishHtml(updated.finish)}${order.lang && order.lang !== "en" ? ` · ${escapeHtml(order.lang.toUpperCase())}` : ""}${order.quantity > 1 ? ` · ×${order.quantity}` : ""} <button type="button" class="finish-edit-btn" title="Wrong finish? Toggle it">✎</button>`;
        finishLine.querySelector(".finish-edit-btn").addEventListener("click", () => { finishPicker.hidden = !finishPicker.hidden; });
        finishPicker.querySelectorAll(".finish-opt").forEach((b) => b.classList.toggle("active", b.dataset.finish === updated.finish));
        finishPicker.hidden = true;

        // Check watchlist for other copies of this card with the corrected finish.
        const printingLabel = FINISH_LABELS[updated.finish] || updated.finish;
        const watchlist = await fetchJSON("/api/watchlist").catch(() => []);
        const matches = watchlist.filter((item) =>
          (item.name || "").toLowerCase() === (order.name || "").toLowerCase() &&
          (item.printing || "") === printingLabel &&
          (item.quantity || 0) > 0
        );
        if (matches.length > 0) {
          const totalQty = matches.reduce((n, item) => n + (item.quantity || 0), 0);
          crosscheck.textContent = `You have ${totalQty} × ${printingLabel} ${order.name} in your inventory — check those too.`;
          crosscheck.hidden = false;
        } else {
          crosscheck.hidden = true;
        }
      } catch (err) {
        alert(err.message || "Failed to update finish.");
        btn.disabled = false;
      }
    });
  });

  if (order.status === "picked_up") {
    const intentToggle = document.createElement("div");
    intentToggle.className = "intent-toggle";

    const sellBtn = document.createElement("button");
    sellBtn.type = "button";
    sellBtn.textContent = "Sell to GOG";
    if (order.intent === "sell_gog") sellBtn.className = "active";

    const holdBtn = document.createElement("button");
    holdBtn.type = "button";
    holdBtn.textContent = "Hold";
    if (order.intent === "hold") holdBtn.className = "active";

    const setIntent = async (intent) => {
      const newIntent = order.intent === intent ? null : intent;
      try {
        const updated = await fetchJSON(`/api/market-deal-orders/${order.id}/intent`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ intent: newIntent }),
        });
        order.intent = updated.intent;
        sellBtn.className = updated.intent === "sell_gog" ? "active" : "";
        holdBtn.className = updated.intent === "hold" ? "active" : "";
        el.className = "card" + (updated.intent === "sell_gog" ? " intent-sell-gog" : updated.intent === "hold" ? " intent-hold" : "");
      } catch (err) {
        alert(err.message || "Failed to update intent.");
      }
    };

    sellBtn.addEventListener("click", () => setIntent("sell_gog"));
    holdBtn.addEventListener("click", () => setIntent("hold"));
    intentToggle.appendChild(sellBtn);
    intentToggle.appendChild(holdBtn);
    actions.appendChild(intentToggle);
  }

  if (order.status === "purchased") {
    const pickupBtn = document.createElement("button");
    pickupBtn.type = "button";
    pickupBtn.textContent = "Confirm picked up";
    pickupBtn.addEventListener("click", async () => {
      pickupBtn.disabled = true;
      try {
        await fetchJSON(`/api/market-deal-orders/${order.id}/picked-up`, { method: "POST" });
        loadDealOrders();
      } catch (err) {
        pickupBtn.disabled = false;
        alert(err.message || "Failed to update.");
      }
    });
    actions.appendChild(pickupBtn);
  }

  if (order.status === "picked_up") {
    const soldBtn = document.createElement("button");
    soldBtn.type = "button";
    soldBtn.textContent = "Confirm sold to GOG";
    soldBtn.addEventListener("click", () => {
      soldBtn.hidden = true;
      const form = document.createElement("div");
      form.className = "sold-refused-form";
      form.innerHTML = `
        <label>How many did GOG refuse? (0 if all accepted)
          <input type="number" class="refused-input" min="0" max="${order.quantity}" step="1" value="0">
        </label>
        <div class="actions">
          <button type="button" class="confirm-sold-btn">Confirm</button>
          <button type="button" class="cancel-sold-btn secondary">Cancel</button>
        </div>
        <p class="refused-note" hidden></p>
      `;
      form.querySelector(".cancel-sold-btn").addEventListener("click", () => {
        form.remove();
        soldBtn.hidden = false;
      });
      form.querySelector(".confirm-sold-btn").addEventListener("click", async () => {
        const refused = Math.min(parseInt(form.querySelector(".refused-input").value) || 0, order.quantity);
        form.querySelector(".confirm-sold-btn").disabled = true;
        try {
          await fetchJSON(`/api/market-deal-orders/${order.id}/sold`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ refused_quantity: refused }),
          });
          if (refused > 0) {
            const note = form.querySelector(".refused-note");
            note.textContent = `${refused} card${refused > 1 ? "s" : ""} refused — remember to add to inventory.`;
            note.hidden = false;
            form.querySelector(".confirm-sold-btn").remove();
            form.querySelector(".cancel-sold-btn").remove();
            setTimeout(() => loadDealOrders(), 3000);
          } else {
            loadDealOrders();
          }
        } catch (err) {
          form.querySelector(".confirm-sold-btn").disabled = false;
          alert(err.message || "Failed to update.");
        }
      });
      actions.insertBefore(form, actions.firstChild);
    });
    actions.appendChild(soldBtn);
  }

  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.className = "secondary";
  cancelBtn.textContent = "Cancel";
  cancelBtn.addEventListener("click", async () => {
    if (!confirm(`Cancel this order for ${order.name}?`)) return;
    cancelBtn.disabled = true;
    try {
      await fetch(`/api/market-deal-orders/${order.id}`, { method: "DELETE" });
      loadDealOrders();
    } catch (err) {
      cancelBtn.disabled = false;
      alert("Failed to cancel.");
    }
  });
  actions.appendChild(cancelBtn);

  return el;
}

async function loadDealOrders() {
  try {
    const orders = await fetchJSON("/api/market-deal-orders");
    const awaiting = orders.filter((o) => o.status === "purchased");
    const ready = orders.filter((o) => o.status === "picked_up");
    const total = awaiting.length + ready.length;

    dealOrdersBadge.textContent = total;
    dealOrdersBadge.hidden = total === 0;

    dealOrdersEmpty.hidden = total > 0;

    dealOrdersAwaitingSection.hidden = awaiting.length === 0;
    dealOrdersAwaitingList.innerHTML = "";
    awaiting.forEach((o) => dealOrdersAwaitingList.appendChild(dealOrderCardEl(o)));

    dealOrdersReadySection.hidden = ready.length === 0;
    dealOrdersReadyList.innerHTML = "";
    ready.forEach((o) => dealOrdersReadyList.appendChild(dealOrderCardEl(o)));
  } catch (err) {
    dealOrdersEmpty.textContent = `Couldn't load deal orders: ${escapeHtml(err.message)}`;
    dealOrdersEmpty.hidden = false;
  }
}

// Load on startup so the badge shows immediately.
loadDealOrders();

async function loadLotPurchases() {
  try {
    const lots = await fetchJSON("/api/lot-purchases");
    lotPurchasesEmpty.hidden = lots.length > 0;
    lotPurchasesTable.hidden = lots.length === 0;
    lotPurchasesBody.innerHTML = "";
    lots.forEach((lot) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${escapeHtml(lot.purchase_date)}</td>
        <td>${escapeHtml(lot.description)}</td>
        <td class="cost">${formatPrice(lot.total_cost)}</td>
        <td>${escapeHtml(lot.notes || "")}</td>
        <td><button class="del-btn" title="Delete" data-id="${lot.id}">✕</button></td>
      `;
      tr.querySelector(".del-btn").addEventListener("click", async () => {
        if (!confirm(`Delete "${lot.description}"?`)) return;
        await fetch(`/api/lot-purchases/${lot.id}`, { method: "DELETE" });
        loadLotPurchases();
      });
      lotPurchasesBody.appendChild(tr);
    });
  } catch (err) {
    lotPurchasesEmpty.textContent = `Couldn't load lot purchases: ${escapeHtml(err.message)}`;
    lotPurchasesEmpty.hidden = false;
  }
}

lotPurchaseForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = lotPurchaseForm.querySelector("button[type=submit]");
  btn.disabled = true;
  try {
    await fetchJSON("/api/lot-purchases", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        purchase_date: document.getElementById("lot-purchase-date").value,
        description: document.getElementById("lot-purchase-desc").value,
        total_cost: parseFloat(document.getElementById("lot-purchase-cost").value),
        notes: document.getElementById("lot-purchase-notes").value || null,
      }),
    });
    lotPurchaseForm.reset();
    loadLotPurchases();
  } catch (err) {
    alert(err.message || "Failed to add lot purchase.");
  } finally {
    btn.disabled = false;
  }
});

// Set lot purchase date input default to today.
const lotDateInput = document.getElementById("lot-purchase-date");
if (lotDateInput) lotDateInput.valueAsDate = new Date();

loadLotPurchases();

// ---- Analytics tab ----
let analyticsLoaded = false;
const analyticsLoadingEl = document.getElementById("analytics-loading");
const analyticsTilesEl = document.getElementById("analytics-tiles");
const analyticsRefreshBtn = document.getElementById("analytics-refresh");

function makeTile(label, value, cls = "") {
  const d = document.createElement("div");
  d.className = "analytics-tile";
  d.innerHTML = `<div class="tile-label">${escapeHtml(label)}</div><div class="tile-value ${cls}">${value}</div>`;
  return d;
}

function renderAnalyticsTiles(orders, lots, watchlist) {
  const sold = orders.filter((o) => o.status === "sold");
  const now = new Date();
  const thisMonth = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  const soldThisMonth = sold.filter((o) => (o.sold_at || "").startsWith(thisMonth));

  const profit = (o) =>
    o.gog_cash != null && o.purchase_price != null
      ? (o.gog_cash - o.purchase_price) * o.quantity
      : 0;

  const totalProfit = sold.reduce((n, o) => n + profit(o), 0);
  const monthProfit = soldThisMonth.reduce((n, o) => n + profit(o), 0);

  const awaiting = orders.filter((o) => o.status === "purchased").length;
  const ready = orders.filter((o) => o.status === "picked_up").length;
  const gogRun = orders.filter((o) => o.status === "picked_up" && o.intent === "sell_gog");
  const gogPayout = gogRun.reduce((n, o) => n + (o.gog_cash || 0) * o.quantity, 0);

  const portfolioValue = watchlist.reduce((n, item) => n + (item.latest_price || 0) * (item.quantity || 1), 0);
  const costBasis = watchlist.reduce((n, item) =>
    item.purchase_price != null ? n + item.purchase_price * (item.quantity || 1) : n, 0);
  const lotSpend = lots.reduce((n, l) => n + (l.total_cost || 0), 0);

  analyticsTilesEl.innerHTML = "";
  const profitClass = totalProfit >= 0 ? "positive" : "negative";
  const monthClass = monthProfit >= 0 ? "positive" : "negative";
  [
    ["All-time profit", formatPrice(totalProfit), profitClass],
    ["This month", formatPrice(monthProfit), monthClass],
    ["Deals sold", sold.length.toString(), "accent"],
    ["Awaiting pickup", awaiting.toString(), awaiting > 0 ? "accent" : ""],
    ["Ready for GOG", ready.toString(), ready > 0 ? "accent" : ""],
    ["GOG run payout", gogPayout > 0 ? formatPrice(gogPayout) : "—", gogPayout > 0 ? "positive" : ""],
    ["Portfolio value", formatPrice(portfolioValue), "accent"],
    ["Cost basis", formatPrice(costBasis), ""],
    ["Lot spend", lotSpend > 0 ? formatPrice(lotSpend) : "—", ""],
  ].forEach(([label, value, cls]) => analyticsTilesEl.appendChild(makeTile(label, value, cls)));
  analyticsTilesEl.hidden = false;
}

function renderGogRun(orders) {
  const section = document.getElementById("analytics-gog-run-section");
  const body = document.getElementById("analytics-gog-run-body");
  const foot = document.getElementById("analytics-gog-run-foot");
  const sub = document.getElementById("analytics-gog-run-sub");
  const gogRun = orders.filter((o) => o.status === "picked_up" && o.intent === "sell_gog");
  section.hidden = gogRun.length === 0;
  if (!gogRun.length) return;
  body.innerHTML = "";
  let totalQty = 0, totalPayout = 0;
  gogRun.forEach((o) => {
    const payout = (o.gog_cash || 0) * o.quantity;
    totalQty += o.quantity;
    totalPayout += payout;
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${escapeHtml(o.name)}</td>
      <td class="muted">${escapeHtml(o.set_name || "")}</td>
      <td>${finishHtml(o.finish)}</td>
      <td>${o.quantity}</td>
      <td>${formatPrice(o.gog_cash)}</td>
      <td class="profit">${formatPrice(payout)}</td>
    `;
    body.appendChild(tr);
  });
  foot.innerHTML = `<tr><td colspan="3"><strong>Total</strong></td><td>${totalQty}</td><td></td><td class="profit">${formatPrice(totalPayout)}</td></tr>`;
  sub.textContent = `· ${gogRun.length} card${gogRun.length !== 1 ? "s" : ""}, ${formatPrice(totalPayout)} expected`;
}

function renderSoldHistory(orders) {
  const sold = orders.filter((o) => o.status === "sold").sort((a, b) => (b.sold_at || "").localeCompare(a.sold_at || ""));
  const table = document.getElementById("analytics-sold-table");
  const body = document.getElementById("analytics-sold-body");
  const foot = document.getElementById("analytics-sold-foot");
  const empty = document.getElementById("analytics-sold-empty");
  empty.hidden = sold.length > 0;
  table.hidden = sold.length === 0;
  if (!sold.length) return;
  body.innerHTML = "";
  let totPaid = 0, totGog = 0, totProfit = 0;
  sold.forEach((o) => {
    const paid = o.purchase_price != null ? o.purchase_price * o.quantity : null;
    const gog = o.gog_cash != null ? o.gog_cash * o.quantity : null;
    const prof = paid != null && gog != null ? gog - paid : null;
    if (paid != null) totPaid += paid;
    if (gog != null) totGog += gog;
    if (prof != null) totProfit += prof;
    const profClass = prof == null ? "" : prof >= 0 ? "profit" : "loss";
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="muted">${o.sold_at ? new Date(o.sold_at).toLocaleDateString() : "—"}</td>
      <td>${escapeHtml(o.name)}</td>
      <td class="muted">${escapeHtml(o.set_name || "")}</td>
      <td>${finishHtml(o.finish)}</td>
      <td>${o.quantity}</td>
      <td>${paid != null ? formatPrice(paid) : "—"}</td>
      <td>${gog != null ? formatPrice(gog) : "—"}</td>
      <td class="${profClass}">${prof != null ? formatPrice(prof) : "—"}</td>
      <td>${o.refused_quantity > 0 ? `<span class="loss">${o.refused_quantity} refused</span>` : '<span class="muted">—</span>'}</td>
    `;
    body.appendChild(tr);
  });
  foot.innerHTML = `<tr>
    <td colspan="5"><strong>Total (${sold.length} deals)</strong></td>
    <td>${formatPrice(totPaid)}</td>
    <td>${formatPrice(totGog)}</td>
    <td class="${totProfit >= 0 ? "profit" : "loss"}">${formatPrice(totProfit)}</td>
    <td></td>
  </tr>`;
}

function renderPortfolio(watchlist) {
  const tiles = document.getElementById("analytics-portfolio-tiles");
  const table = document.getElementById("analytics-portfolio-table");
  const body = document.getElementById("analytics-portfolio-body");
  const empty = document.getElementById("analytics-portfolio-empty");

  const withValue = watchlist.filter((item) => item.latest_price != null);
  empty.hidden = withValue.length > 0;
  tiles.hidden = withValue.length === 0;
  table.hidden = withValue.length === 0;
  if (!withValue.length) return;

  const totalValue = withValue.reduce((n, item) => n + item.latest_price * (item.quantity || 1), 0);
  const totalCost = watchlist.reduce((n, item) =>
    item.purchase_price != null ? n + item.purchase_price * (item.quantity || 1) : n, 0);
  const unrealized = totalValue - totalCost;

  tiles.innerHTML = "";
  [
    ["Tracked cards", watchlist.length.toString(), "accent"],
    ["Market value", formatPrice(totalValue), "accent"],
    ["Cost basis", formatPrice(totalCost), ""],
    ["Unrealized P&L", formatPrice(unrealized), unrealized >= 0 ? "positive" : "negative"],
  ].forEach(([label, value, cls]) => tiles.appendChild(makeTile(label, value, cls)));

  const sorted = [...withValue].sort((a, b) =>
    (b.latest_price * (b.quantity || 1)) - (a.latest_price * (a.quantity || 1))
  ).slice(0, 20);
  body.innerHTML = "";
  sorted.forEach((item) => {
    const val = item.latest_price * (item.quantity || 1);
    const cost = item.purchase_price != null ? item.purchase_price * (item.quantity || 1) : null;
    const unr = cost != null ? val - cost : null;
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${escapeHtml(item.name || "")}</td>
      <td>${escapeHtml(item.printing || "")}</td>
      <td>${item.quantity || 1}</td>
      <td>${cost != null ? formatPrice(cost) : '<span class="muted">—</span>'}</td>
      <td class="accent">${formatPrice(val)}</td>
      <td class="${unr == null ? "muted" : unr >= 0 ? "profit" : "loss"}">${unr != null ? formatPrice(unr) : "—"}</td>
    `;
    body.appendChild(tr);
  });
}

function renderPriceAlerts(alerts) {
  const table = document.getElementById("analytics-alerts-table");
  const body = document.getElementById("analytics-alerts-body");
  const empty = document.getElementById("analytics-alerts-empty");
  empty.hidden = alerts.length > 0;
  table.hidden = alerts.length === 0;
  if (!alerts.length) return;
  body.innerHTML = "";
  alerts.forEach((r) => {
    const pct = r.pct_change != null ? (r.pct_change > 0 ? "+" : "") + r.pct_change.toFixed(1) + "%" : "—";
    const pctClass = r.pct_change == null ? "muted" : r.pct_change >= 0 ? "profit" : "loss";
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="muted">${r.sent_at ? new Date(r.sent_at).toLocaleDateString() : "—"}</td>
      <td>${escapeHtml(r.card_name || "")}</td>
      <td class="muted">${escapeHtml(r.set_name || "")}</td>
      <td>${formatPrice(r.price_before)}</td>
      <td>${formatPrice(r.price_now)}</td>
      <td class="${pctClass}">${pct}</td>
      <td class="muted">${escapeHtml(r.feedback || "—")}</td>
    `;
    body.appendChild(tr);
  });
}

function renderLotsSummary(lots) {
  const tiles = document.getElementById("analytics-lots-tiles");
  const table = document.getElementById("analytics-lots-table");
  const body = document.getElementById("analytics-lots-body");
  const empty = document.getElementById("analytics-lots-empty");
  empty.hidden = lots.length > 0;
  tiles.hidden = lots.length === 0;
  table.hidden = lots.length === 0;
  if (!lots.length) return;
  const totalSpend = lots.reduce((n, l) => n + (l.total_cost || 0), 0);
  tiles.innerHTML = "";
  [
    ["Lots recorded", lots.length.toString(), "accent"],
    ["Total spent", formatPrice(totalSpend), ""],
  ].forEach(([label, value, cls]) => tiles.appendChild(makeTile(label, value, cls)));
  body.innerHTML = "";
  lots.forEach((l) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="muted">${escapeHtml(l.purchase_date)}</td>
      <td>${escapeHtml(l.description)}</td>
      <td>${formatPrice(l.total_cost)}</td>
      <td class="muted">${escapeHtml(l.notes || "")}</td>
    `;
    body.appendChild(tr);
  });
}

async function loadAnalytics() {
  analyticsLoadingEl.hidden = false;
  analyticsTilesEl.hidden = true;
  try {
    const [orders, lots, watchlist, alerts] = await Promise.all([
      fetchJSON("/api/market-deal-orders?include_sold=true"),
      fetchJSON("/api/lot-purchases"),
      fetchJSON("/api/watchlist"),
      fetchJSON("/api/recommendations").catch(() => []),
    ]);
    analyticsLoadingEl.hidden = true;
    analyticsLoaded = true;
    renderAnalyticsTiles(orders, lots, watchlist);
    renderGogRun(orders);
    renderSoldHistory(orders);
    renderPortfolio(watchlist);
    renderPriceAlerts(alerts);
    renderLotsSummary(lots);
  } catch (err) {
    analyticsLoadingEl.textContent = `Couldn't load analytics: ${escapeHtml(err.message)}`;
  }
}

analyticsRefreshBtn.addEventListener("click", loadAnalytics);
