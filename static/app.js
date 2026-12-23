'use strict';
const $ = id => document.getElementById(id);
const state = {status:null, searchSerial:0, labelSerial:0, caseSerial:0, query:null, snapshot:null, sourceButton:null, trail:[]};
const text = (tag,value,className) => { const el=document.createElement(tag); el.textContent=value == null ? 'Unavailable' : String(value); if(className) el.className=className; return el; };
const short = value => typeof value==='string' && value.length>23 ? value.slice(0,10)+'…'+value.slice(-8) : value || 'None';
const display = value => typeof value==='object' ? JSON.stringify(value) : String(value ?? 'Unavailable');
function notice(message,error=false){$('notice').hidden=false;$('notice').textContent=message;$('notice').classList.toggle('error',error);}
async function request(path,body){const options={headers:{'Accept':'application/json'}};if(body!==undefined){options.method='POST';options.headers['Content-Type']='application/json';options.body=JSON.stringify(body);}const response=await fetch(path,options);let data;try{data=await response.json();}catch{throw new Error('The server returned an unreadable response. Please try again.');}if(!response.ok)throw new Error(typeof data.error==='string'?data.error:typeof data.message==='string'?data.message:'Request failed ('+response.status+').');return data;}
async function busy(button, action) {
  if (button.disabled || button.getAttribute('aria-busy') === 'true') return;
  const label = button.textContent;
  button.setAttribute('aria-busy', 'true');
  button.setAttribute('aria-disabled', 'true');
  button.textContent = 'Working…';
  try { await action(); }
  catch (error) { notice(error.message, true); }
  finally {
    button.removeAttribute('aria-busy');
    button.removeAttribute('aria-disabled');
    button.textContent = label;
  }
}
const badgeText = {synthetic: 'Synthetic', live: 'Live', reference: 'Reference', unclassified: 'Unclassified'};
function badge(dataset) {
  const kind = badgeText[dataset] ? dataset : 'unclassified';
  return text('span', badgeText[kind], 'pill ' + kind);
}
function cell(value, className) {
  const el = text('td', value, className);
  el.setAttribute('role', 'cell');
  return el;
}

function sourceButton(event) {
  const button = text('button', 'Inspect record', 'record-button');
  button.title = event.tx_hash || '';
  button.type = 'button';
  button.setAttribute('aria-label', 'Inspect ' + (event.kind || 'transfer').replaceAll('_', ' ') +
    ' in block ' + event.block_number + ', transaction ' + event.tx_hash);
  button.setAttribute('aria-controls', 'record-detail');
  button.addEventListener('click', () => {
    state.sourceButton = button;
    $('source-summary').textContent = 'Source record · block ' + event.block_number;
    $('record-json').textContent = JSON.stringify(event, null, 2);
    $('record-detail').hidden = false;
    $('record-detail').open = true;
    $('source-summary').focus();
  });
  return button;
}

function party(address, live) {
  if (!address) return text('span', 'No recipient');
  const known = VisionFormat.label(address, live);
  const button = text('button', known ? known.name : '', 'party');
  button.type = 'button';
  button.title = 'Search ' + address;
  button.setAttribute('aria-label', 'Search ' + (known ? known.name + ' ' : '') + address);
  button.append(text('code', short(address)));
  button.addEventListener('click', () => {
    resetLedgerFilters();
    $('query').value = address;
    search(address);
    $('query').focus();
  });
  return button;
}

function transferRow(event) {
  const row = document.createElement('tr');
  row.setAttribute('role', 'row');
  const live = event.dataset === 'live';
  const kind = {native_transfer:'ETH transfer', erc20_transfer:'ERC-20 transfer'}[event.kind] || event.kind || 'Transfer';
  const activity = cell(kind, 'activity');
  const when = text('small', VisionFormat.time(event.timestamp));
  when.title = event.timestamp || '';
  activity.append(when, badge(event.dataset));
  const shown = VisionFormat.amount(event.raw_amount, {...event, live});
  const value = cell(shown.text, 'amount');
  if (shown.note) value.append(text('small', shown.note));
  const account = exactAddress(state.query);
  if (account && (event.from_address === account || event.to_address === account)) {
    const [name, style] = event.from_address === event.to_address ? ['Self', ''] :
      event.to_address === account ? ['In', 'flow-in'] : ['Out', 'flow-out'];
    const line = document.createElement('div');
    line.append(text('span', name, 'pill ' + style));
    value.append(line);
  }
  const route = cell('', 'route');
  for (const [label, address] of [['From', event.from_address], ['To', event.to_address]]) {
    const line = document.createElement('div');
    line.append(text('span', label), party(address, live));
    route.append(line);
  }
  const evidence = cell('', 'evidence');
  evidence.append(sourceButton(event), text('small', 'Block ' + (event.block_number ?? 'unavailable')));
  row.append(activity, value, route, evidence);
  return row;
}

function exactAddress(query) {
  const value = (query || '').trim().toLowerCase().replace(/^eip155:1:/, '');
  return /^0x[0-9a-f]{40}$/.test(value) ? value : null;
}

// The address summary names what the label directory knows and links onward.
function renderAddress(data, query) {
  const address = exactAddress(query);
  $('address-panel').hidden = !address;
  if (!address) return;
  const events = data.events || [];
  const live = data.dataset ? data.dataset === 'live'
    : events.length ? events.some(event => event.dataset === 'live') : !VisionFormat.label(address, false);
  const known = VisionFormat.label(address, live);
  $('address-name').textContent = known ? known.name : 'Unlabeled address';
  $('address-value').textContent = address;
  $('address-source').textContent = known
    ? (live ? 'Label source: ' : 'Fictional label: ') + known.source + '. A label does not identify an owner.'
    : 'No label in this directory. That says nothing about who controls the address.';
  $('open-dossier').href = '/dossier?' + new URLSearchParams({address, dataset: live ? 'live' : 'synthetic'});
  $('watch-address').href = '/watch/?' + new URLSearchParams({address, source: live ? 'rpc' : 'synthetic'});
}

let failedSearch = null;

function clearLedger() {
  failedSearch = null;
  $('retry-search').hidden = true;
  state.query = null;
  state.snapshot = null;
  $('source-mix').hidden = true;
  $('export-help').hidden = true;
  state.sourceButton = null;
  $('event-rows').replaceChildren();
  $('ledger-table').hidden = true;
  $('record-detail').hidden = true;
  $('record-detail').open = false;
  $('record-json').textContent = '';
  $('identifier-box').hidden = true;
  $('identifiers').replaceChildren();
  $('no-events').hidden = true;
  $('address-panel').hidden = true;
  $('export-search').hidden = true;
  $('next-page').hidden = $('previous-page').hidden = true;
  $('coverage').classList.remove('error');
}

function renderEvents(data, query) {
  state.query = query;
  state.snapshot = data;
  renderAddress(data, query);
  const events = data.events || [];
  const count = events.length;
  const page = data.truncated || state.trail.length ? 'Page ' + (state.trail.length + 1) + ' · ' : '';
  $('result-count').textContent = page + count + (count === 1 ? ' record' : ' records');
  $('next-page').hidden = !data.next_after;
  $('previous-page').hidden = state.trail.length === 0;
  const context = query === state.status?.demo_address && data.dataset !== 'live' ? 'Results for the fictional sample address. '
    : query ? 'Results for “' + query + '”. '
    : data.order === 'oldest' ? 'Earliest indexed transfers. '
    : data.order === 'largest' ? 'Largest indexed transfers. ' : 'Latest indexed transfers. ';
  const sources = new Map();
  for (const event of events) {
    const source = {live:'live', synthetic:'fictional', reference:'reference'}[event.dataset] || 'unclassified';
    sources.set(source, (sources.get(source) || 0) + 1);
  }
  $('source-mix').textContent = Array.from(sources, ([source, total]) => total + ' ' + source).join(' · ');
  $('source-mix').hidden = !count;
  $('coverage').textContent = context + (data.coverage || 'Only locally indexed windows are searchable.');
  $('event-rows').replaceChildren(...events.map(transferRow));
  $('ledger-table').hidden = !count;
  if (!count) {
    $('no-events').hidden = false;
    $('no-events').textContent = data.start != null || data.end != null || data.direction || data.peer || data.asset || data.since || data.until
      ? 'No indexed transfers match these filters. Clear filters to search the wider index.'
      : query
      ? ((data.labels || []).length ? 'A label matches this search, but no transfers match in the local index.' : 'No matching transfers in the local index.') +
        ' Clear the search to see all indexed records, or try another address.'
      : 'The local index contains no transfers. Import a supported block window to add evidence.';
  }
  const identifiers = data.identifiers || [];
  $('identifier-box').hidden = !identifiers.length;
  for (const item of identifiers) $('identifiers').append(text('li', item.type + ': ' + item.value));
  $('export-search').hidden = false;
  updateExportAvailability();
}

const ledgerFilters = ['start', 'end', 'direction', 'peer', 'asset', 'min_raw', 'max_raw', 'since', 'until', 'order'];
function resetLedgerFilters() {
  $('ledger-source').value = '';
  for (const key of ledgerFilters) $('ledger-' + key).value = '';
  countFilters();
}

function countFilters() {
  const active = ledgerFilters.filter(key => key !== 'order' && $('ledger-' + key).value.trim()).length;
  $('filter-count').textContent = active;
  $('filter-count').hidden = !active;
}

function searchParams(query, after) {
  const params = new URLSearchParams({q:query});
  if ($('ledger-source').value) params.set('dataset', $('ledger-source').value);
  for (const key of ledgerFilters) {
    const value = $('ledger-' + key).value.trim();
    if (value) params.set(key, value);
  }
  if (after) params.set('after', after);
  return params.toString();
}

async function search(query, trail = []) {
  const serial = ++state.searchSerial;
  clearLedger();
  $('result-count').textContent = 'Searching…';
  $('coverage').textContent = 'Reading the local transfer index…';
  $('ledger-table').setAttribute('aria-busy', 'true');
  const params = searchParams(query, trail.at(-1));
  try {
    const [data] = await Promise.all([request('/api/search?' + params), directoryLoaded]);
    if (serial === state.searchSerial) state.params = params;
    if (serial !== state.searchSerial) return;
    state.trail = trail;
    renderEvents(data, query);
  } catch (error) {
    if (serial !== state.searchSerial) return;
    failedSearch = {query, trail, params};
    $('retry-search').textContent = trail.length ? 'Retry page ' + (trail.length + 1) : 'Retry search';
    updateExportAvailability();
    $('result-count').textContent = 'Search unavailable';
    $('coverage').classList.add('error');
    $('coverage').textContent = error.message + ' Retry the search to load indexed evidence.';
  } finally {
    if (serial === state.searchSerial) $('ledger-table').removeAttribute('aria-busy');
  }
}

async function labels(query = '') {
  const serial = ++state.labelSerial;
  const list = $('label-list');
  const status = $('label-status');
  list.replaceChildren();
  list.setAttribute('aria-busy', 'true');
  status.classList.remove('error');
  status.textContent = 'Searching the label directory…';
  try {
    const data = await request('/api/search?q=' + encodeURIComponent(query));
    if (serial !== state.labelSerial) return;
    const matches = data.labels || [];
    status.textContent = matches.length ? matches.length + (matches.length === 1 ? ' label shown' : ' labels shown')
      : 'No matching labels in this directory. Try another name or address.';
    for (const label of matches) {
      const card = document.createElement('article');
      card.className = 'panel label-card';
      card.append(badge(label.dataset), text('h2', label.name), text('code', label.address),
        text('p', label.category || 'Unclassified'), text('p', 'Source: ' + (label.source || 'Not supplied')));
      const button = text('button', 'Inspect transfers', 'text-button');
      button.type = 'button';
      button.setAttribute('aria-label', 'Inspect transfers for ' + label.name);
      button.addEventListener('click', () => {
        resetLedgerFilters();
        $('query').value = label.address;
        $('crawl-address').value = label.address;
        location.hash = 'explore';
        search(label.address);
      });
      card.append(button);
      list.append(card);
    }
  } catch (error) {
    if (serial !== state.labelSerial) return;
    status.classList.add('error');
    status.textContent = 'Directory unavailable. ' + error.message + ' Retry the label search.';
  } finally {
    if (serial === state.labelSerial) list.removeAttribute('aria-busy');
  }
}

function metric(label,value,note){const el=document.createElement('div');el.append(text('span',label),text('strong',value),text('small',note));return el;}
const reviewTokens = {
  '0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2': 'WETH',
  '0xae78736cd615f374d3085123a210448e74fc6393': 'rETH'
};

function reviewEvidence(label, side, vault) {
  const column = document.createElement('section');
  column.append(text('h3', label), text('p', 'Block hash'), text('code', side.block_hash ?? 'Unavailable'));
  if (!side.rows?.length) {
    column.append(text('p', side.count === 0 ? 'No matching rows.' : 'Row evidence unavailable.'));
    return column;
  }
  for (const row of side.rows) {
    const incoming = row.to_address === vault;
    const outgoing = row.from_address === vault;
    const direction = incoming && outgoing ? 'self-transfer' : incoming ? 'in' : outgoing ? 'out' : '';
    const token = reviewTokens[row.contract] ?? 'Token';
    const facts = document.createElement('dl');
    for (const [key, value] of [
      ['Raw amount', row.raw_amount], ['Transaction', row.tx_hash], ['Contract', row.contract],
      ['Sender', row.from_address], ['Recipient', row.to_address]
    ]) {
      facts.append(text('dt', key), text('dd', value));
    }
    column.append(text('h4', 'Log ' + row.log_index + ' · ' + token + ' ' + direction), facts);
  }
  return column;
}

function reviewBlock(block, packet) {
  const card = document.createElement('article');
  card.className = 'panel review-block';
  const heading = document.createElement('div');
  heading.className = 'panel-title';
  const decision = {matched: 'Matched', verified_zero: 'Verified zero', mismatch: 'Mismatch', unavailable: 'Unavailable'};
  const problem = block.status === 'mismatch' || block.status === 'unavailable';
  heading.append(text('h2', 'Block ' + block.block_number.toLocaleString('en-US')),
    text('span', decision[block.status], problem ? 'pill amber' : 'pill'));
  const count = value => value === null ? 'unavailable' : value;
  card.append(heading, text('p', 'Archive expected ' + count(block.expected.count) +
    ' · Importer observed ' + count(block.observed.count), 'review-counts'));
  const coverage = block.coverage;
  if (block.status !== 'verified_zero') {
    card.append(text('p', 'Coverage checked ' + count(coverage.receipts_examined) + ' of ' +
      count(coverage.receipts) + ' archived receipts and ' + count(coverage.logs_examined) + ' of ' +
      count(coverage.logs) + ' logs.'));
  }
  card.append(text('p', block.reason));

  const details = document.createElement('details');
  details.append(text('summary', 'Inspect source rows and block hashes'));
  const rows = document.createElement('div');
  rows.className = 'review-sides';
  rows.append(reviewEvidence('Archive expectation', block.expected, packet.scope.address),
    reviewEvidence('Importer observation', block.observed, packet.scope.address));
  const archive = text('a', 'Open pinned archive for block ' + block.block_number.toLocaleString('en-US'));
  archive.href = packet.archive.repository + '/blob/' + packet.archive.revision + '/' + block.archive.path;
  const filters = block.witness.filter_counts;
  const witness = text('p', 'Sender filter: ' + count(filters.sender) + ' · Recipient filter: ' +
    count(filters.recipient) + ' · Final block header: ' + (block.witness.end_header_checked ? 'checked' : 'unavailable'));
  details.append(witness, rows, archive, text('p', 'Archive file SHA-256'), text('code', block.archive.sha256));
  card.append(details);
  return card;
}

async function loadTransferReview() {
  const report = $('transfer-review-report');
  const status = $('transfer-review-status');
  if (!report.hidden || status.hasAttribute('aria-busy')) return;
  $('retry-transfer-review').hidden = true;
  status.setAttribute('aria-busy', 'true');
  status.textContent = 'Comparing the three block fixtures…';
  try {
    const response = await downloadResponse('/api/transfer-review');
    const body = await response.text();
    const packet = JSON.parse(body);
    $('transfer-review-blocks').replaceChildren(...packet.blocks.map(block => reviewBlock(block, packet)));
    $('transfer-review-address').textContent = packet.scope.address;
    $('transfer-review-digest').textContent = packet.sha256;
    $('transfer-review-json').textContent = body;
    report.hidden = false;
    status.textContent = '';
  } catch (error) {
    status.textContent = 'Transfer review unavailable. ' + error.message;
    $('retry-transfer-review').hidden = false;
  } finally {
    status.removeAttribute('aria-busy');
  }
}

async function loadCase(){const serial=++state.caseSerial;const data=await request('/api/case');if(serial!==state.caseSerial)return;const r=data.result||{};const currency=r.currency||'illustrative units';$('case-state').textContent=r.status||'Unresolved';$('case-summary').replaceChildren(metric('Reconstructed gains',r.totals?.realized_gains??'Blocked',currency+' · fictional FIFO example'),metric('Reconstructed income',r.totals?.income??'Blocked',currency+' · separate category'),metric('Gains difference',r.differences?.realized_gains??'Blocked','Reconstructed minus declared · not tax due'));$('case-facts').replaceChildren();const facts={'Case':r.case_id,'Rule pack':r.pack?`${r.pack.id} / ${r.pack.version}`:'None','Period':r.period?`${VisionFormat.date(r.period.start)} to ${VisionFormat.date(r.period.end)}`:'None','Income difference':r.differences?.income,'Evidence hash':r.evidence_hash};for(const [key,value]of Object.entries(facts))$('case-facts').append(text('dt',key),text('dd',display(value)));$('case-issues').replaceChildren();for(const issue of [...(Array.isArray(r.issues)?r.issues:[]),...(Array.isArray(r.limitations)?r.limitations:[])])$('case-issues').append(text('p',display(issue),'fine'));$('case-json').textContent=JSON.stringify(data,null,2);if(data.review){$('review-result').textContent=`Last review: ${data.review.decision} · ${VisionFormat.time(data.review.at)}\n${data.review.note}`;}else{$('review-result').textContent='No research review recorded yet.';}}
// Names and decimals only improve the display. A ledger without them stays exact.
const directoryLoaded = request('/api/labels').then(data => VisionFormat.setDirectory(data.labels), () => {});

async function refreshStatus() {
  const status = await request('/api/status');
  state.status = status;
  $('version').textContent = status.version || '';
  $('connection').textContent = status.rpc_configured ? 'RPC configured' : 'RPC not configured';
  $('rpc-command').hidden = status.rpc_configured;
  for (const key of ['events', 'labels', 'crawls']) {
    $('count-' + key).textContent = Number.isInteger(status.counts?.[key]) ? String(status.counts[key]) : 'Unknown';
  }
  $('rpc-help').textContent = status.rpc_configured
    ? 'Imports use the server’s RPC provider. The provider receives the address you enter.'
    : 'Import unavailable without a provider. Local search still works. To read real blocks, stop Vision and start it with the keyless public endpoint below, or set VISION_RPC_URL to your own.';
  $('crawl-button').disabled = !status.rpc_configured;
}

function changeView(event) {
  const wanted = location.hash.slice(1);
  const view = ['explore', 'transfer-review', 'labels', 'case', 'scope'].includes(wanted) ? wanted : 'explore';
  const section = $('view-' + view);
  document.querySelectorAll('.view').forEach(el => { el.hidden = el !== section; });
  document.querySelectorAll('[data-view]').forEach(el => {
    const active = el.dataset.view === view;
    el.classList.toggle('active', active);
    if (active) el.setAttribute('aria-current', 'page');
    else el.removeAttribute('aria-current');
  });
  const rail = document.querySelector('.sidebar nav');
  rail.scrollLeft = rail.querySelector('.active').offsetLeft - 12;
  const title = section.querySelector('h1');
  document.title = title.textContent + ' · Vision';
  if (event) {
    $('notice').hidden = true;
    title.focus();
  }
  if (view === 'labels') labels($('label-query').value.trim());
  if (view === 'transfer-review') loadTransferReview();
  if (view === 'case') loadCase().catch(error => {
    $('case-state').textContent = 'Unavailable';
    notice('Could not load the fictional case. ' + error.message, true);
  });
}

document.querySelector('.skip').addEventListener('click', event => {
  event.preventDefault();
  document.querySelector('.view:not([hidden]) h1').focus();
});
$('return-record').addEventListener('click', () => {
  $('record-detail').open = false;
  state.sourceButton?.focus();
});
$('jump-import').addEventListener('click', () => $('crawl-address').focus());
$('retry-transfer-review').addEventListener('click', loadTransferReview);
$('download-transfer-review').addEventListener('click', () => {
  const displayed = $('transfer-review-json').textContent;
  saveBlob(new Blob([displayed], {type: 'application/json'}), 'vision-balancer-vault-review.json');
});
$('search-form').addEventListener('submit', event => {
  event.preventDefault();
  busy(event.currentTarget.querySelector('button'), () => search($('query').value.trim()));
});
$('label-form').addEventListener('submit', event => {
  event.preventDefault();
  busy(event.currentTarget.querySelector('button'), () => labels($('label-query').value.trim()));
});
$('load-demo').addEventListener('click', event => busy(event.currentTarget, async () => {
  const serial = state.searchSerial;
  const input = $('query').value;
  if (!state.status) await refreshStatus();
  if (serial !== state.searchSerial || input !== $('query').value) return;
  const address = state.status.demo_address;
  if (!address) throw new Error('The server has not supplied a sample address.');
  resetLedgerFilters();
  $('query').value = address;
  await search(address);
}));
$('crawl-form').addEventListener('submit', event => {
  event.preventDefault();
  const button = $('crawl-button');
  const output = $('crawl-result');
  busy(button, async () => {
    const address = $('crawl-address').value.trim();
    const payload = {address, blocks:Number($('blocks').value)};
    const end = $('crawl-end').value.trim();
    output.hidden = false;
    output.classList.remove('error');
    output.textContent = 'Reading finalized blocks…';
    try {
      if (!/^0x[0-9a-fA-F]{40}$/.test(address)) throw new Error('Enter a complete 0x address with 40 hexadecimal characters.');
      if (end !== '') {
        if (!/^\d+$/.test(end) || !Number.isSafeInteger(Number(end))) throw new Error('End block must be a non-negative integer.');
        payload.end = Number(end);
      }
      const searchAtStart = state.searchSerial;
      const result = await request('/api/crawl', payload);
      output.textContent = 'Indexed ' + (result.events ?? 0) + ' events from blocks ' + result.from_block +
        ' to ' + result.to_block + '. ' + (result.coverage || 'Coverage applies to this window.');
      if (state.searchSerial === searchAtStart) {
        resetLedgerFilters();
        $('query').value = address;
        await search(address);
      }
    } catch (error) {
      output.classList.add('error');
      output.textContent = 'Import failed. ' + error.message;
      return;
    }
    await refreshStatus();
  });
});
$('review-form').addEventListener('submit',e=>{e.preventDefault();busy(e.submitter||e.currentTarget.querySelector('button[type=submit],button:not([type])'),async()=>{const note=$('review-note').value.trim();if(!note)throw new Error('Add a review reason before saving.');const data=await request('/api/review',{decision:$('decision').value,note});$('review-result').textContent=`Saved: ${data.decision} · ${data.at}`;notice('Research review recorded. No enforcement action was taken.');await loadCase();});});
async function downloadResponse(path) {
  const response = await fetch(path, {headers:{'Accept':'application/json'}});
  if (!response.ok) {
    let message = 'Evidence export failed (' + response.status + ').';
    try { const error = await response.json(); if (typeof error.error === 'string') message = error.error; }
    catch { /* Keep the HTTP status if the server did not send JSON. */ }
    throw new Error(message);
  }
  return response;
}

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function download(path, filename) {
  const response = await downloadResponse(path);
  saveBlob(await response.blob(), filename);
}

function canRetrySearch() {
  return failedSearch && failedSearch.params === searchParams($('query').value.trim(), failedSearch.trail.at(-1));
}

$('retry-search').addEventListener('click', () => {
  if (canRetrySearch()) return search(failedSearch.query, failedSearch.trail);
});

function updateExportAvailability() {
  countFilters();
  $('retry-search').hidden = !canRetrySearch();
  if (state.query === null) return;
  const edited = searchParams($('query').value.trim(), state.snapshot?.after) !== state.params;
  $('export-search').disabled = !state.snapshot || edited;
  $('previous-page').disabled = $('next-page').disabled = !state.snapshot || edited;
  const help = $('export-help');
  help.hidden = false;
  if (!state.snapshot) help.textContent = 'The index changed. Run the search again to review the latest evidence before exporting.';
  else if (edited) help.textContent = 'Search with the edited query before exporting.';
  else help.hidden = true;
}
$('query').addEventListener('input', updateExportAvailability);
for (const key of ledgerFilters) $('ledger-' + key).addEventListener('input', updateExportAvailability);
$('copy-address').addEventListener('click', async () => {
  const button = $('copy-address');
  try {
    await navigator.clipboard.writeText($('address-value').textContent);
    button.textContent = 'Copied';
  } catch {
    button.textContent = 'Copy blocked by browser';
  }
  setTimeout(() => { button.textContent = 'Copy address'; }, 1600);
});
$('ledger-reset').addEventListener('click', () => {
  resetLedgerFilters();
  search($('query').value.trim());
});
$('ledger-source').addEventListener('change', () => search($('query').value.trim()));
$('ledger-order').addEventListener('change', () => {
  // Raw amounts only rank inside one asset, so ask for it instead of failing.
  if ($('ledger-order').value === 'largest' && !$('ledger-asset').value.trim()) {
    $('filter-panel').open = true;
    $('export-help').hidden = false;
    $('export-help').textContent = 'Largest first compares one asset. Enter it under Filters, then apply.';
    $('ledger-asset').focus();
    return;
  }
  search($('query').value.trim());
});
$('next-page').addEventListener('click', () => {
  if (state.snapshot?.next_after) search(state.query, [...state.trail, state.snapshot.next_after]);
});
$('previous-page').addEventListener('click', () => {
  if (state.trail.length && state.snapshot) search(state.query, state.trail.slice(0, -1));
});
$('export').addEventListener('click',e=>busy(e.currentTarget,async()=>{await download('/api/evidence','vision-synthetic-case-evidence.json');notice('Synthetic case evidence downloaded. This is not a tax assessment.');}));
$('export-search').addEventListener('click', event => busy(event.currentTarget, async () => {
  const serial = state.searchSerial;
  const query = state.query;
  if (!state.snapshot || searchParams($('query').value.trim(), state.snapshot.after) !== state.params) return;
  try {
    const response = await downloadResponse('/api/search-export?' + searchParams(query, state.snapshot.after));
    const body = await response.text();
    const evidence = JSON.parse(body);
    if (serial !== state.searchSerial || searchParams($('query').value.trim(), state.snapshot?.after) !== state.params) return;
    // Both snapshots come from the same canonical JSON encoder in the local API.
    if (evidence.query !== query || JSON.stringify(evidence.snapshot) !== JSON.stringify(state.snapshot)) {
      state.snapshot = null;
      updateExportAvailability();
      return;
    }
    saveBlob(new Blob([body], {type:'application/json'}), 'vision-indexed-evidence.json');
    $('export-help').hidden = false;
    $('export-help').textContent = 'Indexed evidence downloaded with its available coverage.';
  } catch (error) {
    if (serial !== state.searchSerial) return;
    $('export-help').hidden = false;
    $('export-help').textContent = 'Export unavailable. ' + error.message;
  }
}));
window.addEventListener('hashchange', changeView);
changeView();
const linked = new URLSearchParams(location.search).get('q') || '';
$('query').value = linked;
search(linked);
refreshStatus().catch(() => {
  $('connection').textContent = 'Index status unavailable';
  $('rpc-help').textContent = 'Could not check the RPC configuration. Reload to check import availability.';
  for (const key of ['events', 'labels', 'crawls']) $('count-' + key).textContent = 'Unknown';
});

const simulation = $('simulate-form');
const preview = $('simulate-result');
let previewRevision = 0;
simulation.addEventListener('input', () => {
  // Editing either number also retires a response still in flight, even
  // if the user subsequently types the original value again.
  previewRevision++;
  preview.hidden = true;
  preview.replaceChildren();
});
simulation.addEventListener('submit', event => {
  event.preventDefault();
  busy(event.submitter || simulation.querySelector('button[type=submit]'), async () => {
    const revision = previewRevision;
    const realized_gains = $('simulate-gains').value.trim();
    const income = $('simulate-income').value.trim();
    if (!/^-?\d+(\.\d+)?$/.test(realized_gains) || !/^\d+(\.\d+)?$/.test(income)) {
      throw new Error('Enter decimal amounts. Income cannot be negative.');
    }
    let data;
    try {
      data = await request('/api/simulate', {realized_gains, income});
    } catch (error) {
      if (revision === previewRevision) throw error;
      return;
    }
    if (revision !== previewRevision) return;
    const result = data.result || {};
    preview.replaceChildren(badge('synthetic'), text('h3', 'Preview only · not saved'));
    if (result.status === 'blocked') {
      preview.append(text('p', 'Calculation blocked. ' + (result.issues || []).map(display).join(' ')));
    } else {
      preview.append(text('p', 'Gains difference: ' + (result.differences?.realized_gains ?? 'Unresolved') +
        ' ' + (result.currency || '') + ' · Income difference: ' + (result.differences?.income ?? 'Unresolved') +
        ' ' + (result.currency || '')));
    }
    preview.append(text('p', 'Baseline evidence export and review are unchanged. No tax liability is calculated.', 'fine'));
    preview.hidden = false;
  });
});
