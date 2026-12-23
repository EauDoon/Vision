"use strict";

const $ = id => document.getElementById(id);
const demoAddress = "0x" + "11".repeat(20);
const sampleToken = "0x" + "44".repeat(20);
const params = new URLSearchParams(location.search);
let watchId = Number(params.get("watch")) || null;
let caseId = Number(params.get("case")) || null;
let prefill = params.get("address");
let watch = null;
let currentCase = null;
const noteDrafts = new Map();
let busy = false;
let lastAlert = null;
let lastCase = null;
let casePhrase = "";
let caseEvent = "";
let alertEvent = "";

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body)
  };
  const response = await fetch("/api/watch/" + path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "The request failed.");
  return result;
}

function announce(text, error = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", error);
}

async function perform(action) {
  if (busy) return;
  busy = true;
  const workspace = $("workspace");
  workspace.setAttribute("aria-busy", "true");
  const active = document.activeElement;
  workspace.inert = true;
  announce("Working…");
  try {
    const message = await action();
    announce(message || "");
  } catch (error) {
    announce(error.message, true);
  } finally {
    busy = false;
    workspace.inert = false;
    workspace.removeAttribute("aria-busy");
    if (active?.isConnected && active !== document.body && !active.disabled) active.focus({preventScroll:true});
  }
}

function listen(id, event, action) {
  $(id).addEventListener(event, e => {
    if (event === "submit") e.preventDefault();
    perform(action);
  });
}

function button(label, action, className) {
  const node = el("button", label, className);
  node.type = "button";
  node.addEventListener("click", () => perform(action));
  return node;
}

function setLocation() {
  const url = new URL(location.href);
  url.search = "";
  if (watchId) url.searchParams.set("watch", watchId);
  if (caseId) url.searchParams.set("case", caseId);
  history.replaceState(null, "", url);
}

function sourceForm() {
  const demo = $("watch-source").value === "synthetic";
  $("watch-address").value = demo ? demoAddress : "";
  $("watch-address").readOnly = demo;
  $("watch-start").value = demo ? "1100000" : "";
  $("watch-end").value = demo ? "1100007" : "";
  $("source-help").textContent = demo
    ? "The sample contains six fictional transfers in blocks 1100000 to 1100007."
    : "Enter a public Ethereum address and up to 128 finalized blocks. The server uses its configured read-only provider.";
}

// Rules store raw integers, so the raw value always stays beside the readable one.
function amountText(raw, asset, live = watch?.source !== "synthetic") {
  const contract = /^0x[0-9a-f]{40}$/i.test(asset) ? asset.toLowerCase() : null;
  const shown = VisionFormat.amount(raw, {asset, contract, live}).text;
  return shown.endsWith("raw units") ? raw + " raw " + asset : shown + " (" + raw + " raw)";
}

function hintMinimum() {
  const raw = $("min-raw").value.trim();
  $("min-hint").textContent = /^[0-9]+$/.test(raw) && $("asset").value.trim() ?
    "Minimum: " + amountText(raw, $("asset").value.trim()) : "Enter a whole number in the asset’s smallest unit.";
}

function ranges(items) {
  return items.map(([lo, hi]) => lo === hi ? String(lo) : lo + " to " + hi).join(", ") || "None";
}

function coverage(list, data) {
  list.replaceChildren();
  for (const [label, key] of [["Observed","observed_ranges"], ["Observed empty","empty_ranges"], ["Unobserved","unobserved_ranges"]]) {
    list.append(el("dt", label), el("dd", ranges(data[key])));
  }
}

function evidenceDetails(event) {
  const details = el("details");
  details.append(el("summary", "Inspect event " + event.id), el("pre", JSON.stringify(event, null, 2)));
  return details;
}

function drawWatch(changed) {
  $("draft-result").replaceChildren();
  const c = watch.coverage;
  $("watch-heading").textContent = watch.name;
  $("rename").value = watch.name;
  $("archive").textContent = watch.archived ? "Restore watch" : "Archive watch";
  $("scope").textContent = (watch.source === "synthetic" ? "Fictional sample" : "Ethereum mainnet RPC") +
    " · " + watch.address + " · blocks " + watch.start + " to " + watch.end;
  $("watch-state").textContent = watch.archived ? "Archived" : watch.state;
  $("progress-bar").max = c.requested_blocks;
  $("progress-bar").value = c.observed_blocks;
  hintMinimum();
  $("progress").textContent = c.observed_blocks + " / " + c.requested_blocks;
  $("count").textContent = String(c.event_count);
  $("next").textContent = watch.state === "complete" ? "Finished" : String(watch.next_block);
  $("failure").textContent = watch.last_error || "";
  $("advance").disabled = Boolean(watch.archived) || watch.state === "complete";
  $("advance").textContent = watch.state === "failed" ? "Retry withheld window" : "Collect next window";
  $("cadence").value = String(watch.interval_seconds);
  $("schedule-form").querySelector("button").disabled = $("advance").disabled;
  $("due").textContent = watch.next_due ? "Next collection due " + new Date(watch.next_due * 1000).toLocaleString() :
    "Schedule paused. Scheduled collection runs while this local server is open.";
  coverage($("coverage"), c);
  if (changed) {
    $("inbox-filter").value = $("inbox-rule").value = $("inbox-linked").value = "";
    $("case-filters").reset();
    $("group-events").checked = false;
    $("group-case").reset();
    casePhrase = caseEvent = "";
    setAlertEvent("");
    $("seek-start").value = watch.start;
    $("seek-end").value = watch.end;
  }
  for (const input of [$("seek-start"), $("seek-end")]) {
    input.min = watch.start;
    input.max = watch.end;
  }
}

async function compareDraft(rule) {
  const output = $("draft-result");
  output.replaceChildren();
  const proposal = {...draftRule(),rule_id:rule.id};
  const impact = await api("compare-rule", proposal);
  const c = impact.coverage;
  output.append(el("p", "Compared with " + rule.name + " across " + c.observed_blocks +
    " of " + c.requested_blocks + " observed blocks. Only saved observations are included."));
  for (const key of ["retained", "added", "removed"]) {
    const details = el("details");
    details.append(el("summary", impact[key].length + " " + key));
    const list = el("ul");
    for (const row of impact[key]) {
      list.append(el("li", "Block " + row.block_number + " · " + row.direction + " · " +
        amountText(row.raw_amount, row.asset) + " · " + row.event_id));
    }
    details.append(list);
    output.append(details);
  }
  const name = $("rule-name").value.trim();
  if (!name) {
    output.append(el("p", "To replace the rule, enter a new name and compare again."));
  } else {
    output.append(el("p", "Replacement pauses " + rule.name + " and evaluates " + name +
      " on all saved blocks. Previous alerts and their reviews stay in the inbox. Retained matches receive new alerts."));
    output.append(button("Replace with " + name, async () => {
      const result = await api("replace-rule", {...proposal, name, revision:impact.revision});
      $("rule-name").value = "";
      $("inbox-rule").value = "";
      setAlertEvent("");
      $("inbox-filter").value = $("inbox-linked").value = "";
      await load();
      $("inbox-rule").value = String(result.rule_id);
      await drawAlerts();
      return rule.name + " paused. " + name + " created with " + result.created + " alerts.";
    }));
  }
  return "Comparison only. No rule or alerts saved.";
}

async function drawPending() {
  const rows = await api("pending-evaluations");
  const panel = $("watch-pending");
  panel.replaceChildren();
  if (!rows.length) return;
  const details = el("details");
  details.append(el("summary", "Watches awaiting evaluation · " + rows.length));
  const list = el("ul");
  for (const row of rows) {
    const item = el("li");
    const link = el("a", "Watch #" + row.watch_id);
    link.href = "?watch=" + row.watch_id;
    item.append(link, " · Pending rules " + row.pending_rules + " · Distinct saved blocks " + row.pending_blocks);
    list.append(item);
  }
  details.append(list);
  panel.append(details);
}

listen("map-rules", "click", async () => {
  const panel = $("rule-map");
  panel.replaceChildren();
  const report = await api("rule-map/" + watchId);
  const names = new Map(report.rules.map(row => [row.id, row.name]));
  const c = report.coverage;
  panel.append(el("p", "Enabled rules on " + c.observed_blocks + " of " + c.requested_blocks +
    " observed blocks. Matches include unevaluated transfers. The inbox stays unchanged."));
  for (const [key, label] of [["unmatched", "No match"], ["multiple", "Multiple rules"], ["single", "One rule"]]) {
    const rows = report[key];
    const group = el("details");
    group.append(el("summary", label + " · " + rows.length));
    if (rows.length) {
      const list = el("ul");
      for (const row of rows) {
        const rules = row.rule_ids.map(id => names.get(id));
        list.append(el("li", "Block " + row.block_number + " · " + row.event_id + " · " + row.direction +
          " · " + amountText(row.raw_amount, row.asset) + (rules.length ? " · " + rules.join(", ") : "")));
      }
      group.append(list);
    }
    panel.append(group);
  }
  return "Checked saved transfers against enabled rules.";
});

async function drawRules() {
  $("rule-map").replaceChildren();
  await drawPending();
  $("draft-result").replaceChildren();
  const report = await api("rule-coverage/" + watchId);
  const rows = report.rules;
  for (const [id, label] of [["inbox-rule", "All rules"], ["case-rule", "Any rule"]]) {
    const filter = $(id);
    const selected = filter.value;
    filter.replaceChildren(new Option(label, ""), ...rows.map(rule =>
      new Option(rule.name + (rule.enabled ? "" : " (paused)"), String(rule.id))));
    filter.value = selected;
  }
  const list = $("rules");
  list.replaceChildren();
  if (!rows.length) list.append(el("li", "No rules saved for this watch.", "empty"));
  for (const rule of rows) {
    const item = el("li");
    item.append(el("strong", rule.name), el("p", rule.direction + " · minimum " + amountText(rule.min_raw, rule.asset)));
    const pending = rule.pending_blocks ? " · pending " + ranges(rule.pending_ranges) : "";
    item.append(el("p", (report.coverage.observed_blocks - rule.pending_blocks) + " of " +
      report.coverage.observed_blocks + " saved blocks evaluated" + pending));
    item.append(button(rule.enabled ? "Pause rule" : "Enable rule", async () => {
      await api("rule-state", {rule_id:rule.id, enabled:!rule.enabled});
      await drawRules();
      return "Rule updated.";
    }));
    if (rule.enabled) {
      item.append(button("Compare with draft", () => compareDraft(rule)));
      item.append(button("Evaluate this rule", async () => {
        const result = await api("evaluate-rule", {watch_id:watchId, rule_id:rule.id});
        $("inbox-rule").value = String(rule.id);
        setAlertEvent("");
        $("inbox-filter").value = $("inbox-linked").value = "";
        await load();
        return rule.name + " · " + result.created + " new alerts. Showing this rule’s inbox.";
      }));
    }
    list.append(item);
  }
}

function inlineForm(label, actionName, submit) {
  const form = el("form", undefined, "row");
  const field = el("label", label);
  const input = el("input");
  input.required = true;
  input.maxLength = 100;
  field.append(input);
  const go = el("button", actionName);
  go.type = "submit";
  form.append(field, go);
  form.addEventListener("submit", event => {
    event.preventDefault();
    perform(() => submit(input.value));
  });
  return form;
}

function selectedAlerts() {
  return Array.from($("alerts").querySelectorAll("input[type=checkbox]:checked"));
}

function updateSelection() {
  const selected = selectedAlerts();
  const count = selected.length;
  const linked = selected.some(box => box.dataset.linked === "true");
  const attach = $("group-attach");
  attach.hidden = currentCase?.status !== "open";
  if (!attach.hidden) {
    const room = 32 - currentCase.alerts.length;
    attach.textContent = "Attach selection to case #" + currentCase.id + " (" + room + " spaces left)";
    attach.disabled = !count || linked || count > room;
  }
  $("selection-count").textContent = count + " selected · choose up to 32 alerts" +
    (linked ? ". Deselect linked alerts before opening or extending a case." : "");
  $("group-triage").disabled = !count || count > 32;
  $("group-open").disabled = $("group-triage").disabled || linked;
}

// A replacement invalidates the previous filter's rows and cursor together.
// A failed append instead keeps the loaded page and the same retry cursor.
async function readWatchPage(path, list, more, append, retry) {
  if (!append) {
    list.replaceChildren();
    more.hidden = true;
    if (list.id === "alerts") updateSelection();
  }
  try {
    return await api(path);
  } catch (error) {
    if (!append) {
      const item = el("li");
      item.append(button(list.id === "alerts" ? "Retry alerts" : "Retry investigations", retry));
      list.append(item);
    }
    throw error;
  }
}

function setAlertEvent(value) {
  alertEvent = $("alert-event").value = value.trim();
}

async function drawAlerts(append = false) {
  const query = new URLSearchParams();
  if ($("inbox-filter").value) query.set("status", $("inbox-filter").value);
  if ($("inbox-linked").value) query.set("linked", $("inbox-linked").value);
  if ($("inbox-rule").value) query.set("rule", $("inbox-rule").value);
  const grouped = $("group-events").checked;
  if (grouped) query.set("group", "event");
  $("more-alerts").textContent = grouped ? "Load older events" : "Load older alerts";
  if (alertEvent) query.set("event", alertEvent);
  if (!append) lastAlert = null;
  if (lastAlert) query.set("before", lastAlert);
  const list = $("alerts");
  const rows = await readWatchPage("inbox/" + watchId + "?" + query, list, $("more-alerts"), append, drawAlerts);
  if (!rows.length && !append) list.append(el("li", "No alerts match this view.", "empty"));
  for (const row of rows) {
    const item = el("li");
    if (grouped) {
      item.append(el("strong", "Block " + row.block_number + " · " + row.alerts + (row.alerts === 1 ? " matching alert" : " matching alerts")),
        el("p", row.event_id, "mono"),
        el("p", "New alerts: " + row.new_alerts + " · Linked cases: " + row.cases),
        button("Review matching alerts", async () => {
          $("group-events").checked = false;
          setAlertEvent(row.event_id);
          await drawAlerts();
          return "Showing matching alerts for " + row.event_id + ".";
        }));
      list.append(item);
      continue;
    }
    const selection = el("label", undefined, "select-alert");
    const box = el("input");
    box.type = "checkbox";
    box.value = String(row.id);
    box.dataset.linked = String(row.case_id !== null);
    box.addEventListener("change", updateSelection);
    selection.append(box, "Select alert #" + row.id);
    item.append(selection);
    item.append(el("strong", row.rule_name + " · " + row.status),
      el("p", "Block " + row.block_number + " · " + row.direction + " · " + amountText(row.raw_amount, row.asset)),
      el("p", row.event_id, "mono"));
    const actions = el("div", undefined, "actions");
    for (const [value, label] of [["reviewed","Mark reviewed"],["dismissed","Dismiss"],["new","Return to new"]]) {
      if (row.status === value) continue;
      actions.append(button(label, async () => {
        await api("triage", {alert_id:row.id, status:value});
        await load();
        return "Alert marked " + value + ".";
      }));
    }
    actions.append(button("All alerts for this event", async () => {
      $("inbox-rule").value = $("inbox-filter").value = $("inbox-linked").value = "";
      setAlertEvent(row.event_id);
      await drawAlerts();
      return "Showing all rules and statuses for " + row.event_id + ".";
    }, "quiet"));
    actions.append(button("Find cases for this event", async () => {
      $("case-filters").reset();
      $("case-event").value = row.event_id;
      await searchCases();
      $("cases").scrollIntoView({block:"nearest"});
      return "Showing investigations linked to " + row.event_id + ".";
    }, "quiet"));
    actions.append(button("View block evidence", async () => {
      $("seek-start").value = $("seek-end").value = row.block_number;
      await replay();
      $("replay-output").scrollIntoView({block:"center"});
      return "Opened saved block evidence.";
    }, "quiet"));
    item.append(actions);
    if (row.case_id) {
      item.append(button("View case #" + row.case_id, () => selectCase(row.case_id)));
    } else {
      const details = el("details");
      details.append(el("summary", "Investigate alert #" + row.id));
      details.append(inlineForm("New case title", "Open case", async title => {
        const saved = await api("open", {alert_id:row.id, title});
        caseId = saved.id;
        await load();
        return "Case #" + caseId + " opened.";
      }));
      if (currentCase?.status === "open") {
        details.append(button("Attach to selected case #" + caseId, async () => {
          await api("attach", {case_id:caseId, alert_id:row.id});
          await load();
          return "Alert added to case #" + caseId + ".";
        }));
      }
      item.append(details);
    }
    list.append(item);
  }
  updateSelection();
  lastAlert = rows.at(-1)?.id;
  $("more-alerts").hidden = rows.length < 100;
}

async function drawCases(append = false) {
  const query = new URLSearchParams();
  if ($("case-rule").value) query.set("rule", $("case-rule").value);
  if (caseEvent) query.set("event", caseEvent);
  if (casePhrase) {
    query.set("q", casePhrase);
    query.set("context", "yes");
  }
  if ($("case-status").value) query.set("status", $("case-status").value);
  if (!append) lastCase = null;
  if (lastCase) query.set("before", lastCase);
  const list = $("cases");
  const rows = await readWatchPage("cases/" + watchId + "?" + query, list, $("more-cases"), append, drawCases);
  if (!rows.length && !append) list.append(el("li", "No investigations match this view.", "empty"));
  for (const row of rows) {
    const item = el("li");
    item.append(button("#" + row.id + " · " + row.title + " · " + row.status, () => selectCase(row.id)));
    if (row.matched_title) item.append(el("p", "Title matches"));
    if (row.matched_note) item.append(el("p", "Latest matching note · " + row.matched_note));
    list.append(item);
  }
  lastCase = rows.at(-1)?.id;
  $("more-cases").hidden = rows.length < 100;
}

async function showCase() {
  currentCase = null;
  $("case-detail").hidden = true;
  if (!caseId) return;
  const detail = await api("case/" + caseId);
  if (detail.watch_id !== watchId) {
    caseId = null;
    return;
  }
  currentCase = detail;
  $("case-note").value = noteDrafts.get(detail.id) || "";
  $("case-heading").textContent = "#" + detail.id + " · " + detail.title;
  $("case-meta").textContent = detail.status + " · " + detail.alerts.length + " linked alert(s) · " +
    detail.history.length + " of " + detail.history_total + " history entries shown";
  $("packet").href = "/api/watch/export/" + caseId;
  const firstAlert = detail.alerts[0].id;
  $("handoff-example").textContent = "python3 incident_handoff.py prepare vision-investigation-" + caseId +
    '.json --title "Case review" --by "Desk name" --purpose "Reason for review" --question ' +
    firstAlert + ' "Question for this alert" --output handoff.json';
  $("history").replaceChildren(...detail.history.map(entry =>
    el("li", VisionFormat.time(entry.at) + " · " + entry.action + (entry.text ? " · " + entry.text : "") + (entry.alert_id ? " · alert #" + entry.alert_id : ""))));
  $("evidence").replaceChildren(...detail.alerts.map(alert => {
    const item = el("li");
    item.append(el("strong", "Alert #" + alert.id + " · " + alert.rule.name), evidenceDetails(alert.evidence));
    return item;
  }));
  $("case-state").textContent = detail.status === "open" ? "Close case" : "Reopen case";
  $("note-form").hidden = detail.status !== "open";
  $("case-detail").hidden = false;
}

async function selectCase(id) {
  caseId = id;
  await showCase();
  await drawAlerts();
  setLocation();
  $("case-detail").scrollIntoView({block:"nearest"});
  return "Opened case #" + id + ".";
}

function clearReplay() {
  $("replay-output").replaceChildren();
}

for (const id of ["seek-start", "seek-end"]) $(id).addEventListener("input", clearReplay);

async function load() {
  // Saved coverage, rule evaluations and alert statuses can all change.
  clearReplay();
  const [watches, counts] = await Promise.all([api("list"), api("workload")]);
  const workload = new Map(counts.map(row => [row.watch_id, row]));
  const saved = watches.find(w => w.id === watchId) || watches[0];
  $("watches").replaceChildren(...watches.map(w => {
    const row = workload.get(w.id);
    const info = row ? row.new_alerts + " new alerts · " + row.open_cases + " open cases" : "Refresh for counts";
    return new Option("#" + w.id + " · " + w.name + (w.archived ? " · archived" : "") + " · " + info, String(w.id));
  }));
  const pending = counts.filter(row => row.new_alerts || row.open_cases);
  $("workload").textContent = "Watches with new alerts or open cases (including archived) · " + pending.length;
  if (!saved) $("watch-pending").replaceChildren();
  $("new-watch").open = !saved || Boolean(prefill);
  $("first-run").hidden = watches.some(w => w.source === "synthetic");
  $("selected").hidden = !saved;
  if (!saved) {
    watchId = caseId = null;
    $("watches").replaceChildren(new Option("No watches yet", ""));
    setLocation();
    return;
  }
  const changed = watch?.id !== saved.id;
  watch = saved;
  watchId = saved.id;
  $("watches").value = String(watchId);
  const sources = watches.filter(w => w.id !== watchId && w.source === watch.source);
  $("copy-rules").hidden = !sources.length;
  $("copy-source").replaceChildren(new Option("Choose a watch", ""), ...sources.map(w =>
    new Option("#" + w.id + " · " + w.name + (w.archived ? " · archived" : ""), String(w.id))));
  drawWatch(changed);
  try {
    await showCase();
  } catch (error) {
    caseId = null;
    setLocation();
    throw error;
  }
  // Keep controls inert until sibling requests have also finished updating the lists.
  const results = await Promise.allSettled([drawRules(), drawCases(), drawAlerts()]);
  const failed = results.find(result => result.status === "rejected");
  if (failed) throw failed.reason;
  setLocation();
}

async function replay() {
  clearReplay();
  const packet = await api("replay/" + watchId + "?start=" + encodeURIComponent($("seek-start").value) +
    "&end=" + encodeURIComponent($("seek-end").value));
  const output = $("replay-output");
  output.replaceChildren(el("p", packet.coverage.observed_blocks + " of " + packet.coverage.requested_blocks +
    " blocks observed · " + packet.events.length + " saved events"),el("p", packet.coverage.limits));
  const counts = el("dl", undefined, "ranges");
  coverage(counts, packet.coverage);
  output.append(counts);
  for (const event of packet.events) {
    const details = evidenceDetails(event);
    const explanation = el("ul");
    details.append(button("Explain alerts", async () => {
      const report = await api("explain/" + watchId + "?event=" + encodeURIComponent(event.id));
      explanation.replaceChildren();
      if (!report.rules.length) explanation.append(el("li", "No saved rules for this watch."));
      for (const rule of report.rules) {
        const match = rule.reasons.length ? "Mismatch · " + rule.reasons.join(", ") : "Matches";
        const review = rule.alert ? " · Alert #" + rule.alert.id + " · " + rule.alert.status : " · No alert";
        explanation.append(el("li", rule.name + (rule.enabled ? "" : " (paused)") + " · " + match +
          (rule.evaluated ? " · evaluated" : " · not evaluated") + review));
      }
      return "Rule explanations refreshed for " + event.id;
    }), explanation);
    output.append(details);
  }
}

$("watch-source").addEventListener("change", sourceForm);
listen("refresh","click",load);
listen("watches","change",async () => {
  watchId = Number($("watches").value);
  caseId = null;
  await load();
});
listen("watch-form","submit",async () => {
  const saved = await api("create",{name:$("watch-name").value,source:$("watch-source").value,
    address:$("watch-address").value,start:Number($("watch-start").value),end:Number($("watch-end").value)});
  watchId = saved.id;
  caseId = null;
  $("watch-name").value = "";
  await load();
  return "Watch saved.";
});
listen("rename-form","submit",async () => {
  await api("rename",{watch_id:watchId,name:$("rename").value});
  await load();
  return "Watch renamed.";
});
listen("archive","click",async () => {
  await api("archive",{watch_id:watchId,archived:!watch.archived});
  await load();
  return watch.archived ? "Watch archived. Evidence retained." : "Watch restored.";
});
listen("advance","click",async () => {
  const result = await api("advance",{watch_id:watchId});
  await load();
  return result.state === "failed" ? result.last_error : "Collection checkpoint saved.";
});
listen("schedule-form","submit",async () => {
  await api("schedule",{watch_id:watchId,interval_seconds:Number($("cadence").value)});
  await load();
  return "Schedule saved.";
});
listen("replay-form","submit",replay);
function draftRule() {
  return {watch_id:watchId, direction:$("direction").value, asset:$("asset").value, min_raw:$("min-raw").value};
}

$("rule-form").addEventListener("input", () => {
  $("draft-result").replaceChildren();
  hintMinimum();
});
listen("preview-rule","click",async () => {
  const output = $("draft-result");
  output.replaceChildren();
  const result = await api("preview",draftRule());
  const c = result.coverage;
  output.append(el("p", result.matches.length + (result.matches.length === 1 ? " matching transfer across " : " matching transfers across ") + c.observed_blocks +
    " of " + c.requested_blocks + " observed blocks. Unobserved blocks are excluded."));
  if (result.matches.length) {
    const details = el("details");
    details.append(el("summary", "Inspect matches"));
    const list = el("ul");
    for (const row of result.matches) {
      list.append(el("li", "Block " + row.block_number + " · " + row.direction + " · " +
        amountText(row.raw_amount, $("asset").value.trim()) + " · " + row.event_id));
    }
    details.append(list);
    output.append(details);
  }
  return "Preview only. No rule or alerts saved.";
});
listen("copy-rules","submit",async () => {
  const result = await api("copy-rules", {watch_id:watchId, source_id:Number($("copy-source").value)});
  await drawRules();
  return result.copied + " rules copied. Evaluate saved observations to check earlier blocks.";
});
listen("rule-form","submit",async () => {
  await api("rule",{...draftRule(),name:$("rule-name").value});
  $("draft-result").replaceChildren();
  $("rule-name").value = "";
  await drawRules();
  return "Rule saved.";
});
listen("evaluate","click",async () => {
  const result = await api("evaluate",{watch_id:watchId});
  await load();
  return result.created + " new alerts from saved observations.";
});
listen("group-triage","click",async () => {
  const alert_ids = selectedAlerts().map(box => Number(box.value));
  const result = await api("triage-many", {watch_id:watchId, alert_ids, status:$("group-state").value});
  await load();
  return result.changed + " alert statuses changed.";
});
listen("group-attach","click",async () => {
  const alert_ids = selectedAlerts().map(box => Number(box.value));
  await api("attach-many", {case_id:currentCase.id, alert_ids});
  await load();
  return "Selection attached to case #" + caseId + ".";
});
listen("group-case","submit",async () => {
  const alert_ids = selectedAlerts().map(box => Number(box.value));
  const saved = await api("open-many", {watch_id:watchId, alert_ids, title:$("group-title").value});
  $("group-case").reset();
  caseId = saved.id;
  await load();
  return "Opened case #" + caseId + " with " + alert_ids.length + " selected alerts.";
});
listen("alert-event-form","submit",async () => {
  setAlertEvent($("alert-event").value);
  await drawAlerts();
});
listen("clear-alert-event","click",async () => {
  setAlertEvent("");
  await drawAlerts();
});
listen("inbox-filter","change",() => drawAlerts());
listen("inbox-linked","change",() => drawAlerts());
listen("group-events","change",() => drawAlerts());
listen("inbox-rule","change",() => drawAlerts());
async function searchCases() {
  casePhrase = $("case-search").value.trim();
  caseEvent = $("case-event").value.trim();
  await drawCases();
}
listen("case-filters","submit",searchCases);
listen("case-status","change",searchCases);
listen("case-rule","change",searchCases);
listen("clear-search","click",async () => {
  $("case-filters").reset();
  await searchCases();
});
listen("more-alerts","click",() => drawAlerts(true));
listen("more-cases","click",() => drawCases(true));
$("case-note").addEventListener("input", () => {
  const value = $("case-note").value;
  if (value) noteDrafts.set(currentCase.id, value);
  else noteDrafts.delete(currentCase.id);
});
listen("note-form","submit",async () => {
  await api("note",{case_id:caseId,text:$("case-note").value});
  noteDrafts.delete(caseId);
  $("case-note").value = "";
  await showCase();
  if (casePhrase) await drawCases();
  return "Case note added.";
});
listen("case-state","click",async () => {
  await api("case-state",{case_id:caseId,status:currentCase.status === "open" ? "closed" : "open"});
  await load();
  return "Case status saved.";
});

listen("sample-setup","click",async () => {
  const saved = await api("create",{name:"Sample investigation",source:"synthetic",
    address:demoAddress,start:1100000,end:1100007});
  watchId = saved.id;
  caseId = null;
  let failure = "";
  try {
    await api("rule",{watch_id:watchId,name:"Any incoming ETH",direction:"in",asset:"native",min_raw:"1"});
    await api("rule",{watch_id:watchId,name:"10 UNIT or more, either way",direction:"any",asset:sampleToken,min_raw:"10000000"});
    for (let state = ""; state !== "complete";) {
      const result = await api("advance",{watch_id:watchId});
      if (result.state === "failed") throw new Error(result.last_error);
      state = result.state;
    }
  } catch (error) {
    failure = error.message;
  }
  await load();
  if (failure) throw new Error("The sample watch is saved, but its setup stopped. " + failure);
  $("inbox").scrollIntoView({block:"start"});
  return "Sample ready. Its alerts wait in the inbox: mark one reviewed, or open a case from it.";
});

// The explorer and dossier link here with an address to watch.
function fillFromLink() {
  if (!prefill) return "";
  $("watch-source").value = params.get("source") === "synthetic" ? "synthetic" : "rpc";
  sourceForm();
  const sample = $("watch-source").value === "synthetic";
  if (!sample) $("watch-address").value = prefill;
  $("new-watch").open = true;
  $("new-watch").scrollIntoView({block:"nearest"});
  const matches = !sample || prefill.toLowerCase() === demoAddress;
  prefill = null;
  return matches ? "Name the watch and choose its blocks, then save." :
    "The sample covers one address only. The form shows that address.";
}

const nav = document.querySelector(".sidebar nav");
nav.scrollLeft = nav.querySelector(".active").offsetLeft - 12;
sourceForm();
hintMinimum();
perform(async () => {
  // Names and units are a display aid. The workspace also works without them.
  await fetch("/api/labels").then(response => response.ok ? response.json() : {labels: []})
    .then(data => VisionFormat.setDirectory(data.labels)).catch(() => {});
  await load();
  return fillFromLink();
});
