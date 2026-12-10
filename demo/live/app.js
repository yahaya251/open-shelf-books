(() => {
  "use strict";

  const demonstrations = [
    {
      id: "Q1",
      title: "Outstanding loans",
      description: "Show current unreturned loans and measure overdue days against the fixed fixture date, 29 October 2026.",
      kind: "Read-only query",
    },
    {
      id: "Q2",
      title: "Borrowing by title",
      description: "Compare all loans and currently open loans for each title, including titles with no borrowing history.",
      kind: "Read-only query",
    },
    {
      id: "Q3",
      title: "Unmet holds",
      description: "Count active reservations for titles with no copy currently available to lend.",
      kind: "Read-only query",
    },
    {
      id: "Q4",
      title: "Return and roll back",
      description: "Return sample loan 1, check the copy's availability, then roll back. The return is never saved.",
      kind: "Automatic rollback",
    },
  ];

  const slots = new Map();
  const outcomes = new Map();
  let selectedQuery = "Q1";
  let runningQuery = null;
  let checkingStatus = false;

  const tabs = [...document.querySelectorAll("[role=tab]")];
  const template = document.getElementById("query-panel-template");
  const announcer = document.getElementById("announcement");
  const statusButton = document.getElementById("refresh-status");
  const connection = document.getElementById("connection");
  const connectionLabel = document.getElementById("connection-label");
  const statusError = document.getElementById("status-error");
  const statusDetails = document.getElementById("database-details");
  const numberFormat = new Intl.NumberFormat("en", { maximumFractionDigits: 1 });

  function announce(message) {
    announcer.textContent = message;
  }

  function valueText(value) {
    if (value === null || value === undefined || value === "") return "—";
    if (typeof value === "boolean") return value ? "Yes" : "No";
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }

  async function request(path, init, timeout) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const response = await fetch(path, {
        ...init,
        credentials: "same-origin",
        cache: "no-store",
        signal: controller.signal,
        headers: { Accept: "application/json", ...init.headers },
      });
      const text = await response.text();
      let payload;
      try {
        payload = JSON.parse(text);
      } catch {
        throw new Error(`The dashboard server returned an unexpected response (HTTP ${response.status}).`);
      }

      if (!response.ok || typeof payload?.error === "string") {
        throw new Error(
          typeof payload?.error === "string" && payload.error.trim()
            ? payload.error
            : `Oracle request failed (HTTP ${response.status}).`,
        );
      }
      if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
        throw new Error("The dashboard server returned an unexpected response.");
      }
      return payload;
    } catch (error) {
      if (error.name === "AbortError") {
        throw new Error("The request timed out. Check the Oracle connection and try again.");
      }
      if (error instanceof TypeError) {
        throw new Error("The dashboard server could not be reached. Check that it is running.");
      }
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  function displayStatus(payload) {
    const mapping = {
      "db-schema": "schema",
      "db-tables": "tables",
      "db-foreign-keys": "foreign_keys",
      "db-open-loans": "open_loans",
    };
    for (const [id, key] of Object.entries(mapping)) {
      document.getElementById(id).textContent = valueText(payload?.[key]);
    }
    const pdb = payload?.pdb ? `PDB ${valueText(payload.pdb)}` : "";
    const version = payload?.version ? valueText(payload.version) : "";
    const databaseTime = payload?.database_time ? `Database time (UTC): ${valueText(payload.database_time)}` : "";
    document.getElementById("db-pdb").textContent = pdb;
    document.getElementById("db-version").textContent = version;
    document.getElementById("db-time").textContent = databaseTime;
    statusDetails.hidden = !version && !databaseTime;
  }

  async function refreshStatus() {
    if (checkingStatus) return;
    checkingStatus = true;
    syncButtons();
    statusButton.textContent = "Checking…";
    statusError.hidden = true;
    connection.dataset.state = "checking";
    connectionLabel.textContent = "Connecting";
    try {
      const payload = await request("/api/status", { method: "GET" }, 25000);
      if (typeof payload.schema !== "string" || !payload.schema.trim()) {
        throw new Error("Oracle did not return a schema name.");
      }
      displayStatus(payload);
      connection.dataset.state = "online";
      connectionLabel.textContent = "Oracle connected";
    } catch (error) {
      displayStatus(null);
      connection.dataset.state = "offline";
      connectionLabel.textContent = "Oracle unavailable";
      statusError.textContent = error.message;
      statusError.hidden = false;
    } finally {
      statusButton.textContent = "Refresh status";
      checkingStatus = false;
      syncButtons();
    }
  }

  function checkResult(payload, expectedQuery) {
    if (
      payload.query !== expectedQuery ||
      typeof payload.sql !== "string" ||
      !Array.isArray(payload.columns) ||
      payload.columns.some(column => (
        !column || typeof column.key !== "string" || typeof column.label !== "string"
      )) ||
      !Array.isArray(payload.rows) ||
      payload.rows.some(row => !row || typeof row !== "object" || Array.isArray(row))
    ) {
      throw new Error("The dashboard received an invalid Oracle result.");
    }
    return payload;
  }

  function renderTable(columns, rows) {
    const table = document.createElement("table");
    const thead = table.createTHead();
    const header = thead.insertRow();
    const tbody = table.createTBody();
    const numberKeys = new Set(
      columns.filter(({ key }) => (
        rows.some(row => typeof row[key] === "number") &&
        rows.every(row => typeof row[key] === "number" || row[key] == null)
      )).map(({ key }) => key),
    );

    for (const { key, label } of columns) {
      const th = document.createElement("th");
      th.scope = "col";
      th.textContent = label;
      if (numberKeys.has(key)) th.dataset.valueKind = "numeric";
      header.append(th);
    }

    for (const row of rows) {
      const tr = tbody.insertRow();
      for (const { key } of columns) {
        const value = Object.hasOwn(row, key) ? row[key] : null;
        const cell = tr.insertCell();
        cell.textContent = valueText(value);
        if (value == null || value === "") {
          cell.dataset.valueKind = "missing";
          cell.title = "No value";
        } else if (numberKeys.has(key)) {
          cell.dataset.valueKind = "numeric";
        }
      }
    }
    return table;
  }

  function renderMetadata(node, meta) {
    node.replaceChildren();
    if (!meta || typeof meta !== "object" || Array.isArray(meta)) {
      node.hidden = true;
      return;
    }
    for (const [key, value] of Object.entries(meta)) {
      const pair = document.createElement("div");
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      const label = key.replaceAll("_", " ");
      term.textContent = label.charAt(0).toUpperCase() + label.slice(1);
      detail.textContent = valueText(value);
      pair.append(term, detail);
      node.append(pair);
    }
    node.hidden = !node.childElementCount;
  }

  function syncButtons() {
    statusButton.disabled = checkingStatus || Boolean(runningQuery);
    for (const { id } of demonstrations) {
      const { run } = slots.get(id);
      run.disabled = checkingStatus || Boolean(runningQuery);
      run.textContent = runningQuery === id ? `Running ${id}…` : `Run ${id}`;
    }
  }

  function render(query) {
    const view = slots.get(query);
    const outcome = outcomes.get(query);
    const result = outcome?.result;
    const error = outcome?.error;
    const pending = runningQuery === query;
    view.panel.setAttribute("aria-busy", String(pending));
    view.error.hidden = !error;
    view.error.textContent = error || "";
    view.summary.textContent = "";
    view["result-empty"].hidden = false;
    view["result-empty"].textContent = pending
      ? "Waiting for Oracle…"
      : (error ? "Oracle did not return a result." : `Run ${query} to see results from Oracle.`);
    view.table.hidden = true;
    view.table.replaceChildren();
    view.details.hidden = true;
    view.details.textContent = "";
    view["sql-empty"].hidden = Boolean(result?.sql);
    view.sql.hidden = !result?.sql;
    view.sql.firstElementChild.textContent = result?.sql || "";
    view.copy.hidden = !result?.sql;
    view.copy.textContent = "Copy SQL";
    renderMetadata(view.meta, result?.meta);

    if (!result) return;
    const n = result.rows.length;
    const elapsed = typeof result.elapsed_ms === "number" && Number.isFinite(result.elapsed_ms)
      ? ` · ${numberFormat.format(result.elapsed_ms)} ms`
      : "";
    view.summary.textContent = `${n} ${n === 1 ? "row" : "rows"}${elapsed}`;
    if (n && result.columns.length) {
      view["result-empty"].hidden = true;
      view.table.hidden = false;
      view.table.append(renderTable(result.columns, result.rows));
    } else {
      view["result-empty"].textContent = n ? "Oracle returned no display columns." : "Oracle returned no rows.";
    }
    if (result.database_time) {
      view.details.textContent = `Database time (UTC): ${valueText(result.database_time)}`;
      view.details.hidden = false;
    }
  }

  async function run(query) {
    if (runningQuery || checkingStatus) return;
    runningQuery = query;
    outcomes.delete(query);
    syncButtons();
    render(query);
    announce(`Running ${query} against Oracle.`);
    try {
      const result = checkResult(await request(`/api/demo/${query}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      }, 75000), query);
      outcomes.set(query, { result });
      const n = result.rows.length;
      announce(`${query} completed. Oracle returned ${n} ${n === 1 ? "row" : "rows"}.`);
    } catch (error) {
      outcomes.set(query, { error: error.message });
      announce(`${query} could not run. ${error.message}`);
    } finally {
      runningQuery = null;
      render(query);
      syncButtons();
    }
  }

  async function copySQL(query, button) {
    const sql = outcomes.get(query)?.result?.sql;
    if (!sql) return;
    try {
      await navigator.clipboard.writeText(sql);
      button.textContent = "Copied";
      announce("SQL copied to the clipboard.");
    } catch {
      const block = slots.get(query).sql;
      const range = document.createRange();
      range.selectNodeContents(block);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      announce("SQL selected. Use your copy shortcut.");
    }
  }

  function select(query, focus = false) {
    selectedQuery = query;
    for (const tab of tabs) {
      const active = tab.dataset.query === selectedQuery;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      slots.get(tab.dataset.query).panel.hidden = !active;
      if (active && focus) tab.focus();
    }
  }

  for (const demo of demonstrations) {
    const panel = document.getElementById(`panel-${demo.id.toLowerCase()}`);
    panel.append(template.content.cloneNode(true));
    const view = { panel };
    for (const element of panel.querySelectorAll("[data-slot]")) {
      view[element.dataset.slot] = element;
    }
    slots.set(demo.id, view);
    view.kind.textContent = demo.kind;
    view.title.textContent = demo.title;
    view.description.textContent = demo.description;
    view.run.addEventListener("click", () => run(demo.id));
    view.copy.addEventListener("click", () => copySQL(demo.id, view.copy));
    render(demo.id);
  }
  syncButtons();

  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => select(tab.dataset.query));
    tab.addEventListener("keydown", event => {
      let next;
      if (event.key === "ArrowRight" || event.key === "ArrowDown") next = (index + 1) % tabs.length;
      else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = (index - 1 + tabs.length) % tabs.length;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = tabs.length - 1;
      else return;
      event.preventDefault();
      select(tabs[next].dataset.query, true);
    });
  });

  statusButton.addEventListener("click", refreshStatus);
  refreshStatus();
})();
