'use strict';

const byId = id => document.getElementById(id);
const decisions = {
  matched: 'Matched', verified_zero: 'Verified zero', disagreement: 'Disagreement',
  incomplete: 'Incomplete', unavailable: 'Unavailable'
};
const kinds = {fixture: 'Constructed fixture', public_capture: 'Public capture', diagnostic: 'Diagnostic example'};
const fieldLabels = {
  log_index: 'Log index', tx_hash: 'Transaction', contract: 'Emitting contract',
  from_address: 'Sender', to_address: 'Recipient', raw_amount: 'Raw amount'
};
const tokens = {
  '0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2': 'WETH',
  '0xae78736cd615f374d3085123a210448e74fc6393': 'rETH'
};
let packet;
let archiveBase;
let downloadUrl;
let selectionUrl;
let comparisonUrl;
let selectionRevision = 0;

function element(tag, content, className) {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = typeof content === 'object' ? JSON.stringify(content) : content;
  if (className) node.className = className;
  return node;
}

function fields(entries) {
  const dl = element('dl', undefined, 'fields');
  for (const [key, value] of entries) {
    const dd = element('dd');
    dd.append(element('code', value ?? 'Unavailable'));
    dl.append(element('dt', key), dd);
  }
  return dl;
}

function disclosure(title, node) {
  const details = element('details', undefined, 'disclosure');
  details.append(element('summary', title), node);
  return details;
}

function sourceOption(label, value) {
  const option = new Option(label, value);
  option.dataset.label = label;
  return option;
}

function availableSources(diagnostics = byId('show-diagnostics').checked) {
  return packet.sources.filter(source => source.kind !== 'diagnostic' || diagnostics);
}

function setSourceOptions() {
  const input = byId('source-filter');
  const current = input.value;
  input.replaceChildren(sourceOption('All sources', ''),
    ...availableSources().map(source => sourceOption(source.label, source.id)));
  input.value = availableSources().some(source => source.id === current) ? current : '';
}

// The URL describes only the view. Never use its values to fetch data.
const viewKeys = ['block', 'source', 'state'];
let viewSearch;
function updateAtlasLink(query) {
  // Keep repeated filter values so returning cannot hide a conflict.
  const view = new URLSearchParams();
  for (const key of [...viewKeys, 'diagnostics', 'packet_sha256']) {
    for (const value of query.getAll(key)) view.append(key, value);
  }
  if (view.size && packet && !view.has('packet_sha256')) view.set('packet_sha256', packet.sha256);
  document.querySelector('nav a[href^="./atlas.html"]').href = './atlas.html' + (view.size ? '?' + view : '');
}

function setPacketMismatch(mismatch) {
  byId('packet-mismatch').hidden = !mismatch;
  byId('packet-download-warning').hidden = !mismatch;
}

function restoreView() {
  viewSearch = location.search;
  const query = new URLSearchParams(viewSearch);
  updateAtlasLink(query);
  const digests = query.getAll('packet_sha256');
  const mismatch = digests.length > 0 && (digests.length !== 1 || digests[0] !== packet.sha256);
  setPacketMismatch(mismatch);
  const conflict = [...viewKeys, 'diagnostics'].some(key => new Set(query.getAll(key)).size > 1);
  const diagnostics = query.get('diagnostics');
  const available = [null, '', '0', '1'].includes(diagnostics) && filtersAvailable({
    block: query.get('block') || '', source: query.get('source') || '',
    state: query.get('state') || '', diagnostics: diagnostics === '1'
  });
  // Never silently widen a selection by dropping just the unavailable filter.
  byId('filter-conflict').hidden = !conflict;
  byId('filters-unavailable').hidden = conflict || available;
  byId('apply-shared-filters').hidden = !mismatch || conflict || !available;
  applyQuery(mismatch || conflict || !available ? new URLSearchParams() : query);
}

function applyQuery(query) {
  byId('show-diagnostics').checked = query.get('diagnostics') === '1';
  setSourceOptions();
  for (const key of viewKeys) {
    const select = byId(key + '-filter');
    const value = query.get(key);
    select.value = [...select.options].some(option => option.value === value) ? value : '';
  }
}

function saveView() {
  const url = new URL(location.href);
  setPacketMismatch(false);
  byId('filter-conflict').hidden = true;
  byId('filters-unavailable').hidden = true;
  url.searchParams.set('packet_sha256', packet.sha256);
  for (const key of viewKeys) {
    const value = byId(key + '-filter').value;
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
  }
  if (byId('show-diagnostics').checked) url.searchParams.set('diagnostics', '1');
  else url.searchParams.delete('diagnostics');
  updateAtlasLink(url.searchParams);
  const notice = byId('view-link-unavailable');
  try {
    history.replaceState(history.state, '', url);
  } catch {
    // History may be denied or throttled; the evidence controls must still work.
  }
  viewSearch = location.search;
  notice.hidden = location.href === url.href;
  renderResults();
}

function eventRow(row) {
  const card = element('div', undefined, 'event');
  if (!row || typeof row !== 'object' || !Number.isInteger(row.log_index) ||
      !['tx_hash', 'contract', 'from_address', 'to_address', 'raw_amount'].every(key => typeof row[key] === 'string')) {
    card.append(element('strong', 'Incomplete transfer tuple'), element('pre', JSON.stringify(row, null, 2)));
    return card;
  }
  const vault = packet.scope.address;
  const knownEndpoints = [row.from_address, row.to_address].every(value => /^0x[0-9a-f]{40}$/.test(value));
  const direction = !knownEndpoints ? 'direction unavailable'
    : row.to_address === vault && row.from_address === vault ? 'self-transfer'
    : row.to_address === vault ? 'in'
    : row.from_address === vault ? 'out' : 'outside Vault scope';
  card.append(element('strong', 'Log ' + row.log_index + ' · ' + (tokens[row.contract] || 'Token') + ' ' + direction),
    fields(['raw_amount', 'tx_hash', 'contract', 'from_address', 'to_address'].map(key => [fieldLabels[key], row[key]])));
  return card;
}

function side(title, data) {
  const section = element('section', undefined, 'side');
  section.append(element('h4', title), fields([['Block hash', data?.block_hash], ['Count', data?.count]]));
  if (!Array.isArray(data?.rows)) {
    section.append(element('p', 'Row evidence unavailable.'));
    if (data?.rows != null) section.append(element('pre', JSON.stringify(data.rows, null, 2)));
  }
  else if (!data.rows.length) section.append(element('p', 'No rows recorded.'));
  else section.append(...data.rows.map(eventRow));
  return section;
}

function differenceView(block) {
  const diff = block.diff;
  const section = element('section', undefined, 'diff');
  section.append(element('h4', 'Event differences'));
  if (diff.block_hash_changed) section.append(element('p', 'The archive and observation identify different block hashes.'));
  for (const change of diff.changed) {
    const labels = change.fields.map(key => fieldLabels[key] || key).join(', ');
    section.append(element('strong', 'Log ' + change.log_index + ' · Changed fields: ' + labels));
    const values = [];
    for (const key of change.fields) {
      values.push(['Archive ' + (fieldLabels[key] || key).toLowerCase(), change.expected[key]],
        ['Observed ' + (fieldLabels[key] || key).toLowerCase(), change.observed[key]]);
    }
    section.append(fields(values));
  }
  for (const row of diff.missing) section.append(element('p', 'Missing from observation · Log ' + row.log_index), eventRow(row));
  for (const row of diff.extra) section.append(element('p', 'Extra in observation · Log ' + row.log_index), eventRow(row));
  return section;
}

function witnessView(observation) {
  const witness = observation?.witness;
  const section = element('section');
  section.append(element('h4', 'Replay witness'));
  if (!witness) {
    section.append(element('p', 'Witness unavailable.'));
    return section;
  }
  // The importer records a request before it has a reply. A returned empty
  // log list has a count of zero, while a missing list has no count.
  const receipts = Array.isArray(witness.receipts) ? witness.receipts : null;
  const withLogs = receipts?.filter(receipt => summaryCount(receipt?.log_count) !== null);
  section.append(fields([
    ['Sender filter count', witness.filter_counts?.sender], ['Recipient filter count', witness.filter_counts?.recipient],
    ['Requested block height', observation.block_number], ['Finalized height', witness.finalized_height],
    ['Initial header height', witness.requested_block_number], ['Final header height', witness.end_block_number],
    ['Final block header', witness.end_block_hash],
    ['Receipt requests', receipts?.length], ['Receipts with log lists', withLogs?.length]
  ]), disclosure('Witness JSON', element('pre', JSON.stringify(witness, null, 2))));
  return section;
}

function summaryCount(value) {
  return Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function observation(source, block) {
  const item = element('details', undefined, 'observation');
  item.dataset.block = block.block_number;
  item.dataset.source = source.id;
  item.dataset.state = block.decision;
  const summary = element('summary');
  const title = element('span', source.label, 'src-label');
  if (source.kind === 'public_capture') title.append(element('small', kinds[source.kind], 'source-kind'));
  const obs = block.observed;
  const count = summaryCount(obs?.count) ?? 'unavailable';
  const partial = block.decision === 'incomplete' && typeof count === 'number' ? ' (partial)' : '';
  summary.append(title, element('span', 'Archive ' + (block.expected.count ?? 'unavailable') +
    ' · Observed ' + count + partial, 'summary-counts'),
    element('span', decisions[block.decision], 'badge ' + block.decision));
  const body = element('div', undefined, 'details-body');
  if (block.decision === 'verified_zero') {
    body.append(element('p', 'All ' + block.coverage.receipts_examined + ' archived receipts and ' +
      block.coverage.logs_examined + ' logs were examined. Both Vault filters completed, the final header matched, ' +
      'and neither side contained a qualifying transfer.', 'note'));
  } else if (block.decision === 'matched') {
    body.append(element('p', 'The block hash and every transfer field agree.', 'note'));
  }
  if (block.issues.length) {
    const issues = element('ul', undefined, 'issue-list');
    issues.append(...block.issues.map(issue => element('li', issue)));
    body.append(issues);
  }
  if (obs?.error_kind || block.decision === 'incomplete') {
    const attempted = obs?.attempted === true ? 'Yes' : obs?.attempted === false ? 'No' : null;
    body.append(fields([['Attempted', attempted], ['Stage', obs?.stage], ['Error kind', obs?.error_kind],
      ['Started at', obs?.started_at]]));
  }
  if (block.decision === 'disagreement') body.append(differenceView(block));
  const sides = element('div', undefined, 'side-grid');
  sides.append(side('Archive expectation', block.expected), side('Source observation', obs));
  body.append(sides, witnessView(obs));
  const sourceLink = element('a', 'Archived block ' + block.block_number.toLocaleString('en-US'));
  sourceLink.href = archiveBase + '/' + block.archive.path.split('/').map(encodeURIComponent).join('/');
  body.append(sourceLink, fields([['Archive file SHA-256', block.archive.sha256]]));
  item.append(summary, body);
  return item;
}

const restoreMatrix = byId('restore-matrix-view');
let matrixOrigin;

function currentFilters() {
  return {block: byId('block-filter').value, source: byId('source-filter').value,
    state: byId('state-filter').value, diagnostics: byId('show-diagnostics').checked};
}

function renderMatrix() {
  const table = byId('matrix');
  const header = element('tr');
  header.append(element('th', 'Source'));
  for (const height of packet.scope.blocks) {
    const th = element('th', height.toLocaleString('en-US'));
    th.scope = 'col';
    header.append(th);
  }
  const head = element('thead');
  head.append(header);
  const body = element('tbody');
  for (const source of availableSources()) {
    const row = element('tr');
    const label = element('th', source.label);
    label.scope = 'row';
    row.append(label);
    for (const block of source.blocks) {
      const cell = element('td');
      const button = element('button', decisions[block.decision], 'badge ' + block.decision);
      button.type = 'button';
      button.setAttribute('aria-label', source.label + ', block ' + block.block_number + ', ' + decisions[block.decision]);
      button.addEventListener('click', () => {
        // Several cell visits belong to the same inspection. Remember the
        // selection from before the first visit, even if it had no matches.
        const origin = matrixOrigin ?? currentFilters();
        byId('source-filter').value = source.id;
        byId('block-filter').value = String(block.block_number);
        byId('state-filter').value = '';
        saveView();
        matrixOrigin = origin;
        restoreMatrix.hidden = false;
        restoreMatrix.onclick = () => {
          // A diagnostic toggle or another filter change ends the inspection.
          for (const key of viewKeys) byId(key + '-filter').value = origin[key];
          saveView();
          button.closest('details').open = true;
          button.focus();
        };
        const card = byId('results').querySelector('.observation');
        card.open = true;
        card.querySelector('summary').focus();
      });
      cell.append(button);
      row.append(cell);
    }
    body.append(row);
  }
  const caption = element('caption', 'Decisions by source and block');
  table.replaceChildren(caption, head, body);
}

function selectionRows(groups, rawCounts = false) {
  const rows = [];
  for (const height of packet.scope.blocks) {
    for (const {source, block} of groups.get(height) || []) {
      rows.push({block: height, source: source.id, kind: source.kind, decision: block.decision,
        archive_count: block.expected.count,
        observed_count: rawCounts ? (block.observed?.count ?? null) : summaryCount(block.observed?.count)});
    }
  }
  return rows;
}

function comparisonCsv(summary) {
  const columns = ['block', 'source', 'kind', 'decision', 'archive_count', 'observed_count', 'packet_sha256'];
  const lines = [columns.join(',')];
  for (const comparison of summary.comparisons) {
    const row = {...comparison, packet_sha256: summary.packet_sha256};
    lines.push(columns.map(key => {
      const value = String(row[key] ?? '');
      return /[,"\r\n]/.test(value) ? '"' + value.replaceAll('"', '""') + '"' : value;
    }).join(','));
  }
  return lines.join('\r\n') + '\r\n';
}

function selectionDownload(groups, filters) {
  const summary = {schema: 'vision/replay-selection@1', packet_sha256: packet.sha256,
    filters, comparisons: selectionRows(groups)};
  if (selectionUrl) URL.revokeObjectURL(selectionUrl);
  selectionUrl = URL.createObjectURL(new Blob([JSON.stringify(summary, null, 2) + '\n'], {type: 'application/json'}));
  byId('download-selection').href = selectionUrl;
  if (comparisonUrl) URL.revokeObjectURL(comparisonUrl);
  comparisonUrl = URL.createObjectURL(new Blob([comparisonCsv(summary)], {type: 'text/csv;charset=utf-8'}));
  byId('download-comparisons').href = comparisonUrl;
}

function matchingGroups({block: blockFilter, source: sourceFilter, state: stateFilter, diagnostics}) {
  const groups = new Map();
  for (const source of availableSources(diagnostics)) {
    if (sourceFilter && source.id !== sourceFilter) continue;
    for (const block of source.blocks) {
      if ((blockFilter && String(block.block_number) !== blockFilter) || (stateFilter && block.decision !== stateFilter)) continue;
      if (!groups.has(block.block_number)) groups.set(block.block_number, []);
      groups.get(block.block_number).push({source, block});
    }
  }
  return groups;
}

function filtersAvailable({block, source, state, diagnostics}) {
  return typeof diagnostics === 'boolean' &&
    (block === '' || packet.scope.blocks.some(height => String(height) === block)) &&
    (source === '' || availableSources(diagnostics).some(item => item.id === source)) &&
    (state === '' || (typeof state === 'string' && Object.hasOwn(decisions, state)));
}

function checkSelection(selection) {
  if (selection?.schema !== 'vision/replay-selection@1' || !Array.isArray(selection.comparisons)) {
    throw new Error('Choose a Vision comparison selection.');
  }
  const filters = selection.filters;
  if (selection.packet_sha256 !== packet.sha256) {
    // Only the criteria can be reused. No rows from a different packet
    // participate in verification or rendering on this dashboard.
    if (typeof selection.packet_sha256 === 'string' && /^[a-f0-9]{64}$/.test(selection.packet_sha256)
        && filters && Object.keys(filters).length === 4 && filtersAvailable(filters)) {
      return {filters, differentPacket: true};
    }
    throw new Error('Open this selection on the dashboard for its original packet.');
  }
  if (!filters) throw new Error('This summary has no saved filters. Download a new selection from the original view.');
  if (Object.keys(filters).length !== 4 || !filtersAvailable(filters)) {
    throw new Error('The saved filters are unavailable for this packet.');
  }
  // Recompute the complete ordered summary before changing the visible controls.
  const expected = selectionRows(matchingGroups(filters), true);
  const rows = selection.comparisons;
  if (rows.length !== expected.length || expected.some((row, i) => {
    const saved = rows[i];
    return !saved || Object.keys(saved).length !== Object.keys(row).length ||
      Object.keys(row).some(key => {
        if (key !== 'observed_count') return saved[key] !== row[key];
        if (saved[key] === summaryCount(row[key])) return false;
        // Earlier selections copied the packet's raw count, even for incomplete
        // observations. Match that exact JSON value across a file round trip.
        return JSON.stringify(saved[key]) !== JSON.stringify(row[key]);
      });
  })) throw new Error('The saved comparisons do not match the filters and packet.');
  return {filters, differentPacket: false};
}

const reuseFilters = byId('reuse-selection-filters');
function clearFilterOffer() {
  reuseFilters.hidden = true;
  reuseFilters.onclick = null;
}

function applySelection(filters, message) {
  byId('show-diagnostics').checked = filters.diagnostics;
  setSourceOptions();
  for (const key of viewKeys) byId(key + '-filter').value = filters[key];
  renderMatrix();
  saveView();
  byId('selection-status').textContent = message + ' ' + byId('result-count').textContent + '.';
}

async function openSelection(event) {
  const input = event.target;
  const file = input.files[0];
  input.value = '';
  if (!file) return;
  clearFilterOffer();
  const revision = ++selectionRevision;
  const status = byId('selection-status');
  status.textContent = 'Checking selection…';
  try {
    if (file.size > 65536) throw new Error('Choose a selection file of at most 64 KiB.');
    const raw = await file.text();
    if (revision !== selectionRevision) return;
    const {filters, differentPacket} = checkSelection(JSON.parse(raw));
    if (!differentPacket) return applySelection(filters, 'Selection restored.');
    const choices = [filters.block || 'All blocks', filters.source || 'All sources',
      decisions[filters.state] || 'All decisions', filters.diagnostics ? 'Diagnostics on' : 'Diagnostics off'];
    status.textContent = 'Only the original packet can verify these rows. Reuse just the filters? ' + choices.join(' · ');
    reuseFilters.hidden = false;
    reuseFilters.onclick = () => {
      if (revision !== selectionRevision) return;
      applySelection(filters, 'Filters applied to the current packet. Saved rows ignored.');
      byId('block-filter').focus();
    };
  } catch (error) {
    if (revision !== selectionRevision) return;
    status.textContent = error instanceof SyntaxError ? 'Choose a valid JSON selection file.' : error.message;
  }
}

function showRecovery(filters, empty) {
  const region = byId('empty');
  region.hidden = !empty;
  region.replaceChildren();
  if (!empty) return;
  region.append(element('p', 'No comparisons match these filters.'));
  // Keep the same evidence set. In particular, never opt into diagnostics.
  for (const key of viewKeys) {
    if (!filters[key]) continue;
    const groups = matchingGroups({...filters, [key]: ''});
    let count = 0;
    for (const rows of groups.values()) count += rows.length;
    if (!count) continue;
    const field = key === 'state' ? 'decision' : key;
    const button = element('button', 'Clear ' + field + ' to see ' + count +
      (count === 1 ? ' comparison' : ' comparisons'));
    button.type = 'button';
    button.addEventListener('click', () => {
      const control = byId(key + '-filter');
      control.value = '';
      saveView();
      control.focus();
    });
    region.append(button);
  }
}

function countChoices(filters) {
  // Each menu replaces only its own constraint. Keep zero choices selectable
  // so a saved empty view can be restored without changing its meaning.
  for (const key of viewKeys) {
    const rows = selectionRows(matchingGroups({...filters, [key]: ''}));
    const counts = new Map();
    for (const row of rows) {
      const value = String(key === 'state' ? row.decision : row[key]);
      counts.set(value, (counts.get(value) || 0) + 1);
    }
    for (const option of byId(key + '-filter').options) {
      const count = option.value ? counts.get(option.value) || 0 : rows.length;
      option.textContent = option.dataset.label + ' (' + count + ')';
    }
  }
}

const toggleObservations = byId('toggle-observations');
function updateToggle() {
  toggleObservations.textContent = byId('results').querySelector('.observation:not([open])')
    ? 'Expand all comparisons' : 'Collapse all comparisons';
}
byId('results').addEventListener('toggle', updateToggle, true);
toggleObservations.addEventListener('click', () => {
  const cards = [...byId('results').querySelectorAll('.observation')];
  const expand = cards.some(card => !card.open);
  for (const card of cards) card.open = expand;
  updateToggle();
});

function renderResults() {
  // Filter changes, navigation and later file choices supersede pending reads.
  selectionRevision++;
  clearFilterOffer();
  byId('selection-status').textContent = '';
  matrixOrigin = null;
  restoreMatrix.hidden = true;
  restoreMatrix.onclick = null;
  const filters = currentFilters();
  countChoices(filters);
  const groups = matchingGroups(filters);
  let count = 0;
  const result = document.createDocumentFragment();
  for (const number of packet.scope.blocks) {
    const rows = groups.get(number);
    if (!rows) continue;
    count += rows.length;
    const section = element('section', undefined, 'block');
    const header = element('div', undefined, 'block-heading');
    const coverage = rows[0].block.coverage;
    header.append(element('h3', 'Block ' + number.toLocaleString('en-US')),
      element('p', 'Archive examined ' + coverage.receipts_examined + ' of ' + coverage.receipts +
        ' receipts · ' + coverage.logs_examined + ' of ' + coverage.logs + ' logs'));
    section.append(header, ...rows.map(({source, block}) => observation(source, block)));
    result.append(section);
  }
  byId('results').replaceChildren(result);
  toggleObservations.hidden = count < 2;
  updateToggle();
  selectionDownload(groups, filters);
  byId('result-count').textContent = count + (count === 1 ? ' comparison' : ' comparisons');
  byId('reset-filters').hidden = !Object.values(filters).some(Boolean);
  byId('diagnostic-note').hidden = !byId('show-diagnostics').checked;
  showRecovery(filters, count === 0);
}

function captureInstant(value) {
  // Expand basic ISO 8601 only for display. The original packet is the download.
  const normalized = typeof value === 'string' ? value
    .replace(/^(\d{4})(\d\d)(\d\d)(?=[Tt ])/, '$1-$2-$3')
    .replace(/[Tt ](\d\d)(\d\d)?(\d\d)?(?=[.,Z+-])/,
      (_, hour, minute = '00', second = '00') => 'T' + hour + ':' + minute + ':' + second)
    .replace(/,(\d+)/, '.$1')
    .replace(/[+-]00(?::?00)?$/, 'Z') : '';
  const instant = new Date(normalized);
  // Date can silently move 30 February into March.
  if (!/^\d{4}-\d\d-\d\d[Tt ]\d\d:\d\d.*Z$/.test(normalized) ||
      Number.isNaN(instant.getTime()) || instant.toISOString().slice(0, 10) !== normalized.slice(0, 10)) {
    throw new Error('The packet has no valid capture time.');
  }
  return instant;
}

function renderPacket(data, bytes, raw) {
  if (data?.schema !== 'vision/replay-compare@1' || !/^[0-9a-f]{64}$/.test(data.sha256) ||
      !Array.isArray(data.sources) || !Array.isArray(data.scope?.blocks) ||
      data.archive?.repository !== 'https://github.com/ethereum/portal-spec-tests' ||
      !/^[0-9a-f]{40}$/.test(data.archive.revision)) {
    throw new Error('Expected a Vision replay comparison packet (version 1).');
  }
  packet = data;
  archiveBase = packet.archive.repository + '/blob/' + packet.archive.revision;
  byId('vault').textContent = packet.scope.address;
  const instant = captureInstant(packet.capture.captured_at);
  byId('captured-at').dateTime = instant.toISOString();
  byId('captured-at').textContent = instant.toISOString().replace('T', ' ').replace(/\.\d{3}Z$/, ' UTC');
  const publicBlocks = packet.sources.filter(source => source.kind === 'public_capture').flatMap(source => source.blocks);
  const complete = publicBlocks.filter(block => ['matched', 'verified_zero', 'disagreement'].includes(block.decision));
  const attempted = publicBlocks.filter(block => block.observed?.attempted === true);
  const unknown = publicBlocks.filter(block => typeof block.observed?.attempted !== 'boolean').length;
  byId('capture-summary').textContent = complete.length + ' of ' + publicBlocks.length +
    ' provider comparisons completed. ' + attempted.length + ' attempted during this capture.' +
    (unknown ? ' Attempt status unknown for ' + unknown + '.' : '');
  byId('block-filter').replaceChildren(sourceOption('All blocks', ''),
    ...packet.scope.blocks.map(number => sourceOption(number.toLocaleString('en-US'), String(number))));
  byId('state-filter').replaceChildren(sourceOption('All decisions', ''),
    ...Object.entries(decisions).map(([key, label]) => sourceOption(label, key)));
  restoreView();
  renderMatrix();
  byId('archive-link').href = packet.archive.repository + '/tree/' + packet.archive.revision;
  byId('license-link').href = archiveBase + '/LICENSE';
  byId('sources').replaceChildren(...packet.sources.map(source => {
    const entry = element('li');
    entry.append(element('strong', source.label + '. '), document.createTextNode(source.description));
    if (source.endpoint) entry.append(document.createTextNode(' '), element('code', source.endpoint));
    return entry;
  }));
  renderResults();
  byId('packet-digest').textContent = packet.sha256;
  byId('packet-json').textContent = raw;
  if (downloadUrl) URL.revokeObjectURL(downloadUrl);
  downloadUrl = URL.createObjectURL(new Blob([bytes], {type: 'application/json'}));
  byId('download-packet').href = downloadUrl;
  byId('capture').hidden = false;
  byId('report').hidden = false;
}

async function loadPacket() {
  const status = byId('load-status');
  byId('retry-packet').hidden = true;
  byId('report').hidden = true;
  byId('capture').hidden = true;
  status.textContent = 'Loading the reviewer packet…';
  // The atlas link is available even while the packet is pending or unavailable.
  updateAtlasLink(new URLSearchParams(location.search));
  const initialHash = location.hash;
  const initialScroll = window.scrollY;
  const initialFocus = document.activeElement;
  try {
    const response = await fetch('./packet.json', {headers: {'Accept': 'application/json'}});
    if (!response.ok) throw new Error('Server returned HTTP ' + response.status + '.');
    const bytes = await response.arrayBuffer();
    const raw = new TextDecoder('utf-8', {fatal: true}).decode(bytes);
    // The browser can miss a fragment while its section is still hidden.
    // Leave readers where they are if they moved on during the fetch.
    const aimedLink = location.hash !== initialHash && document.activeElement?.getAttribute('href') === location.hash;
    const followLink = window.scrollY === initialScroll && (document.activeElement === initialFocus || aimedLink);
    renderPacket(JSON.parse(raw), bytes, raw);
    status.textContent = '';
    if (followLink && ['#packet', '#observations', '#method-title'].includes(location.hash)) {
      byId(location.hash.slice(1)).scrollIntoView();
    }
  } catch (err) {
    status.textContent = 'Replay comparison unavailable. ' + err.message;
    byId('retry-packet').hidden = false;
  }
}

for (const key of viewKeys) byId(key + '-filter').addEventListener('change', saveView);
byId('show-diagnostics').addEventListener('change', () => { setSourceOptions(); renderMatrix(); saveView(); });
window.addEventListener('popstate', () => {
  if (!packet) {
    // Back and Forward can change the shared filters before the report is ready.
    updateAtlasLink(new URLSearchParams(location.search));
    return;
  }
  // Section links also fire popstate. The address can lag the active filters
  // after a failed history write, so only a changed query should restore them.
  if (location.search === viewSearch) return;
  restoreView();
  renderMatrix();
  byId('view-link-unavailable').hidden = true;
  renderResults();
});
byId('apply-shared-filters').addEventListener('click', () => {
  applyQuery(new URLSearchParams(location.search));
  renderMatrix();
  saveView();
  byId('block-filter').focus();
});
byId('open-selection').addEventListener('change', openSelection);
byId('retry-packet').addEventListener('click', loadPacket);
byId('reset-filters').addEventListener('click', () => {
  byId('block-filter').value = '';
  byId('source-filter').value = '';
  byId('state-filter').value = '';
  byId('show-diagnostics').checked = false;
  setSourceOptions();
  renderMatrix();
  saveView();
  byId('block-filter').focus();
});
if (['localhost', '127.0.0.1'].includes(location.hostname) && ['/replay/', '/replay/index.html'].includes(location.pathname)) {
  byId('previous-report').href = '/#transfer-review';
  byId('workbench').hidden = false;
} else if (location.pathname.startsWith('/Vision/')) {
  byId('previous-report').href = '/Vision/v1.2/';
}
loadPacket();

// A finite, decorative assembly sequence. It reads no packet data; moving the
// illustration never changes a filter, a record or a downloadable observation.
const motionButton = byId('replay-motion');
motionButton.hidden = false;
motionButton.addEventListener('click', () => {
  const instrument = byId('instrument');
  instrument.classList.remove('sequence');
  void instrument.offsetWidth;
  instrument.classList.add('sequence');
});
