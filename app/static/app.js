/* Test client for the tinglysning wrapper API.
   Lookup goes to /api/lookup or /api/andel/lookup.
   HTTP 409 falls back to /api/search or /api/andel/search.
   A chosen row is loaded from /api/property/{uuid} or /api/andel/{uuid}.
*/
(function () {
  "use strict";

  const MATCH_LABEL = {
    unique: "Entydigt match",
    exact: "Eksakt match",
    best: "Bedste forslag",
    uuid: "Fundet via UUID",
  };

  const STATUS_LABEL = {
    200: "OK",
    404: "Ikke fundet",
    409: "Flere træffere",
    422: "Ugyldigt",
    429: "Begrænset",
    500: "Fejl",
    502: "Upstream-fejl",
  };

  const LOADING = {
    lookup: {
      title: "Henter fra tinglysning.dk",
      body: "ALTCHA-beviset beregnes, og bogen hentes. Det tager typisk et par sekunder.",
    },
    search: {
      title: "Finder matchende adresser",
      body: "Opslaget matchede flere steder. Søger i registret — ALTCHA beregnes igen.",
    },
    detail: {
      title: "Henter den fulde post",
      body: "Tinglysning.dk kræver et nyt ALTCHA-bevis, så det kan tage et par sekunder.",
    },
    dossier: {
      title: "Samler ejendomsdossier",
      body: "Tingbog, Boligsiden og plandata hentes. Et selskab slås op i CVR. Det kan tage et halvt minut.",
    },
    radar: {
      title: "Scanner området",
      body: "Området omsættes til et kortudsnit. Plan, matrikel og de øverste emner beriges fra Boligsiden og Tingbogen. Det kan tage op til et minut.",
    },
  };

  const form = document.querySelector("#lookup-form");
  const queryInput = document.querySelector("#address");
  const rawInput = document.querySelector("#raw");
  const results = document.querySelector("#results");
  const status = document.querySelector("#status");
  const examples = document.querySelector("#examples");
  const lookupView = document.querySelector("#lookup-view");
  const radarView = document.querySelector("#radar-view");
  const radarForm = document.querySelector("#radar-form");
  const radarQuery = document.querySelector("#radar-q");
  const radarExamples = document.querySelector("#radar-examples");
  const tabLookup = document.querySelector("#tab-lookup");
  const tabRadar = document.querySelector("#tab-radar");
  let controller = null;
  let currentView = "lookup";

  function h(tag, props, children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (value == null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = String(value);
      else if (key === "hidden") node.hidden = true;
      else if (key === "disabled") node.disabled = true;
      else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : String(value));
    }
    for (const child of children || []) {
      if (child == null || child === false) continue;
      node.append(child.nodeType ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function appendValue(parent, value) {
    if (value == null || value === "") {
      parent.textContent = "—";
      return;
    }
    if (value.nodeType) parent.append(value);
    else parent.textContent = String(value);
  }

  function currentRegister() {
    const selected = form.querySelector('input[name="register"]:checked');
    if (selected && (selected.value === "andel" || selected.value === "dossier")) return selected.value;
    return "tingbog";
  }

  function selectRegister(register) {
    const input = form.querySelector(`input[name="register"][value="${register}"]`);
    if (input) input.checked = true;
    syncPlaceholder();
    syncExamples();
  }

  function includeRaw() {
    return Boolean(rawInput.checked);
  }

  function lookupPath(register) {
    if (register === "dossier") return "/api/dossier";
    return register === "andel" ? "/api/andel/lookup" : "/api/lookup";
  }

  function searchPath(register) {
    if (register === "dossier") return "/api/search";
    return register === "andel" ? "/api/andel/search" : "/api/search";
  }

  function detailPath(register, uuid) {
    return register === "andel" ? `/api/andel/${uuid}` : `/api/property/${uuid}`;
  }

  function buildUrl(path, params) {
    const url = new URL(path, window.location.origin);
    for (const [key, value] of Object.entries(params || {})) {
      if (value != null && value !== "") url.searchParams.set(key, value);
    }
    return url;
  }

  function registerName(register) {
    if (register === "radar") return "Deal-radar";
    if (register === "dossier") return "Ejendomsdossieret";
    return register === "andel" ? "Andelsboligbogen" : "Tingbogen";
  }

  function syncPlaceholder() {
    queryInput.placeholder = currentRegister() === "andel"
      ? "F.eks. Vesterbrogade 50, 1. tv, 1620 København V"
      : "F.eks. Østre Pennehavevej 21, 2960 Rungsted Kyst";
  }

  function syncExamples() {
    const register = currentRegister();
    for (const button of examples.querySelectorAll("button")) {
      button.classList.toggle("is-active", button.dataset.register === register);
    }
  }

  function remember(query) {
    const next = new URL(window.location.href);
    next.searchParams.set("q", query);
    next.searchParams.set("register", currentRegister());
    if (includeRaw()) next.searchParams.set("raw", "true");
    else next.searchParams.delete("raw");
    window.history.replaceState(null, "", next);
  }

  function restore() {
    const params = new URLSearchParams(window.location.search);
    const register = params.get("register");
    if (register === "andel" || register === "tingbog") selectRegister(register);
    if (params.get("raw") === "true") rawInput.checked = true;
    const query = params.get("q");
    if (query) queryInput.value = query;
    syncPlaceholder();
    syncExamples();
  }

  function setBusy(busy) {
    form.setAttribute("aria-busy", busy ? "true" : "false");
    if (radarForm) radarForm.setAttribute("aria-busy", busy ? "true" : "false");
    results.setAttribute("aria-busy", busy ? "true" : "false");
    for (const control of form.querySelectorAll("input, button")) control.disabled = busy;
    for (const button of examples.querySelectorAll("button")) button.disabled = busy;
    if (radarForm) {
      for (const control of radarForm.querySelectorAll("input, button, select")) control.disabled = busy;
    }
    if (radarExamples) {
      for (const button of radarExamples.querySelectorAll("button")) button.disabled = busy;
    }
  }

  function setView(view) {
    currentView = view === "radar" ? "radar" : "lookup";
    const radar = currentView === "radar";
    lookupView.hidden = radar;
    radarView.hidden = !radar;
    tabLookup.classList.toggle("is-active", !radar);
    tabRadar.classList.toggle("is-active", radar);
    tabLookup.setAttribute("aria-selected", radar ? "false" : "true");
    tabRadar.setAttribute("aria-selected", radar ? "true" : "false");
    results.replaceChildren();
  }

  let announceTimer = 0;

  function announce(text) {
    window.clearTimeout(announceTimer);
    status.textContent = "";
    announceTimer = window.setTimeout(() => {
      status.textContent = text;
    }, 30);
  }

  function show(node, announcement) {
    setBusy(false);
    results.replaceChildren(node);
    announce(announcement);
    const heading = node.querySelector("h2");
    if (!heading) return;
    heading.tabIndex = -1;
    heading.focus();
  }

  function setLoading(kind) {
    const copy = LOADING[kind] || LOADING.lookup;
    results.replaceChildren(h("section", { class: "loading" }, [
      h("h2", { text: copy.title }),
      h("div", { class: "loading-bar", "aria-hidden": "true" }, [h("span")]),
      h("p", { text: copy.body }),
    ]));
    announce(copy.title);
  }

  async function readBody(response) {
    const text = await response.text();
    if (!text) return null;
    try {
      return JSON.parse(text);
    } catch (error) {
      return { detail: text.slice(0, 500), code: "upstream_error" };
    }
  }

  async function send(url, kind) {
    if (controller) controller.abort();
    const current = new AbortController();
    controller = current;
    setBusy(true);
    setLoading(kind);
    const started = performance.now();
    try {
      const response = await fetch(url.toString(), {
        headers: { Accept: "application/json" },
        signal: current.signal,
      });
      const body = await readBody(response);
      if (controller !== current) return null;
      return {
        url: url.toString(),
        status: response.status,
        ok: response.ok,
        ms: performance.now() - started,
        body,
      };
    } catch (error) {
      if (error && error.name === "AbortError") return null;
      if (controller !== current) return null;
      return {
        url: url.toString(),
        status: 0,
        ok: false,
        ms: performance.now() - started,
        body: { detail: "Netværksfejl", code: "network" },
        network: true,
      };
    }
  }

  function formatMoney(money) {
    if (!money || (money.amount == null && !money.text)) return "—";
    if (money.amount == null) return money.text;
    const digits = Number.isInteger(Number(money.amount)) ? 0 : 2;
    const formatted = Number(money.amount).toLocaleString("da-DK", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    return `${formatted} ${money.currency || "DKK"}`;
  }

  function formatDate(value) {
    if (!value) return "—";
    const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value));
    if (!match) return String(value);
    const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
    return new Intl.DateTimeFormat("da-DK", {
      day: "numeric",
      month: "long",
      year: "numeric",
      timeZone: "UTC",
    }).format(date);
  }

  function formatRate(item) {
    const parts = [];
    if (item.interest_rate_percent != null && item.interest_rate_percent !== "") {
      parts.push(`${Number(item.interest_rate_percent).toLocaleString("da-DK", { maximumFractionDigits: 2 })} %`);
    }
    if (item.interest_type) parts.push(item.interest_type);
    return parts.join(" · ") || "—";
  }

  function formatPriority(value) {
    if (value == null || value === "") return "—";
    return String(value);
  }

  function formatDuration(ms) {
    if (ms == null || Number.isNaN(ms)) return "";
    if (ms < 1000) return `${Math.round(ms).toLocaleString("da-DK")} ms`;
    return `${(ms / 1000).toLocaleString("da-DK", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} s`;
  }

  function formatEjerlav(unit) {
    const name = unit.ejerlav_name || "";
    const code = unit.ejerlav_code ? `(${unit.ejerlav_code})` : "";
    return [name, code].filter(Boolean).join(" ") || "—";
  }

  function num(text) {
    return h("span", { class: "num", text: text });
  }

  function lineList(values) {
    const wrap = h("div", { class: "stack-text" });
    for (const value of values) wrap.append(h("div", { text: value || "—" }));
    return wrap;
  }

  function fact(label, value, wide) {
    const dd = h("dd");
    appendValue(dd, value);
    return h("div", { class: wide ? "fact fact-wide" : "fact" }, [
      h("dt", { text: label }),
      dd,
    ]);
  }

  function card(title, body, count) {
    return h("section", { class: "card" }, [
      h("div", { class: "card-head" }, [
        h("h3", { text: title }),
        count ? h("span", { class: "count", text: String(count) }) : null,
      ]),
      body,
    ]);
  }

  function dataTable(headers, rows) {
    return h("div", { class: "table-scroll" }, [
      h("table", {}, [
        h("thead", {}, [
          h("tr", {}, headers.map((label) => h("th", { scope: "col", text: label }))),
        ]),
        h("tbody", {}, rows.map((cells) => h("tr", {}, cells.map((cell, index) => {
          const td = h("td", { "data-label": headers[index] });
          appendValue(td, cell);
          return td;
        })))),
      ]),
    ]);
  }

  function shellQuote(value) {
    return `'${String(value).replaceAll("'", "'\\''")}'`;
  }

  function curlFor(href) {
    const url = new URL(href, window.location.origin);
    const query = url.searchParams.get("q");
    if (query != null) {
      const parts = [
        "curl -sS --get",
        shellQuote(url.origin + url.pathname),
        "--data-urlencode",
        shellQuote(`q=${query}`),
      ];
      const raw = url.searchParams.get("raw");
      if (raw) parts.push("--data-urlencode", shellQuote(`raw=${raw}`));
      return parts.join(" ");
    }
    return `curl -sS ${shellQuote(url.toString())}`;
  }

  async function copyText(text, button) {
    const previous = button.textContent;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.left = "-9999px";
        document.body.append(area);
        area.select();
        document.execCommand("copy");
        area.remove();
      }
      button.textContent = "Kopieret";
    } catch (error) {
      button.textContent = "Kunne ikke kopiere";
    }
    window.setTimeout(() => {
      button.textContent = previous;
    }, 1600);
  }

  function uuidValue(uuid) {
    if (!uuid) return "—";
    return h("span", { class: "uuid-line" }, [
      h("code", { text: uuid }),
      h("button", {
        type: "button",
        class: "text-button",
        text: "Kopiér",
        onclick: (event) => copyText(uuid, event.currentTarget),
      }),
    ]);
  }

  function inspector(outcome, previous) {
    const ok = outcome.status >= 200 && outcome.status < 300;
    const badgeClass = ok ? "badge ok" : outcome.status === 429 ? "badge warn" : "badge bad";
    const label = outcome.status === 0
      ? "Ingen forbindelse"
      : `${outcome.status} ${STATUS_LABEL[outcome.status] || (outcome.status >= 400 ? "Fejl" : "OK")}`.trim();
    const children = [
      h("div", { class: "inspector-top" }, [
        h("span", { class: badgeClass, text: label }),
        h("span", { class: "timing", text: formatDuration(outcome.ms) }),
      ]),
      h("p", { class: "inspector-url" }, [
        h("span", { class: "method", text: "GET" }),
        outcome.url,
      ]),
    ];
    if (previous && previous.status === 409) {
      children.push(h("p", {
        class: "inspector-note",
        text: `Forrige kald returnerede HTTP 409 på ${formatDuration(previous.ms)}. Listen og JSON-fanen er søgningens svar.`,
      }));
    }
    children.push(h("div", { class: "inspector-actions" }, [
      h("button", {
        type: "button",
        class: "ghost",
        text: "Kopiér curl",
        onclick: (event) => copyText(curlFor(outcome.url), event.currentTarget),
      }),
      h("a", {
        class: "ghost",
        href: "/docs",
        target: "_blank",
        rel: "noopener noreferrer",
        text: "Dokumentation",
      }),
    ]));
    return h("section", { class: "inspector", "aria-label": "API-kald" }, children);
  }

  function jsonView(body) {
    const text = JSON.stringify(body, null, 2) ?? "";
    return h("div", { id: "panel-json", role: "tabpanel", class: "json-panel", "aria-labelledby": "tab-json" }, [
      h("div", { class: "json-toolbar" }, [
        h("button", {
          type: "button",
          class: "ghost",
          text: "Kopiér JSON",
          onclick: (event) => copyText(text, event.currentTarget),
        }),
      ]),
      h("pre", { class: "json", text: text }),
    ]);
  }

  function tabs(overview, body) {
    const overviewPanel = h("div", {
      id: "panel-overview",
      role: "tabpanel",
      class: "overview-panel",
      "aria-labelledby": "tab-overview",
    }, [overview]);
    const jsonPanel = jsonView(body);
    jsonPanel.hidden = true;
    const overviewTab = h("button", {
      type: "button",
      role: "tab",
      id: "tab-overview",
      "aria-selected": "true",
      "aria-controls": "panel-overview",
      text: "Oversigt",
    });
    const jsonTab = h("button", {
      type: "button",
      role: "tab",
      id: "tab-json",
      "aria-selected": "false",
      "aria-controls": "panel-json",
      tabindex: "-1",
      text: "JSON",
    });

    function select(which) {
      const showJson = which === "json";
      overviewTab.setAttribute("aria-selected", showJson ? "false" : "true");
      jsonTab.setAttribute("aria-selected", showJson ? "true" : "false");
      overviewTab.tabIndex = showJson ? -1 : 0;
      jsonTab.tabIndex = showJson ? 0 : -1;
      overviewPanel.hidden = showJson;
      jsonPanel.hidden = !showJson;
    }

    overviewTab.addEventListener("click", () => select("overview"));
    jsonTab.addEventListener("click", () => select("json"));
    const list = h("div", { class: "tabs", role: "tablist", "aria-label": "Visning" }, [overviewTab, jsonTab]);
    list.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
      const selected = overviewTab.getAttribute("aria-selected") === "true" ? overviewTab : jsonTab;
      if (event.target !== selected) return;
      event.preventDefault();
      const next = selected === overviewTab ? jsonTab : overviewTab;
      select(next === jsonTab ? "json" : "overview");
      next.focus();
    });
    return h("div", { class: "view" }, [list, overviewPanel, jsonPanel]);
  }

  function shell(outcome, heading, overview, previous) {
    return h("article", { class: "result" }, [
      heading,
      inspector(outcome, previous),
      tabs(overview, outcome.body),
    ]);
  }

  function creditorNode(names) {
    if (!names || !names.length) return "—";
    return lineList(names);
  }

  function easementTitle(item) {
    const title = item.title || item.text || "Servitut";
    if (item.text && item.text !== title) {
      return h("div", {}, [
        h("div", { text: title }),
        h("div", { class: "sub", text: item.text }),
      ]);
    }
    return title;
  }

  function propertyCard(record) {
    const units = record.cadastral_units || [];
    return card("Ejendom", h("div", { class: "facts" }, [
      fact("Adresse", record.address, true),
      fact("Matrikel", units.length ? lineList(units.map((unit) => unit.matrikelnummer || "—")) : "—"),
      fact("Ejerlav", units.length ? lineList(units.map(formatEjerlav)) : "—"),
      fact("Ejendomsnummer", record.ejendomsnummer),
      fact("Kommune", record.municipality),
      fact("Type", record.property_type),
      record.bfe_nummer ? fact("BFE", record.bfe_nummer) : null,
      record.area_m2 != null ? fact("Areal", `${Number(record.area_m2).toLocaleString("da-DK")} m²`) : null,
      fact("UUID", uuidValue(record.uuid), true),
    ]));
  }

  function shareCard(record) {
    return card("Andel", h("div", { class: "facts" }, [
      fact("Adresse", record.address, true),
      fact("Kommunekode", record.municipality_code),
      fact("Vejkode", record.street_code),
      fact("UUID", uuidValue(record.uuid), true),
    ]));
  }

  function ownersCard(owners) {
    const rows = owners || [];
    if (!rows.length) return card("Ejere", h("p", { class: "empty", text: "Ingen ejere i udtrækket." }));
    const showDate = rows.some((row) => row.acquisition_date);
    const showPrice = rows.some((row) => row.purchase_price && (row.purchase_price.amount != null || row.purchase_price.text));
    const headers = ["Navn", "Andel"];
    if (showDate) headers.push("Adkomstdato");
    if (showPrice) headers.push("Købesum");
    const tableRows = rows.map((row) => {
      const cells = [row.name || "—", row.share || "—"];
      if (showDate) cells.push(formatDate(row.acquisition_date));
      if (showPrice) cells.push(num(formatMoney(row.purchase_price)));
      return cells;
    });
    return card("Ejere", dataTable(headers, tableRows), rows.length);
  }

  function valuationCard(valuation) {
    if (!valuation) {
      return card("Offentlig vurdering", h("p", { class: "empty", text: "Ingen offentlig vurdering i udtrækket." }));
    }
    return card("Offentlig vurdering", h("div", { class: "stats" }, [
      h("div", { class: "stat" }, [h("span", { text: "Ejendomsværdi" }), h("strong", { text: formatMoney(valuation.property_value) })]),
      h("div", { class: "stat" }, [h("span", { text: "Grundværdi" }), h("strong", { text: formatMoney(valuation.land_value) })]),
      h("div", { class: "stat" }, [h("span", { text: "Vurderingsdato" }), h("strong", { text: formatDate(valuation.valuation_date) })]),
    ]));
  }

  function mortgagesCard(mortgages) {
    const rows = mortgages || [];
    if (!rows.length) return card("Hæftelser", h("p", { class: "empty", text: "Ingen hæftelser." }));
    const tableRows = rows.map((row) => [
      row.type || "—",
      num(formatMoney(row.principal)),
      creditorNode(row.creditors),
      formatRate(row),
      num(formatDate(row.date)),
      num(formatPriority(row.priority)),
    ]);
    return card("Hæftelser", dataTable(["Type", "Hovedstol", "Kreditor", "Rente", "Dato", "Prioritet"], tableRows), rows.length);
  }

  function easementsCard(easements) {
    const rows = easements || [];
    if (!rows.length) return card("Servitutter", h("p", { class: "empty", text: "Ingen servitutter." }));
    const tableRows = rows.map((row) => [
      easementTitle(row),
      num(formatDate(row.date)),
      num(formatPriority(row.priority)),
    ]);
    return card("Servitutter", dataTable(["Titel", "Dato", "Prioritet"], tableRows), rows.length);
  }

  function partyLines(notice) {
    const lines = [];
    for (const name of notice.disposers || []) lines.push(`Disponent: ${name}`);
    for (const name of notice.debtors || []) lines.push(`Debitor: ${name}`);
    return lines.length ? lineList(lines) : null;
  }

  function noticesCard(notices) {
    const rows = notices || [];
    if (!rows.length) return null;
    const showParties = rows.some((row) => (row.disposers && row.disposers.length) || (row.debtors && row.debtors.length));
    const headers = ["Type", "Dato", "Prioritet", "Tekst"];
    if (showParties) headers.push("Parter");
    const tableRows = rows.map((row) => {
      const cells = [
        row.type || "—",
        num(formatDate(row.decision_date)),
        num(formatPriority(row.priority)),
        row.additional_text || "—",
      ];
      if (showParties) cells.push(partyLines(row) || "—");
      return cells;
    });
    return card("Meddelelser", dataTable(headers, tableRows), rows.length);
  }

  function matchButton(item, register) {
    const chosen = item.register || register || currentRegister();
    const action = item.uuid ? "Vis detaljer" : "Slå op";
    return h("button", {
      type: "button",
      class: "match",
      onclick: () => {
        if (item.uuid) runDetail(item.uuid, chosen);
        else runLookup(item.address, chosen);
      },
    }, [
      h("span", { class: "match-copy" }, [
        h("span", { class: "match-address", text: item.address || item.uuid || "Ukendt adresse" }),
        item.uuid ? h("span", { class: "match-meta", text: item.uuid }) : null,
      ]),
      h("span", { class: "match-go", text: action }),
    ]);
  }

  function addressCount(count) {
    return count === 1 ? "1 adresse" : `${count.toLocaleString("da-DK")} adresser`;
  }

  function matchList(items, register) {
    const wrap = h("div", {});
    const count = h("p", { class: "count-line" });
    const list = h("div", { class: "matches" });
    const filter = items.length > 8
      ? h("input", { class: "filter", type: "search", placeholder: "Filtrér adresser", "aria-label": "Filtrér adresser" })
      : null;

    function draw() {
      const query = filter ? filter.value.trim().toLocaleLowerCase("da-DK") : "";
      const shown = query
        ? items.filter((item) => (item.address || "").toLocaleLowerCase("da-DK").includes(query))
        : items.slice();
      count.textContent = addressCount(shown.length);
      list.replaceChildren(...(shown.length
        ? shown.map((item) => matchButton(item, register))
        : [h("p", { class: "empty", text: "Ingen adresser matcher filteret." })]));
    }

    if (filter) filter.addEventListener("input", draw);
    draw();
    wrap.append(...(filter ? [filter, count, list] : [count, list]));
    return wrap;
  }

  function detailText(body) {
    if (!body || body.detail == null) return "";
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) {
      return body.detail.map((item) => (item && (item.msg || item.message)) || "").filter(Boolean).join(" ");
    }
    return "";
  }

  function errorCopy(outcome, register) {
    const book = registerName(register);
    if (outcome.network || outcome.status === 0) {
      return {
        title: "Ingen forbindelse til API'et",
        body: "Siden kunne ikke kalde serveren. Tjek at den kører, og prøv igen.",
      };
    }
    if (outcome.status === 404 || (outcome.body && outcome.body.code === "not_found")) {
      return {
        title: "Ingen resultater",
        body: register === "radar"
          ? "Området kunne ikke omsættes til et kortudsnit. Prøv et postnummer, et vejnavn eller et WGS84-udsnit."
          : register === "dossier"
          ? "Adressen blev hverken fundet i Tingbogen eller hos Boligsiden."
          : `Vi fandt ikke noget i ${book} for den søgning. Tjek stavning, etage og side, eller prøv et af eksemplerne.`,
      };
    }
    if (outcome.status === 429 || (outcome.body && outcome.body.code === "rate_limited")) {
      return {
        title: "For mange opslag",
        body: `Tinglysning.dk har midlertidigt begrænset antallet af opslag i ${book}. Vent et øjeblik, og prøv igen.`,
      };
    }
    if (outcome.status === 422) {
      return {
        title: "Ugyldig forespørgsel",
        body: register === "radar"
          ? "Angiv et område eller et gyldigt kortudsnit inden for Danmark og højst 4 km²."
          : "Adressen mangler, eller UUID'et har ikke det rigtige format.",
      };
    }
    if (
      outcome.status === 502
      || (outcome.body && (outcome.body.code === "upstream_error" || outcome.body.code === "altcha_error"))
    ) {
      return {
      title: "Tinglysning.dk svarede ikke",
      body: `Opslaget i ${book} kunne ikke gennemføres. Det kan skyldes en timeout, en ALTCHA-fejl eller et uventet svar fra tinglysning.dk. Prøv igen om et øjeblik.`,
      };
    }
    return {
      title: "Noget gik galt",
      body: "Opslaget kunne ikke vises. Se JSON-fanen for det præcise svar.",
    };
  }

  function renderError(outcome, extra) {
    const register = (extra && extra.register) || currentRegister();
    const copy = errorCopy(outcome, register);
    const heading = h("div", { class: "title-block" }, [h("h2", { text: copy.title })]);
    const message = h("div", { class: "error" }, [h("p", { text: copy.body })]);
    const detail = detailText(outcome.body);
    const code = outcome.body && outcome.body.code;
    if (detail) message.append(h("p", { class: "error-detail", text: detail }));
    if (code) message.append(h("p", { class: "error-code" }, [h("code", { text: code })]));
    const overview = h("div", { class: "overview" }, [message]);
    const candidates = extra && extra.candidates;
    if (candidates && candidates.length) {
      overview.append(card(
        "Adresser fra opslaget",
        h("div", { class: "matches" }, candidates.map((item) => matchButton(item, register))),
      ));
    }
    show(shell(outcome, heading, overview, extra && extra.previous), copy.title);
  }

  function isShare(record) {
    return record.register === "andelsboligbog";
  }

  function extractRecord(body) {
    if (!body || typeof body !== "object") return null;
    if (body.property && typeof body.property === "object") return { record: body.property, meta: body };
    if (body.share && typeof body.share === "object") return { record: body.share, meta: body };
    if (body.uuid && (body.register === "tingbog" || body.register === "andelsboligbog")) {
      return { record: body, meta: null };
    }
    return null;
  }

  function hitCard(title, hits, register) {
    return card(title, h("div", { class: "matches" }, hits.map((hit) => matchButton({
      address: hit.address || hit.uuid,
      uuid: hit.uuid,
      register,
    }, register))));
  }

  function alternativesCard(alternatives, register) {
    return h("section", { class: "card" }, [
      h("div", { class: "card-head" }, [h("h3", { text: "Andre adresseforslag" })]),
      h("div", { class: "examples" }, alternatives.map((item) => h("button", {
        type: "button",
        class: "example",
        onclick: () => runLookup(item.text, register),
      }, [
        h("span", { class: "example-address", text: item.text || "" }),
      ]))),
    ]);
  }

  function renderRecord(outcome) {
    const extracted = extractRecord(outcome.body);
    if (!extracted) {
      renderError(outcome);
      return;
    }
    const record = extracted.record;
    const meta = extracted.meta;
    const register = isShare(record) ? "andel" : "tingbog";
    const bits = [];
    if (meta && meta.match_type === "best") {
      bits.push("Flere adresser matchede. Den fulde post er det første forslag.");
    }
    if (meta && meta.matched_address && meta.query && meta.matched_address !== meta.query) {
      bits.push(`Søgt som „${meta.query}“.`);
    }
    const heading = h("div", { class: "title-block" }, [
      h("div", { class: "result-title" }, [
        h("h2", { text: record.address || "Post uden adresse" }),
        meta && meta.match_type ? h("span", { class: "pill", text: MATCH_LABEL[meta.match_type] || meta.match_type }) : null,
      ]),
      bits.length ? h("p", { class: "note", text: bits.join(" ") }) : null,
    ]);
    const cards = h("div", { class: "overview" });
    if (isShare(record)) {
      cards.append(shareCard(record), mortgagesCard(record.mortgages));
      const notices = noticesCard(record.notices);
      if (notices) cards.append(notices);
    } else {
      cards.append(
        propertyCard(record),
        ownersCard(record.owners),
        valuationCard(record.valuation),
        mortgagesCard(record.mortgages),
        easementsCard(record.easements),
      );
    }
    if (meta) {
      if ((meta.other_properties || []).length) cards.append(hitCard("Andre ejendomme på adressen", meta.other_properties, "tingbog"));
      if ((meta.other_shares || []).length) cards.append(hitCard("Andre andele på adressen", meta.other_shares, "andel"));
      if ((meta.alternatives || []).length) cards.append(alternativesCard(meta.alternatives, register));
    }
    show(shell(outcome, heading, cards, null), record.address || "Opslag hentet");
  }

  function resultItems(body) {
    return (body.results || []).filter((hit) => hit && hit.uuid).map((hit) => ({
      address: hit.address || hit.uuid,
      uuid: hit.uuid,
      register: hit.register === "andelsboligbog" ? "andel" : "tingbog",
    }));
  }

  function uniqueCandidates(lists) {
    const seen = new Set();
    const items = [];
    for (const list of lists) {
      for (const candidate of list || []) {
        const text = candidate && candidate.text;
        if (!text || seen.has(text)) continue;
        seen.add(text);
        items.push({ address: text, uuid: null });
      }
    }
    return items;
  }

  function matchIntro(body, usingCandidates) {
    const parts = [
      "Opslaget returnerede HTTP 409, fordi adressen dækker flere steder. Listen er hentet fra søgningen.",
    ];
    if (usingCandidates) {
      parts.push("Registret returnerede ingen poster for hele gaden. Vælg en konkret adresse for at slå den op.");
    } else if (body && body.resolved_address) {
      parts.push(`Søgt som ${body.resolved_address}.`);
    }
    return parts.join(" ");
  }

  function renderMatches(outcome, lookupOutcome, register) {
    if (!outcome.ok) {
      renderError(outcome, {
        register,
        previous: lookupOutcome,
        candidates: uniqueCandidates([lookupOutcome.body && lookupOutcome.body.candidates]),
      });
      return;
    }
    const fromResults = resultItems(outcome.body || {});
    const usingCandidates = fromResults.length === 0;
    const items = usingCandidates
      ? uniqueCandidates([outcome.body && outcome.body.candidates, lookupOutcome.body && lookupOutcome.body.candidates])
      : fromResults;
    const heading = h("div", { class: "title-block" }, [
      h("h2", { text: "Flere mulige adresser" }),
      h("p", { class: "note", text: matchIntro(outcome.body, usingCandidates) }),
    ]);
    const overview = items.length
      ? matchList(items, register)
      : card("Resultat", h("p", { class: "empty", text: "Ingen poster i registret for den søgning." }));
    show(shell(outcome, heading, overview, lookupOutcome), "Flere mulige adresser");
  }

  function sourcedDisplay(sourced) {
    if (!sourced || sourced.missing || sourced.value == null || sourced.value === "") {
      return sourced && sourced.missing_reason ? `Ikke i kilden. ${sourced.missing_reason}` : "Ikke i kilden";
    }
    const value = sourced.value;
    if (Array.isArray(value)) return value.length ? value.map(String).join(", ") : "Ingen";
    if (typeof value === "boolean") return value ? "Ja" : "Nej";
    if (value && typeof value === "object") {
      if (value.label) return value.code != null && value.code !== "" ? `${value.label} (${value.code})` : String(value.label);
      return JSON.stringify(value);
    }
    return String(value);
  }

  function sourceLine(sourced) {
    if (!sourced) return null;
    const bits = [sourced.source, sourced.retrieved_at, sourced.confidence].filter(Boolean);
    return h("p", { class: "source-line", text: bits.join(" · ") });
  }

  function renderOwner(owner) {
    const block = h("div", { class: "owner-block" }, [
      h("div", { class: "facts" }, [
        fact("Navn", sourcedDisplay(owner.name)),
        fact("Andel", sourcedDisplay(owner.share)),
      ]),
      sourceLine(owner.name),
    ]);
    if (owner.kind === "private_person") {
      block.append(h("p", { class: "note", text: owner.cvr_detail || "CVR er ikke slået op." }));
      return block;
    }
    if (owner.cvr_status !== "ok" || !owner.cvr) {
      block.append(h("p", { class: "note", text: owner.cvr_detail || "CVR blev ikke hentet." }));
      if (owner.cvr_candidates && owner.cvr_candidates.length) {
        block.append(h("p", { text: "Flere selskaber har samme navn:" }));
        block.append(h("ul", {}, owner.cvr_candidates.map((item) => h("li", { text: `${item.name} · CVR ${item.cvr_nummer || "ikke i kilden"}` }))));
      }
      return block;
    }
    const card = owner.cvr;
    block.append(h("div", { class: "facts" }, [
      fact("CVR", sourcedDisplay(card.cvr_nummer)),
      fact("Status", sourcedDisplay(card.status)),
      fact("Adresse", sourcedDisplay(card.address), true),
      fact("Branche", sourcedDisplay(card.industry), true),
      fact("Reklamebeskyttet", sourcedDisplay(card.advertising_protected)),
    ]));
    block.append(sourceLine(card.cvr_nummer));
    const participants = card.participants || [];
    block.append(h("h4", { text: "Deltagere i CVR" }));
    block.append(participants.length
      ? h("ul", {}, participants.map((item) => h("li", { text: `${item.name} · ${item.kind === "company" ? "selskab" : "person"}` })))
      : h("p", { class: "empty", text: card.participants_note || "Ingen deltagere i svaret." }));
    if (card.participants_note && participants.length) block.append(h("p", { class: "source-line", text: card.participants_note }));
    const others = card.other_companies || [];
    block.append(h("h4", { text: "Andre virksomheder i CVR" }));
    block.append(others.length
      ? h("ul", {}, others.map((item) => h("li", { text: `${item.name}${item.cvr_nummer ? ` · CVR ${item.cvr_nummer}` : ""} · ${item.relation}` })))
      : h("p", { class: "empty", text: "Ingen andre virksomheder i svaret." }));
    block.append(h("p", { class: "source-line", text: card.other_companies_note || "" }));
    return block;
  }

  function ownerInfoCard(owners) {
    const body = h("div", {});
    if (!owners.length) body.append(h("p", { class: "empty", text: "Ingen ejere i tingbogen for dette opslag." }));
    for (const owner of owners) body.append(renderOwner(owner));
    body.append(h("p", { class: "source-line", text: "Opslag på sociale medier indgår ikke." }));
    return card("Ejer", body, owners.length || null);
  }

  function signalValue(signal) {
    const value = signal.value;
    if (value == null) return "";
    if (signal.id === "encumbrance_cover" && value.ratio != null) {
      return `Forhold ${Number(value.ratio).toLocaleString("da-DK", { maximumFractionDigits: 4 })}`;
    }
    if (signal.id === "sale_versus_valuation" && value.ratio != null) {
      return `Forhold ${Number(value.ratio).toLocaleString("da-DK", { maximumFractionDigits: 4 })}`;
    }
    if (signal.id === "floor_area_gap" && value.difference_m2 != null) {
      return `Forskel ${Number(value.difference_m2).toLocaleString("da-DK")} m²`;
    }
    if (signal.id === "register_identity") return value.result === "match" ? "Ens" : value.result === "mismatch" ? "Forskellig" : "Ikke i kilden";
    if (signal.id === "easement_text") return Array.isArray(value) && value.length ? value.join("; ") : "Ingen titel matchede.";
    if (value && value.residual_floor_m2 != null) return `Rest ${Number(value.residual_floor_m2).toLocaleString("da-DK")} m²`;
    if (value && value.potential != null) return value.potential ? "Skønnet er positivt" : "Skønnet er ikke positivt";
    return typeof value === "string" ? value : "";
  }

  function signalsCard(signals) {
    const wrap = h("div", {});
    if (!signals.length) wrap.append(h("p", { class: "empty", text: "Ingen krydsfelter." }));
    for (const signal of signals) {
      const shown = signalValue(signal);
      wrap.append(h("div", { class: "signal" }, [
        h("h4", { text: signal.title || signal.id }),
        h("p", { text: signal.summary || "" }),
        shown ? h("p", { class: "signal-value", text: shown }) : null,
        h("p", { class: "source-line", text: `Sikkerhed: ${signal.confidence || "ikke i kilden"}` }),
      ]));
    }
    return card("Registerkryds", wrap);
  }

  function salesCard(sales) {
    const response = sales.response || {};
    const latest = response.latest_sale;
    return card("Salg", h("div", { class: "facts" }, [
      fact("Seneste pris", latest ? `${Number(latest.price_dkk).toLocaleString("da-DK")} kr.` : "Ikke i kilden"),
      fact("Dato", latest ? formatDate(latest.date) : "Ikke i kilden"),
      fact("Boligareal", response.address && response.address.living_area_m2 != null ? `${response.address.living_area_m2} m²` : "Ikke i kilden"),
      fact("BFE", sourcedDisplay(sales.bfe_numbers)),
      fact("Ejendomsnummer", sourcedDisplay(sales.property_number)),
      fact("Koordinat", sourcedDisplay(sales.coordinates), true),
    ]));
  }

  function planningCard(planning) {
    const areas = planning.plan_areas || [];
    const body = h("div", {});
    body.append(h("p", { text: planning.detail || (planning.status === "ok" ? "Plandata svarede." : planning.status) }));
    if (areas.length) {
      body.append(h("ul", {}, areas.slice(0, 8).map((area) => h("li", {
        text: `${area.kind}: ${sourcedDisplay(area.name)}`,
      }))));
    }
    return card("Plan", body);
  }

  function cadastreCard(cadastre) {
    const prop = cadastre.property;
    if (!prop) {
      return card("Matrikel og BBR", h("p", { text: cadastre.detail || "Ingen matrikel er knyttet til adressen." }));
    }
    return card("Matrikel og BBR", h("div", { class: "facts" }, [
      fact("BFE", sourcedDisplay(prop.bfe_nummer)),
      fact("Grundareal", sourcedDisplay(prop.plot_area_m2)),
      fact("Etageareal", sourcedDisplay(prop.existing_floor_area_m2)),
      fact("Zone", sourcedDisplay(prop.zone)),
    ]));
  }

  function renderDossier(outcome) {
    const body = outcome.body || {};
    const heading = h("div", { class: "title-block" }, [
      h("h2", { text: body.address || "Ejendomsdossier" }),
      h("p", { class: "note", text: body.disclaimer || "" }),
    ]);
    const cards = h("div", { class: "overview" });
    cards.append(ownerInfoCard(body.owners || []));
    cards.append(signalsCard(body.signals || []));
    if (body.sales && body.sales.response) cards.append(salesCard(body.sales));
    if (body.planning) cards.append(planningCard(body.planning));
    if (body.cadastre) cards.append(cadastreCard(body.cadastre));
    const record = body.tingbog && body.tingbog.property;
    if (record) {
      cards.append(
        propertyCard(record),
        valuationCard(record.valuation),
        mortgagesCard(record.mortgages),
        easementsCard(record.easements),
      );
    } else if (body.tingbog && body.tingbog.detail) {
      cards.append(card("Tingbog", h("p", { text: body.tingbog.detail })));
    }
    show(shell(outcome, heading, cards, null), body.address || "Ejendomsdossier");
  }

  async function runLookup(rawQuery, register) {
    const query = String(rawQuery || "").trim();
    if (!query) {
      queryInput.focus();
      return;
    }
    if (register) selectRegister(register);
    queryInput.value = query;
    const chosen = currentRegister();
    remember(query);
    const outcome = await send(buildUrl(lookupPath(chosen), {
      q: query,
      raw: includeRaw() ? "true" : null,
    }), chosen === "dossier" ? "dossier" : "lookup");
    if (!outcome) return;
    if (outcome.status === 409) {
      const searchOutcome = await send(buildUrl(searchPath(chosen), { q: query }), "search");
      if (!searchOutcome) return;
      renderMatches(searchOutcome, outcome, chosen);
      return;
    }
    if (!outcome.ok) {
      renderError(outcome, { register: chosen });
      return;
    }
    if (chosen === "dossier") {
      renderDossier(outcome);
      return;
    }
    renderRecord(outcome);
  }

  async function runDetail(uuid, register) {
    const chosen = register || currentRegister();
    selectRegister(chosen);
    const outcome = await send(buildUrl(detailPath(chosen, uuid), {
      raw: includeRaw() ? "true" : null,
    }), "detail");
    if (!outcome) return;
    if (!outcome.ok) {
      renderError(outcome, { register: chosen });
      return;
    }
    renderRecord(outcome);
  }

  function formatScore(value) {
    if (value == null) return "—";
    return String(value);
  }

  function radarSourceLine(item) {
    const names = {
      plandata: "Plandata",
      datafordeler_matrikel: "Matriklen",
      datafordeler_bbr: "BBR",
      deal_discovery: "Ejendomsfund",
      tingbog: "Tingbogen",
      boligsiden: "Boligsiden",
    };
    const name = names[item.id] || item.id;
    if (item.status === "credentials_required") {
      return `${name} kræver DATAFORDELER_API_KEY og er ikke slået op. Der er ikke indsat eksempel-ejendomme.`;
    }
    if (item.id === "plandata" && item.status === "error") {
      return "Plandata kunne ikke hentes. Der er ikke indsat eksempelplaner.";
    }
    return `${name}: ${item.detail || item.status}`;
  }

  function dealTitle(deal) {
    if (deal.address && !deal.address.missing && deal.address.value) return deal.address.value;
    if (deal.matrikelnummer && deal.matrikelnummer.value) return `Matr. ${deal.matrikelnummer.value}`;
    return deal.id;
  }

  function renderRadar(outcome) {
    const body = outcome.body || {};
    if (!outcome.ok) {
      renderError(outcome, { register: "radar" });
      return;
    }
    const area = body.area || {};
    const heading = h("div", { class: "title-block" }, [
      h("h2", { text: area.label || "Deal-radar" }),
      h("p", { class: "note", text: body.disclaimer || "" }),
    ]);
    const overview = h("div", { class: "overview" });
    overview.append(card("Scan", h("div", { class: "facts" }, [
      fact("Område", area.label || "—"),
      fact("Kilde", area.source || "—", true),
      fact("Areal", area.area_m2 != null ? `${Number(area.area_m2).toLocaleString("da-DK")} m²` : "—"),
      fact("Afkortet", area.clipped ? "Ja, udsnittet er holdt under 4 km²" : "Nej"),
      fact("Fundet", body.discovered != null ? String(body.discovered) : "—"),
      fact("Beriget", body.enriched != null ? String(body.enriched) : "—"),
    ])));
    if (area.note) overview.append(h("p", { class: "note", text: area.note }));
    const sources = body.sources || [];
    const problems = sources.filter((item) => item.status && item.status !== "ok" && item.status !== "not_called" && item.status !== "not_applicable" && item.status !== "not_collected");
    if (problems.length) {
      overview.append(card("Datagrundlag", h("ul", {}, problems.map((item) => h("li", {
        text: radarSourceLine(item),
      })))));
    }
    const deals = body.deals || [];
    if (!deals.length) {
      overview.append(card("Rangliste", h("p", { class: "empty", text: "Ingen ejendomsemner i dette udsnit. Planområder kan stadig være hentet. Uden matrikelnøgle opfindes der ingen handler." })));
    } else {
      const list = h("div", { class: "deal-list" });
      for (const deal of deals) list.append(renderDeal(deal));
      overview.append(card("Rangliste", list, deals.length));
    }
    overview.append(h("p", { class: "source-line", text: "Opslag på sociale medier indgår ikke." }));
    show(shell(outcome, heading, overview, null), area.label || "Deal-radar");
  }

  function renderDeal(deal) {
    const score = deal.deal_score || {};
    const title = dealTitle(deal);
    const tags = h("div", { class: "badge-row" }, [
      ...(deal.tags || []).map((tag) => h("span", { class: "tag", text: tag })),
      ...(deal.risks || []).map((tag) => h("span", { class: "risk", text: tag })),
    ]);
    const facts = h("div", { class: "facts" }, [
      fact("Deal Score", score.value == null ? "Ikke beregnet" : `${score.value} / 100`),
      fact("Dækning", score.completeness != null ? `${Math.round(score.completeness * 100)} %` : "—"),
      fact("Sikkerhed", score.confidence || "—"),
      fact("Grundareal", sourcedDisplay(deal.plot_area_m2)),
      fact("Seneste handel", deal.latest_sale_dkk && !deal.latest_sale_dkk.missing ? `${Number(deal.latest_sale_dkk.value).toLocaleString("da-DK")} kr.` : sourcedDisplay(deal.latest_sale_dkk)),
      fact("m²-pris", sourcedDisplay(deal.price_per_sqm)),
      fact("Nabolag m²", sourcedDisplay(deal.neighbourhood_m2_price)),
      fact("Tinglyst gæld", deal.mortgage_principal_dkk && !deal.mortgage_principal_dkk.missing ? `${Number(deal.mortgage_principal_dkk.value).toLocaleString("da-DK")} kr.` : sourcedDisplay(deal.mortgage_principal_dkk)),
      fact("Ejer", sourcedDisplay(deal.owner_name), true),
    ]);
    const breakdown = h("div", { class: "score-break" });
    for (const signal of deal.signals || []) {
      const width = signal.score == null ? 0 : Math.max(0, Math.min(100, Number(signal.score)));
      breakdown.append(h("div", {}, [
        h("span", { text: signal.title || signal.id }),
        h("div", { class: "meter", "aria-hidden": "true" }, [h("span", { style: `width:${width}%` })]),
        h("span", { class: "num", text: signal.score == null ? "—" : String(Math.round(signal.score)) }),
      ]));
      if (signal.missing_reason) breakdown.append(h("p", { class: "source-line", text: signal.missing_reason }));
    }
    const actions = h("div", { class: "inspector-actions" });
    if (deal.dossier_query) {
      actions.append(h("button", {
        type: "button",
        class: "submit",
        text: "Åbn ejendomsdossier",
        onclick: () => {
          setView("lookup");
          runLookup(deal.dossier_query, "dossier");
        },
      }));
    } else {
      actions.append(h("p", { class: "note", text: "Der er ikke knyttet en adresse til parcellen, så dossieret kan ikke åbnes herfra." }));
    }
    return h("article", { class: "deal-card" }, [
      h("div", { class: "deal-score" }, [
        h("strong", { text: formatScore(score.value) }),
        h("span", { text: `#${deal.rank || ""}` }),
      ]),
      h("div", {}, [
        h("h3", { text: title }),
        tags,
        facts,
        sourceLine(deal.address),
        breakdown,
        deal.company ? h("p", { class: "note", text: `CVR ${deal.company.cvr_nummer || "ikke i kilden"} · ${deal.company.status || ""} · ${deal.company.industry || ""}`.trim() }) : null,
        actions,
      ]),
    ]);
  }

  async function runRadar(query) {
    const q = String(query || radarQuery.value || "").trim();
    const west = document.querySelector("#radar-west").value;
    const south = document.querySelector("#radar-south").value;
    const east = document.querySelector("#radar-east").value;
    const north = document.querySelector("#radar-north").value;
    const hasBox = west && south && east && north;
    if (!q && !hasBox) {
      radarQuery.focus();
      return;
    }
    if (q) radarQuery.value = q;
    setView("radar");
    const outcome = await send(buildUrl("/api/radar/scan", {
      q: q || null,
      west: west || null,
      south: south || null,
      east: east || null,
      north: north || null,
      strategy: document.querySelector("#radar-strategy").value,
      limit: document.querySelector("#radar-limit").value,
      enrich_top: document.querySelector("#radar-enrich").value,
    }), "radar");
    if (!outcome) return;
    renderRadar(outcome);
  }

  function init() {
    restore();
    const params = new URLSearchParams(window.location.search);
    if (params.get("view") === "radar") setView("radar");
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      runLookup(queryInput.value);
    });
    form.addEventListener("change", (event) => {
      if (event.target && event.target.name === "register") {
        syncPlaceholder();
        syncExamples();
      }
    });
    examples.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-query]");
      if (!button) return;
      runLookup(button.dataset.query, button.dataset.register);
    });
    tabLookup.addEventListener("click", () => setView("lookup"));
    tabRadar.addEventListener("click", () => setView("radar"));
    radarForm.addEventListener("submit", (event) => {
      event.preventDefault();
      runRadar(radarQuery.value);
    });
    radarExamples.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-radar-q]");
      if (!button) return;
      runRadar(button.dataset.radarQ);
    });
  }

  init();
}());
