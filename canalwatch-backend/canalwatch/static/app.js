import { ageSeconds, ageLabel, time, portTime, escapeHTML as h, validPoint, vesselsFromMap, headline, arrivalAssessment, movement, eligibilityLabel, parseSSEChunk, liftCountdown, portPassageLabel, timeRange, percent, commuterAssessment, detourAssessment, freshnessLimit, supportsCommuterRisk, versionSummary, TIMEZONE } from './model.mjs';
import { demoSnapshot } from './demo.mjs';

const $ = id => document.getElementById(id);
// The release of these web files, from the footer in index.html; the backend reports its own.
const WEB_VERSION = $('version').textContent.trim() || 'unknown';
const shipIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 15l8 4 8-4-2 6H6zM7 15V7h10v8M10 7V3h4v4M4 21h16"/></svg>';
const arrowIcon = '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M4 16 16 4M5 4h11v11"/></svg>';
const state = { snapshot: null, mapData: null, ports: null, connected: false, mode: 'live', tab: 'expected_arrival', selected: null, token: '', controller: null, refreshing: false, retryTimer: null, lastPoll: 0, lastStream: 0, requestEpoch: 0 };
try { state.token = sessionStorage.getItem('canalwatch.readToken') || ''; } catch { /* session storage may be disabled */ }
let map, markerLayer, geometryLayer, trackLayer, bridgePoint = [43.299105, -79.795317], markers = new Map(), geometrySignature = '';
let mapLoadedTiles = 0, tileErrors = 0;

function initialiseMap() {
  if (!window.L) { $('map-warning').hidden = false; $('map-warning').textContent = 'Map library unavailable. Vessel information is still available below.'; return; }
  map = L.map('vessel-map', { center: [43.292, -79.795], zoom: 12, zoomControl: false, scrollWheelZoom: false });
  L.control.zoom({ position: 'topright' }).addTo(map);
  L.control.scale({ imperial: false, position: 'bottomleft', maxWidth: 90 }).addTo(map);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, minZoom: 8, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap contributors</a>' }).on('tileload', () => { mapLoadedTiles++; if (tileErrors < mapLoadedTiles) $('map-warning').hidden = true; }).on('tileerror', () => { tileErrors++; if (tileErrors >= 3 && !mapLoadedTiles) $('map-warning').hidden = false; }).addTo(map);
  markerLayer = L.layerGroup().addTo(map);
  geometryLayer = L.layerGroup().addTo(map);
  trackLayer = L.layerGroup().addTo(map);
  renderMap();
}

function getVessels() { return vesselsFromMap(state.mapData); }
// The backend's freshness setting decides when a position stops counting as live.
function moving(vessel) { return movement(vessel, Date.now(), freshnessLimit(state.snapshot)); }

// Replace markup only when it changed, so focus, hover and selection survive a snapshot.
function setHTML(node, html) { if (node.renderedHTML !== html) { node.innerHTML = html; node.renderedHTML = html; } }

// Update table rows in place: rows are matched by key and only changed cells are replaced,
// so scrolling, focus and text selection are kept while new snapshots arrive.
function patchRows(body, rows) {
  const byKey = new Map([...body.children].map(row => [row.dataset.key, row])), seen = new Map();
  rows.forEach(({ key, cells }, index) => {
    const count = seen.get(key) || 0; seen.set(key, count + 1);
    const id = count ? `${key}#${count}` : String(key);
    let row = byKey.get(id);
    if (!row) { row = document.createElement('tr'); row.dataset.key = id; }
    byKey.delete(id);
    const at = body.children[index];
    if (row !== at) body.insertBefore(row, at ?? null);
    const previous = row.cellHTML || [];
    if (previous.length !== cells.length) row.innerHTML = cells.join('');
    else cells.forEach((html, i) => { if (html !== previous[i]) row.children[i].outerHTML = html; });
    row.cellHTML = cells;
  });
  while (body.children.length > rows.length) body.lastElementChild.remove();
}
function headers() { return state.token ? { Authorization: `Bearer ${state.token}` } : {}; }

function notice(text, type = '', action) {
  const node = $('notice'); node.className = `notice ${type}`; node.replaceChildren();
  if (!text) { node.hidden = true; return; }
  node.hidden = false;
  const span = document.createElement('span'); span.textContent = text; node.append(span);
  if (action) { const button = document.createElement('button'); button.type = 'button'; button.textContent = action.label; button.addEventListener('click', action.run); node.append(button); }
}

function showSettings() {
  $('read-token').value = state.token;
  $('server-address').textContent = location.origin;
  $('settings-dialog').showModal();
}

function applySnapshot(payload) {
  if (!payload?.status?.bridge || !payload?.status?.data_quality) throw new Error('Unexpected bridge response');
  if (state.mode === 'live' && state.snapshot && Date.parse(payload.status.generated_at) < Date.parse(state.snapshot.generated_at)) return;
  state.snapshot = payload.status;
  if (payload.map?.type === 'FeatureCollection') state.mapData = payload.map;
  if (payload.ports && typeof payload.ports === 'object') state.ports = payload.ports;
  state.connected = true;
  render();
}

function renderOutlook() {
  const result = headline(state.snapshot, state.connected);
  $('lift-label').textContent = result.label;
  $('lift-time').textContent = result.title;
  $('lift-time').className = `lift-time${!result.forecast || result.current || result.waiting ? ' words' : result.merged ? ' interval' : ''}`;
  $('lift-description').textContent = result.description;
  $('outlook-visual').className = `outlook-visual ${result.alert ? 'alert' : 'neutral'}`;
  const forecast = result.forecast;
  $('forecast-range').hidden = !forecast?.opening_estimate;
  $('opening-range').textContent = forecast ? result.merged ? timeRange(forecast.crossing_p10, forecast.crossing_p90) : `~${time(forecast.bridge_eta)}` : '—';
  $('reopen-row').hidden = !forecast?.reopen_p10;
  $('reopen-range').textContent = forecast ? timeRange(forecast.reopen_p10, forecast.reopen_p90) : '—';
  $('confidence').textContent = result.merged ? `${forecast.confidence} · model evidence` : forecast ? `${forecast.timing_stage === 'waiting' ? 'Waiting' : forecast.provisional ? 'Preliminary' : forecast.timing_stage === 'near_canal' ? 'Near canal' : forecast.confidence === 'medium' ? 'Approach supported' : 'Limited'}` : result.quality === 'receiving_ais' ? 'Insufficient for a lift' : 'Awaiting fresh data';
  $('confidence').className = `tag ${forecast ? 'amber' : 'gray'}`;
  $('forecast-reason').textContent = forecast ? ((forecast.reasons?.[0] || 'An approaching vessel supports this estimate.') + (forecast.port_context ? ` HOPA ${forecast.port_context.event_kind === 'expected_arrival' ? 'arrival' : 'departure'} also supports canal passage.` : '')) : 'All cargo vessels require a lift under the model. HOPA supports canal intent; AIS route and speed inform timing.';
  $('forecast-vessel').hidden = !forecast;
  $('forecast-vessel').dataset.mmsi = forecast?.mmsi || '';
  const next = state.snapshot?.bridge?.next_event || state.snapshot?.bridge?.next_lift;
  $('next-after-current').hidden = !(result.current || result.waiting) || !next;
  $('next-after-current').textContent = next ? `Next closure: ${timeRange(next.opening_earliest, next.opening_latest)} · ${next.name || 'Approaching vessel'}` : '';
  renderLiftTiming(result);
  const assessment = supportsCommuterRisk(state.snapshot) ? commuterAssessment(state.snapshot, $('arrival-offset').value, state.connected, Date.now(), Number($('arrival-uncertainty').value)) : arrivalAssessment(state.snapshot, $('arrival-offset').value, state.connected);
  $('arrival-window').textContent = assessment.arrival_window_start ? `Your crossing window: ${timeRange(assessment.arrival_window_start, assessment.arrival_window_end)}` : '';
  const detour = detourAssessment(assessment, $('skyway-extra').value);
  $('detour-result').hidden = !detour; $('detour-result').textContent = detour;
  renderEvents(result.quality);
  $('arrival-result').textContent = assessment.text;
  $('arrival-result').className = `arrival-result ${assessment.state}`;

  const badge = $('connection-badge');
  const labels = { receiving_ais: 'Live AIS', off_season: 'Season paused', needs_api_key: 'Setup needed', warming_up: 'Listening', connecting: 'Connecting', disconnected: 'Reconnecting', stale: 'Stale AIS' };
  badge.textContent = state.mode === 'demo' ? 'Demo data' : labels[result.quality] || 'AIS unavailable';
  badge.className = `connection ${state.mode === 'demo' ? 'demo' : result.quality === 'receiving_ais' ? 'live' : ['disconnected', 'stale', 'needs_api_key'].includes(result.quality) ? 'error' : ''}`;
  if (state.mode === 'demo') notice('Demo mode · All vessels, port records and lift times below are sample data.', 'demo-notice', { label: 'Return to live', run: stopDemo });
  else if (state.snapshot?.data_quality?.config_error) notice('The backend could not read its updated settings. Its last valid configuration is still active.');
  else if (result.quality === 'needs_api_key') notice('Add your AISStream key to the Unraid container to start live tracking.', '', { label: 'Connection details', run: showSettings });
  else if (result.quality === 'disconnected' && state.snapshot) notice('Connection interrupted. Any last estimate is dated and its live countdown is paused.', 'error-notice', { label: 'Reconnect', run: reconnect });
  else if (result.quality === 'stale') notice('AIS positions have stopped updating. The bridge outlook is unknown until fresh data arrives.');
  else if (state.connected) notice('');
  const season = state.snapshot?.season;
  if (season) {
    let text = season.active ? `Collection active${season.active_through ? ' · through ' + portDate(season.active_through) : ''}` : season.next_resume_at ? `Collection resumes ${portDate(season.next_resume_at)}` : 'Collection paused by override';
    if (season.basis === 'conservative_collection_guard') text += ' · seasonal dates approximate';
    $('season-summary').textContent = text;
  }
  $('position-age').textContent = state.snapshot?.data_quality?.last_ais_position_at ? `Last AIS ${ageLabel(state.snapshot.data_quality.last_ais_position_at).toLowerCase()}` : 'No positions yet';
  const version = versionSummary(state.snapshot, WEB_VERSION, state.mode);
  $('version').textContent = version.text;
  $('version').title = version.mismatch ? 'The web files and the backend come from different releases.' : '';
}

function renderEvents(quality) {
  const bridge = state.snapshot?.bridge || {}, events = quality === 'receiving_ais' ? bridge.bridge_events || [] : [];
  $('event-count').textContent = events.length;
  setHTML($('event-list'), events.length ? events.map(e => `<article class="event-card"><div class="event-title"><strong>${h(e.name)}</strong><span class="tag amber">${h(e.state.replaceAll('_',' '))}</span></div><div class="event-times"><div><span>Road may stop</span><strong>${h(timeRange(e.closure_start_p10,e.closure_start_p90))}</strong></div><div><span>First vessel at bridge</span><strong>~${h(time(e.crossing_p50))}</strong></div><div><span>Expected reopening</span><strong>${h(timeRange(e.reopen_p10,e.reopen_p90))}</strong></div></div><p class="secondary">${(e.members || []).map(m => `<button class="text-button" data-vessel="${h(m.mmsi)}">${h(m.name)}</button> · ${h(m.direction)} · passage ${percent(m.canal_crossing_probability)} / needs lift ${percent(m.requires_lift_probability)}`).join('<br>')}</p></article>`).join('') : `<p class="empty-cell">${quality === 'receiving_ais' ? 'No credible timed closure from current vessel evidence.' : 'Fresh vessel evidence is needed to display closure windows.'}</p>`);
  const early = state.snapshot?.early_port_watch || [];
  $('early-watch').hidden = !early.length;
  $('early-watch').textContent = early.length ? `Early HOPA watch: ${early.slice(0,4).map(r => `${r.vessel_name} (port ETA ${portTime(r.at)})`).join(' · ')}. Canal passage is expected, but a bridge time is not established.` : '';
  const history = state.snapshot?.history, learning = state.snapshot?.learning;
  $('learning-summary').textContent = history ? `${Number(history.observations_retained || 0).toLocaleString()} AIS observations retained · ${history.completed_ais_passages || 0} inferred canal passages · ${learning?.learned_route_count ?? 0} learned corridors. Closure timing is not learned from AIS passages alone.` : 'Historical learning becomes available with backend 1.3.0.';
}

function renderLiftTiming(result = headline(state.snapshot, state.connected)) {
  const forecast = result.forecast;
  const live = forecast?.opening_estimate && !result.current && !result.waiting && result.quality === 'receiving_ais';
  $('lift-countdown').hidden = !live;
  $('lift-countdown').textContent = live ? result.merged ? `Closure could begin in ${Math.max(0,Math.floor((Date.parse(forecast.closure_start_p10)-Date.now())/60000))}–${Math.max(0,Math.ceil((Date.parse(forecast.closure_start_p90)-Date.now())/60000))} min` : liftCountdown(forecast.opening_estimate) : '';
  const last = result.lastEstimate;
  $('last-lift-estimate').hidden = !last?.opening_estimate;
  $('last-lift-estimate').textContent = last?.opening_estimate ? `Last estimate: ${portTime(last.opening_estimate)} · ${last.name || 'vessel'} · AIS ${ageLabel(last.evidence_at).toLowerCase()}. Not a live countdown.` : '';
}

function portDate(at) {
  const date = new Date(at.length === 10 ? `${at}T12:00:00` : at);
  return Number.isFinite(date.getTime()) ? new Intl.DateTimeFormat('en-CA', { timeZone: TIMEZONE, month: 'short', day: 'numeric', year: 'numeric' }).format(date) : 'unknown date';
}

function renderMap() {
  if (!map) return;
  const features = state.mapData?.features || [];
  const bridge = features.find(f => f?.properties?.kind === 'bridge' && validPoint(f.geometry?.coordinates));
  if (bridge) bridgePoint = [bridge.geometry.coordinates[1], bridge.geometry.coordinates[0]];
  const signature = JSON.stringify([bridgePoint, $('show-routes').checked, features.filter(f => ['channel_axis','prediction_route'].includes(f?.properties?.kind))]);
  if (signature !== geometrySignature) {
    geometrySignature = signature; geometryLayer.clearLayers();
    const bridgeMarker = L.marker(bridgePoint, { icon: L.divIcon({ className: 'bridge-marker', html: '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 25V7h5v18M22 25V7h5v18M10 14h12M10 20h12M3 26h26"/></svg>', iconSize: [35, 35], iconAnchor: [17, 17] }), title: 'Burlington Canal Lift Bridge' }).addTo(geometryLayer);
    bridgeMarker.bindTooltip('Burlington Canal Lift Bridge', { direction: 'bottom', offset: [0, 15] });
    for (const f of features) {
      if ($('show-routes').checked && f?.properties?.kind === 'prediction_route' && f.geometry?.type === 'LineString' && f.geometry.coordinates.every(validPoint)) {
        const learned = f.properties.source === 'completed_ais_transits';
        const route = L.polyline(f.geometry.coordinates.map(c => [c[1],c[0]]), {color: f.properties.direction === 'inbound' ? '#1d8678' : '#527fc1', weight: learned ? 3 : 2, opacity:.45, dashArray:learned ? null : '4 8'}).addTo(geometryLayer);
        const label = document.createElement('span'); label.textContent = learned ? `Learned corridor · ${f.properties.passages} AIS passages` : 'Approximate seed corridor · no observed route history'; route.bindTooltip(label);
      }
      if (f?.properties?.kind === 'channel_axis' && f.geometry?.type === 'LineString' && f.geometry.coordinates.every(validPoint)) L.polyline(f.geometry.coordinates.map(c => [c[1], c[0]]), { color: '#174b69', weight: 2, opacity: .45, dashArray: '5 6', interactive: false }).addTo(geometryLayer);
    }
  }
  const vessels = getVessels();
  const seen = new Set();
  for (const vessel of vessels) {
    seen.add(vessel.mmsi);
    const motion = moving(vessel), direction = motion.direction;
    const stale = motion.label === 'Stale position' || !state.connected;
    const rawHeading = vessel.position?.heading_deg ?? vessel.position?.cog_deg;
    const heading = Number.isFinite(rawHeading) && rawHeading >= 0 && rawHeading < 360 ? rawHeading : 0;
    const icon = L.divIcon({ className: 'ship-marker', iconSize: [29, 29], iconAnchor: [14, 14], html: `<span class="ship-pin ${direction}${stale ? ' stale' : ''}" style="--heading:${heading}deg"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 2 7 18-7-4-7 4z"/></svg></span>` });
    let marker = markers.get(vessel.mmsi);
    if (!marker) {
      marker = L.marker([vessel.coordinates[1], vessel.coordinates[0]], { icon, title: vessel.name || vessel.mmsi, alt: `${vessel.name || vessel.mmsi}, ${motion.label}`, keyboard: true }).addTo(markerLayer);
      marker.on('click', () => showVessel(vessel.mmsi)); markers.set(vessel.mmsi, marker);
    } else {
      marker.setLatLng([vessel.coordinates[1], vessel.coordinates[0]]);
      const element = marker.getElement(), pin = element?.querySelector('.ship-pin');
      if (pin) { pin.className = `ship-pin ${direction}${stale ? ' stale' : ''}`; pin.style.setProperty('--heading', `${heading}deg`); }
      if (element) { element.title = vessel.name || vessel.mmsi; element.setAttribute('aria-label', `${vessel.name || vessel.mmsi}, ${motion.label}`); }
    }
    const tooltip = document.createElement('span'); tooltip.textContent = `${vessel.name || vessel.mmsi} · ${motion.label}`;
    if (marker.getTooltip()) marker.setTooltipContent(tooltip); else marker.bindTooltip(tooltip, { direction: 'top', offset: [0, -12] });
  }
  for (const [mmsi, marker] of markers) if (!seen.has(mmsi)) { markerLayer.removeLayer(marker); markers.delete(mmsi); }
  const fresh = vessels.filter(v => moving(v).label !== 'Stale position').length;
  $('map-summary').textContent = vessels.length ? `${vessels.length} ${vessels.length === 1 ? 'vessel' : 'vessels'} tracked · ${fresh} with recent positions` : 'Burlington Canal and Hamilton Harbour';
}

function renderVessels() {
  const all = getVessels(); const search = $('vessel-search').value.trim().toLowerCase();
  const vessels = all.filter(v => `${v.name || ''} ${v.mmsi}`.toLowerCase().includes(search)).sort((a, b) => Number(b.approach?.state === 'approaching') - Number(a.approach?.state === 'approaching') || (a.name || a.mmsi).localeCompare(b.name || b.mmsi));
  $('vessel-count').textContent = search ? `${vessels.length} / ${all.length}` : all.length;
  patchRows($('vessel-rows'), vessels.length ? vessels.map(v => {
    const m = moving(v); const [eligibility, tone] = eligibilityLabel(v); const sog = v.position?.sog_kn;
    const eta = m.direction !== 'other' ? v.approach?.eta_earliest ? timeRange(v.approach.eta_earliest,v.approach.eta_latest) : `~${time(v.approach?.bridge_eta)}` : '—';
    const type = v.ship_type === 36 ? 'Sailing vessel' : v.ship_type === 37 ? 'Pleasure craft' : [31, 32, 52].includes(v.ship_type) ? 'Tug / tow' : v.ship_type >= 70 && v.ship_type <= 89 ? 'Cargo vessel' : v.ship_type >= 60 && v.ship_type <= 69 ? 'Passenger vessel' : 'Vessel';
    return { key: v.mmsi, cells: [`<td><button class="vessel-link" data-vessel="${h(v.mmsi)}"><span class="ship-cell-icon">${shipIcon}</span><span>${h(v.name || v.mmsi)}<span class="vessel-sub">${h(type)}${v.length_m ? ` · ${h(v.length_m)} m` : ''}</span></span></button></td>`, `<td><span class="direction-label ${m.direction}">${m.direction !== 'other' ? arrowIcon : ''}${h(m.label)}</span></td>`, `<td class="numeric">${Number.isFinite(sog) ? sog.toFixed(1) + ' <span class="muted">kt</span>' : '—'}</td>`, `<td class="numeric">${h(eta)}</td>`, `<td><span class="tag ${tone}">${h(eligibility)}</span></td>`, `<td class="muted numeric">${h(ageLabel(v.position?.at))}</td>`] };
  }) : [{ key: 'empty', cells: [`<td colspan="6" class="empty-cell">${search ? 'No vessels match your search.' : state.snapshot?.season?.active === false ? 'Vessel collection is paused for the season.' : 'No vessel positions received yet. Listening for AIS updates.'}</td>`] }]);
}

function renderPorts() {
  const ports = state.ports; const rows = ports?.port_board || []; const crossings = ports?.ais_crossings || [];
  for (const [id, kind] of [['expected-count', 'expected_arrival'], ['in-port-count', 'in_port'], ['departed-count', 'departed']]) $(id).textContent = rows.filter(r => r.kind === kind).length;
  $('crossing-count').textContent = crossings.length;
  const sourceState = ports?.source_status?.state;
  $('port-state').textContent = state.mode === 'demo' ? 'Sample records' : !state.connected && ports ? 'Cached' : ports?.stale && ports?.fetched_at ? 'Cached / stale' : sourceState === 'available' ? 'Updated' : sourceState === 'off_season' ? 'Season paused' : sourceState === 'disabled' ? 'Source disabled' : sourceState === 'unavailable' ? 'Source unavailable' : 'Waiting';
  $('port-state').className = `tag ${sourceState === 'available' && !ports?.stale && state.connected ? 'teal' : 'gray'}`;
  $('port-source-age').textContent = state.mode === 'demo' ? 'Sample records only · not live HOPA information' : ports?.fetched_at ? `HOPA last fetched ${ageLabel(ports.fetched_at).toLowerCase()} · timestamps shown in Toronto time` : sourceState === 'unavailable' ? 'HOPA is unavailable. AIS canal crossings remain independent.' : 'Port updates are separate from bridge passage estimates.';
  const crossingTab = state.tab === 'crossings';
  const tabMap = { expected_arrival: 'tab-expected', in_port: 'tab-in-port', departed: 'tab-departed', crossings: 'tab-crossings' };
  for (const button of document.querySelectorAll('[data-tab]')) { const active = button.dataset.tab === state.tab; button.setAttribute('aria-selected', String(active)); button.tabIndex = active ? 0 : -1; }
  $('port-content').setAttribute('aria-labelledby', tabMap[state.tab]);
  const columns = crossingTab ? ['Vessel / MMSI', 'Movement', 'Estimated crossing', 'Evidence window', 'Source'] : ['Vessel', state.tab === 'expected_arrival' ? 'Expected arrival' : state.tab === 'in_port' ? 'Reported arrival' : 'Reported departure', 'Berth', state.tab === 'departed' ? 'Next port' : 'Previous / next port', 'Cargo', 'Canal passage'];
  setHTML($('port-table-head'), `<tr>${columns.map(c => `<th>${h(c)}</th>`).join('')}</tr>`);
  const display = crossingTab ? [...crossings].sort((a, b) => Date.parse(b.at) - Date.parse(a.at)) : rows.filter(r => r.kind === state.tab).sort((a, b) => (Date.parse(a.at) - Date.parse(b.at)) * (state.tab === 'expected_arrival' ? 1 : -1));
  const vesselsByMmsi = crossingTab ? new Map(getVessels().map(v => [v.mmsi, v])) : null;
  patchRows($('port-rows'), display.length ? display.slice(0, 100).map(r => {
    if (crossingTab) {
      const vessel = vesselsByMmsi.get(r.mmsi);
      return { key: `crossing:${r.mmsi}:${r.kind}:${r.at}`, cells: [`<td>${vessel ? `<button class="text-button" data-vessel="${h(r.mmsi)}">${h(vessel.name || r.mmsi)}</button>` : h(r.mmsi)}</td>`, `<td><span class="tag ${r.kind === 'arrival' ? 'teal' : 'blue'}">${r.kind === 'arrival' ? 'Entered harbour' : 'Left harbour'}</span></td>`, `<td>${h(portTime(r.at))}</td>`, `<td>${h(time(r.earliest_at))} – ${h(time(r.latest_at))}</td>`, '<td class="muted">Inferred AIS crossing</td>'] };
    }
    const fields = r.fields || {}; const route = state.tab === 'departed' ? fields['next port'] : fields['last port'] || fields['next port'];
    return { key: `${state.tab}:${r.id ?? r.vessel_name}`, cells: [`<td>${r.matched_mmsi ? `<button class="text-button" data-vessel="${h(r.matched_mmsi)}">${h(r.vessel_name)}</button><span class="vessel-sub">${r.match_confirmed ? `Matched ${r.match_method === 'imo' ? 'IMO' : 'MMSI'}` : 'Possible AIS match'}: ${h(r.matched_mmsi)}</span>` : `<strong>${h(r.vessel_name)}</strong>`}</td>`, `<td>${h(portTime(r.at, r.reported_time_text || 'Not reported'))}</td>`, `<td>${h(fields.berth || '—')}</td>`, `<td>${h(route || '—')}</td>`, `<td>${h(fields.cargo || fields['import cargo'] || fields['export cargo'] || '—')}</td>`, `<td class="muted">${h(portPassageLabel(r) || 'Awaiting cross-reference')}${r.last_ais_crossing ? `<span class="vessel-sub">Latest AIS ${h(r.last_ais_crossing.kind)}: ${h(portTime(r.last_ais_crossing.at))}</span>` : ''}</td>`] };
  }) : [{ key: `empty:${state.tab}`, cells: [`<td colspan="${columns.length}" class="empty-cell">${crossingTab ? 'No canal crossings have been recorded yet.' : !ports?.fetched_at ? 'No port board has been received yet. Canal crossings can still appear independently.' : 'No records are listed in this category.'}</td>`] }]);
  $('port-note').textContent = crossingTab ? 'Canal crossings are inferred from vessel movement, not confirmed berth arrivals or bridge lifts.' : 'Port arrivals require inbound canal passage; departures require outbound passage. AIS checks the vessel’s current side and movement. Port times are not lift times; name-only matches remain unconfirmed.';
}

function renderClock() {
  const now = new Date();
  $('clock').textContent = time(now.toISOString());
  $('calendar').textContent = new Intl.DateTimeFormat('en-CA', { timeZone: TIMEZONE, weekday: 'short', month: 'short', day: 'numeric' }).format(now) + ' · Toronto';
}

function render() {
  renderClock(); renderOutlook(); renderMap(); renderVessels(); renderPorts();
  if ($('vessel-dialog').open && state.selected) renderVesselDetails(state.selected);
}

function renderVesselDetails(mmsi) {
  const vessel = getVessels().find(v => v.mmsi === mmsi);
  if (!vessel) { setHTML($('vessel-details'), 'This vessel is no longer in the current map data.'); $('track-vessel').disabled = true; $('locate-vessel').disabled = true; return; }
  $('track-vessel').disabled = false; $('locate-vessel').disabled = false;
  $('vessel-title').textContent = vessel.name || mmsi;
  const e = vessel.lift_eligibility || {}; const [label, tone] = eligibilityLabel(vessel);
  const pairs = [['MMSI', mmsi], ['IMO', vessel.imo || 'Not reported'], ['Canal passage probability', percent(vessel.approach?.canal_crossing_probability)], ['Lift requirement probability', percent(e.requires_lift_probability)], ['Route distance remaining', vessel.approach?.route_distance_m != null ? `${(vessel.approach.route_distance_m/1000).toFixed(1)} km` : 'Not established'], ['Route evidence', vessel.approach?.route_source === 'completed_ais_transits' ? `${vessel.approach.route_passages} completed AIS transits` : 'Approximate seed corridor'], ['Movement', moving(vessel).label], ['Speed', Number.isFinite(vessel.position?.sog_kn) ? `${vessel.position.sog_kn.toFixed(1)} knots` : 'Not reported'], ['Length / beam', `${vessel.length_m ?? '—'} m / ${vessel.beam_m ?? '—'} m`], ['Timing evidence', vessel.approach?.timing_stage === 'port_supported' ? 'Preliminary · HOPA + AIS' : vessel.approach?.provisional ? 'Preliminary · early AIS' : 'Position history'], ['Bridge ETA', vessel.approach?.state === 'approaching' && ageSeconds(vessel.position?.at) <= freshnessLimit(state.snapshot) ? timeRange(vessel.approach.eta_earliest,vessel.approach.eta_latest) : 'Not established'], ['Position received', ageLabel(vessel.position?.at)], ['Declared destination', vessel.destination || 'Not reported'], ['Declared port ETA', portTime(vessel.declared_eta, 'Not reported')]];
  const port = vessel.port_context;
  setHTML($('vessel-details'), `<span class="tag ${tone}">${h(label)}</span><dl class="detail-grid">${pairs.map(([k, v]) => `<div><dt>${h(k)}</dt><dd>${h(v)}</dd></div>`).join('')}</dl><div class="detail-block"><strong>Why this vessel is classified this way</strong><ul>${(e.reasons || ['Insufficient vessel height data.']).map(r => `<li>${h(r)}</li>`).join('')}</ul>${e.air_draft_m != null ? `<p>Verified height above water: ${h(e.air_draft_m)} m.</p>` : '<p>AIS hull size and underwater draught do not reveal mast or antenna height.</p>'}</div><p class="secondary">${h(e.assumed ? 'Vessel-type policy assumption. Probabilities are engineering estimates; they have not been calibrated against bridge observations.' : e.source && !e.source.startsWith('ais_') ? `Height evidence: ${e.source}` : 'Height has not been independently verified.')}</p>${port ? `<div class="detail-block"><strong>HOPA cross-reference</strong><p>${h(port.event_kind === 'expected_arrival' ? 'Expected arrival requires inbound canal passage.' : port.event_kind === 'in_port' ? 'Vessel has moved from its recorded mooring toward the harbour exit.' : 'Reported departure requires outbound canal passage.')} Port time: ${h(portTime(port.port_time))}. ${h(port.match_confirmed ? `Matched by ${port.match_method === 'imo' ? 'IMO' : 'MMSI'}.` : 'Unique vessel-name match; identity is unconfirmed.')}</p><p>AIS position and movement inform the lift ETA; the port time is not the bridge time.</p></div>` : ''}<p class="field-note">Destination and port ETA are self-reported. ${vessel.voyage_updated_at ? `Voyage report ${h(ageLabel(vessel.voyage_updated_at).toLowerCase())}.` : ''} They do not establish the bridge lift time.</p>`);
}

function showVessel(mmsi) { state.selected = mmsi; renderVesselDetails(mmsi); $('track-status').textContent = ''; if (!$('vessel-dialog').open) $('vessel-dialog').showModal(); }
function locateSelected() { const marker = markers.get(state.selected); if (!marker || !map) return; $('vessel-dialog').close(); map.setView(marker.getLatLng(), Math.max(map.getZoom(), 14), { animate: false }); $('vessel-map').scrollIntoView({ behavior: 'auto', block: 'center' }); marker.openTooltip(); }

async function showTrack() {
  if (!state.selected || !map) return;
  const selected = state.selected, epoch = state.requestEpoch;
  $('track-status').textContent = 'Loading recent track…'; $('track-vessel').disabled = true;
  try {
    if (state.mode === 'demo') { $('track-status').textContent = 'Demo positions have no recorded history. Live tracks appear as the backend collects them.'; return; }
    const result = await fetch(`/v1/vessels/${encodeURIComponent(selected)}/track?hours=6`, { headers: headers(), signal: AbortSignal.timeout(10000) });
    if (!result.ok) throw new Error('Track unavailable');
    const track = await result.json();
    if (epoch !== state.requestEpoch || selected !== state.selected) return;
    if (track.geometry?.type !== 'MultiLineString' || !Array.isArray(track.geometry.coordinates) || !track.geometry.coordinates.every(line => Array.isArray(line) && line.every(validPoint))) throw new Error('Invalid track geometry');
    if (!track.geometry.coordinates.length) { $('track-status').textContent = 'Not enough continuous history to draw a track yet.'; return; }
    trackLayer.clearLayers(); const line = L.geoJSON(track, { style: { color: '#087d8a', weight: 3, opacity: .8, dashArray: '6 5' } }).addTo(trackLayer);
    $('vessel-dialog').close(); map.fitBounds(line.getBounds(), { padding: [45, 45], maxZoom: 15 }); $('vessel-map').scrollIntoView({ behavior: 'auto', block: 'center' });
  } catch { if (epoch === state.requestEpoch) $('track-status').textContent = 'The track could not be loaded. Check your connection and read token.'; }
  finally { $('track-vessel').disabled = false; }
}

async function refresh() {
  if (state.mode === 'demo') { applySnapshot(demoSnapshot()); return; }
  if (state.refreshing) return;
  state.refreshing = true; state.lastPoll = Date.now(); const epoch = state.requestEpoch;
  $('refresh-button').disabled = true;
  try {
    const results = await Promise.all(['/v1/status', '/v1/map', '/v1/ports'].map(async path => {
      const response = await fetch(path, { headers: headers(), signal: AbortSignal.timeout(10000), cache: 'no-store' });
      if (response.status === 401 || response.status === 403) throw new Error('auth');
      if (!response.ok) throw new Error('network');
      return response.json();
    }));
    if (epoch !== state.requestEpoch || state.mode !== 'live') return;
    applySnapshot({ status: results[0], map: results[1], ports: results[2] });
    $('connection-status').textContent = 'Connected to the backend.';
  } catch (error) {
    if (epoch !== state.requestEpoch || state.mode !== 'live') return;
    state.connected = false; renderOutlook();
    if (error.message === 'auth') { $('connection-status').textContent = 'A valid read token is required.'; notice('This backend requires a read token to display bridge and vessel information.', 'error-notice', { label: 'Enter token', run: showSettings }); }
    else { $('connection-status').textContent = 'Could not reach the backend.'; if (!state.snapshot) notice('The backend could not be reached. Retry or check your connection settings.', 'error-notice', { label: 'Connection', run: showSettings }); }
  } finally { state.refreshing = false; $('refresh-button').disabled = false; }
}

async function stream() {
  if (state.mode !== 'live') return;
  state.controller?.abort(); const controller = new AbortController(); state.controller = controller; const epoch = state.requestEpoch;
  let idleTimer;
  const resetIdle = () => { clearTimeout(idleTimer); idleTimer = setTimeout(() => controller.abort(), 35000); };
  try {
    resetIdle();
    const response = await fetch('/v1/events', { headers: headers(), signal: controller.signal, cache: 'no-store' });
    if (!response.ok || !response.body) throw new Error('Live updates unavailable');
    const reader = response.body.getReader(), decoder = new TextDecoder(); let remainder = '';
    while (true) {
      const { done, value } = await reader.read(); if (done) break;
      resetIdle();
      const parsed = parseSSEChunk(remainder, decoder.decode(value, { stream: true })); remainder = parsed.remainder;
      if (epoch !== state.requestEpoch || state.mode !== 'live') return;
      for (const payload of parsed.snapshots) { applySnapshot(payload); state.lastStream = Date.now(); }
    }
  } catch { /* Polling and a bounded reconnect continue below. */ }
  finally {
    clearTimeout(idleTimer);
    if (epoch === state.requestEpoch && state.mode === 'live') { state.retryTimer = setTimeout(stream, 10000); }
  }
}

async function reconnect() {
  state.requestEpoch++; state.connected = false; state.controller?.abort(); clearTimeout(state.retryTimer);
  await refresh(); if (state.mode === 'live') stream();
}

function stopDemo() { state.mode = 'live'; state.snapshot = null; state.mapData = null; state.ports = null; state.connected = false; state.selected = null; trackLayer?.clearLayers(); if ($('vessel-dialog').open) $('vessel-dialog').close(); $('demo-button').textContent = 'Try demo'; render(); reconnect(); }
function startDemo() { state.requestEpoch++; state.controller?.abort(); clearTimeout(state.retryTimer); state.mode = 'demo'; state.selected = null; trackLayer?.clearLayers(); $('demo-button').textContent = 'Return to live'; applySnapshot(demoSnapshot()); fitVessels(); }
function fitVessels() { if (!map) return; const points = [bridgePoint, ...getVessels().map(v => [v.coordinates[1], v.coordinates[0]])]; if (points.length > 1) map.fitBounds(L.latLngBounds(points), { padding: [45, 50], maxZoom: 14 }); else map.setView(bridgePoint, 13, { animate: false }); }

$('settings-button').addEventListener('click', showSettings);
document.querySelectorAll('[data-close]').forEach(button => button.addEventListener('click', () => $(button.dataset.close).close()));
document.querySelectorAll('dialog').forEach(dialog => dialog.addEventListener('click', event => { if (event.target === dialog) { const r = dialog.getBoundingClientRect(); if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) dialog.close(); } }));
$('connection-form').addEventListener('submit', async event => { event.preventDefault(); state.token = $('read-token').value.trim(); try { if (state.token) sessionStorage.setItem('canalwatch.readToken', state.token); else sessionStorage.removeItem('canalwatch.readToken'); } catch { /* works without storage */ } if (state.mode === 'demo') stopDemo(); else await reconnect(); if (state.connected && state.mode === 'live') $('settings-dialog').close(); });
$('forget-token').addEventListener('click', () => { state.token = ''; state.snapshot = null; state.mapData = null; state.ports = null; state.connected = false; $('read-token').value = ''; try { sessionStorage.removeItem('canalwatch.readToken'); } catch {} $('connection-status').textContent = 'Read token cleared from this tab.'; render(); reconnect(); });
$('arrival-offset').addEventListener('input', () => { $('offset-value').textContent = `${$('arrival-offset').value} min`; renderOutlook(); });
['arrival-uncertainty','skyway-extra'].forEach(id => $(id).addEventListener('input', renderOutlook));
$('show-routes').addEventListener('change', renderMap);
$('vessel-search').addEventListener('input', renderVessels);
document.addEventListener('click', event => { const target = event.target.closest('[data-vessel]'); if (target) showVessel(target.dataset.vessel); });
$('forecast-vessel').addEventListener('click', () => showVessel($('forecast-vessel').dataset.mmsi));
$('locate-vessel').addEventListener('click', locateSelected); $('track-vessel').addEventListener('click', showTrack);
$('fit-map').addEventListener('click', fitVessels); $('map-home').addEventListener('click', () => { trackLayer?.clearLayers(); map?.setView(bridgePoint, 14, { animate: false }); });
$('refresh-button').addEventListener('click', refresh); $('demo-button').addEventListener('click', () => state.mode === 'demo' ? stopDemo() : startDemo());
const tabs = [...document.querySelectorAll('[data-tab]')];
tabs.forEach((tab, index) => { tab.addEventListener('click', () => { state.tab = tab.dataset.tab; renderPorts(); }); tab.addEventListener('keydown', event => { let next; if (event.key === 'ArrowRight') next = (index + 1) % tabs.length; if (event.key === 'ArrowLeft') next = (index + tabs.length - 1) % tabs.length; if (event.key === 'Home') next = 0; if (event.key === 'End') next = tabs.length - 1; if (next !== undefined) { event.preventDefault(); tabs[next].click(); tabs[next].focus(); } }); });
// The stream keeps the page current; polling is only a fallback while it is down.
const streamQuiet = limit => Date.now() - state.lastStream > limit;
document.addEventListener('visibilitychange', () => { if (!document.hidden && state.mode === 'live' && streamQuiet(15000)) refresh(); });
window.addEventListener('online', () => { if (state.mode === 'live') reconnect(); });
window.addEventListener('offline', () => { if (state.mode === 'live') { state.connected = false; render(); } });
initialiseMap(); renderClock(); refresh().then(stream);
setInterval(() => { if (state.mode === 'demo') applySnapshot(demoSnapshot()); else { renderClock(); renderOutlook(); renderMap(); renderVessels(); if (streamQuiet(30000) && Date.now() - state.lastPoll > 30000) refresh(); } }, 5000);

setInterval(() => renderLiftTiming(), 1000);
