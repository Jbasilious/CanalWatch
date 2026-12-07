export const TIMEZONE = 'America/Toronto';
// Fallback only: the backend's position_fresh_seconds setting is authoritative.
export const FRESH_SECONDS = 180;

export function ageSeconds(at, now = Date.now()) {
  const date = Date.parse(at);
  return Number.isFinite(date) ? Math.max(0, (now - date) / 1000) : Infinity;
}

export function time(at, fallback = '—') {
  if (at == null || !Number.isFinite(new Date(at).getTime())) return fallback;
  return new Intl.DateTimeFormat('en-CA', { timeZone: TIMEZONE, hour: 'numeric', minute: '2-digit', hour12: true }).format(new Date(at));
}

export function portTime(at, fallback = '—') {
  if (at == null || !Number.isFinite(new Date(at).getTime())) return fallback;
  return new Intl.DateTimeFormat('en-CA', { timeZone: TIMEZONE, month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit', hour12: true }).format(new Date(at));
}

export function ageLabel(at, now = Date.now()) {
  const seconds = ageSeconds(at, now);
  if (!Number.isFinite(seconds)) return 'Not available';
  if (seconds < 10) return 'Just now';
  if (seconds < 60) return `${Math.floor(seconds)}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86400)}d ago`;
}

export function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
}

export function validPoint(coordinates) {
  return Array.isArray(coordinates) && coordinates.length >= 2 && coordinates.slice(0, 2).every(Number.isFinite) && Math.abs(coordinates[0]) <= 180 && Math.abs(coordinates[1]) <= 90;
}

export function vesselsFromMap(map) {
  return (map?.features ?? []).filter(f => f?.properties?.kind === 'vessel' && f.geometry?.type === 'Point' && validPoint(f.geometry.coordinates) && /^\d{9}$/.test(String(f.properties.mmsi))).map(f => ({ ...f.properties, coordinates: f.geometry.coordinates }));
}

export function freshness(status, connected, now = Date.now()) {
  if (!status) return 'connecting';
  if (!connected || ageSeconds(status.generated_at, now) > 35) return 'disconnected';
  if (status.season?.active === false) return 'off_season';
  const state = status.data_quality?.state ?? 'warming_up';
  if (state === 'receiving_ais' && ageSeconds(status.data_quality.last_ais_position_at, now) > freshnessLimit(status)) return 'stale';
  return state;
}

export function freshnessLimit(status) {
  const seconds = status?.data_quality?.position_fresh_seconds;
  return Number.isFinite(seconds) && seconds >= 30 && seconds <= 600 ? seconds : FRESH_SECONDS;
}

export function liftCountdown(at, now = Date.now()) {
  if (at == null || !Number.isFinite(Date.parse(at))) return '';
  const seconds = (Date.parse(at) - now) / 1000;
  if (seconds <= 0) return 'Opening may already be underway';
  if (seconds < 60) return 'In less than a minute';
  return `In about ${Math.ceil(seconds / 60)} min`;
}

export function portPassageLabel(row) {
  return ({ inbound_passage_pending: 'Inbound canal passage expected', outbound_passage_pending: 'Outbound canal passage expected',
    position_in_harbour: 'AIS position already inside harbour', position_on_lake: 'AIS position already on lake',
    reported_in_port: 'In port · departure timing unknown', awaiting_ais: 'Canal passage needs AIS confirmation',
    awaiting_fresh_ais: 'Awaiting fresh AIS position', stale_port_record: 'Port record stale or source disabled',
    port_time_unknown: 'Port time not available', outside_forecast_horizon: 'Outside forecast horizon' })[row?.canal_status] || '';
}

export function headline(status, connected, now = Date.now()) {
  const quality = freshness(status, connected, now);
  const unavailable = {
    connecting: ['Waiting for bridge data', 'Connecting', 'Connecting to your CanalWatch backend.'],
    disconnected: ['Live connection unavailable', 'Outlook unknown', 'Showing any last received positions while the connection recovers.'],
    off_season: ['Winter collection pause', 'Off-season', 'AIS and port collection are paused. This does not confirm the physical bridge state.'],
    needs_api_key: ['Vessel feed not configured', 'Setup needed', 'Add your AISStream key to the container to begin tracking.'],
    stale: ['Vessel positions are stale', 'Outlook unknown', 'Fresh positions are needed before showing a new lift estimate.'],
    warming_up: ['Listening for vessel positions', 'Gathering data', 'A few minutes of reception may be needed to identify approaching vessels.'],
  };
  if (quality !== 'receiving_ais') {
    const copy = unavailable[quality] ?? unavailable.disconnected;
    const lastEstimate = ['disconnected', 'stale'].includes(quality) ? status?.bridge?.current_lift || status?.bridge?.next_lift || status?.bridge?.last_lift_estimate : null;
    return { quality, label: copy[0], title: copy[1], description: copy[2], forecast: null, lastEstimate, alert: false };
  }
  const usableEvent = e => e && Date.parse(e.reopen_p90) >= now && ageSeconds(e.evidence_at, now) <= freshnessLimit(status);
  const event = [status.bridge?.current_event, status.bridge?.next_event].find(usableEvent);
  if (event && ageSeconds(event.evidence_at, now) <= freshnessLimit(status)) {
    const current = event.state === 'EXPECTED_ACTIVE';
    return { quality, label: current ? 'Predicted road closure' : `${event.kind === 'commercial' ? 'Commercial' : 'Recreational'} lift ${event.event_probability >= .65 ? 'likely' : 'possible'}`,
      title: current ? 'Closure may be underway' : timeRange(event.closure_start_p10, event.closure_start_p90),
      description: current ? 'The estimated closure window is underway. Gate and bridge positions are unconfirmed.' : `Road traffic may stop · ${event.name}`,
      forecast: event, current, alert: true, merged: true };
  }
  const current = status.bridge?.current_lift;
  if (current && Date.parse(current.road_reopens_latest) >= now && ageSeconds(current.evidence_at, now) <= freshnessLimit(status)) {
    return { quality, label: 'A lift may be in progress', title: 'Possible lift now', description: 'Approaching vessel evidence suggests the bridge may already be lifting.', forecast: current, alert: true, current: true };
  }
  const waiting = status.bridge?.waiting_lift;
  if (waiting && ageSeconds(waiting.evidence_at, now) <= freshnessLimit(status)) {
    return { quality, label: 'Vessel waiting near the canal', title: 'Lift timing uncertain', description: `${waiting.name || 'A vessel'} may need a lift; no opening time is established.`, forecast: waiting, alert: true, waiting: true };
  }
  const next = status.bridge?.next_lift;
  if (next && ageSeconds(next.evidence_at, now) <= freshnessLimit(status)) {
    return { quality, label: next.provisional ? 'Next lift · preliminary estimate' : 'Next estimated lift', title: time(next.opening_estimate), description: `${next.name || 'An approaching vessel'} · ${next.direction === 'outbound' ? 'Leaving the harbour' : 'Entering the harbour'}`, forecast: next, alert: true };
  }
  const uncertain = (status.bridge?.candidates ?? []).filter(p => p.status === 'uncertain' || p.eligibility === 'possible' || p.eligibility === 'low_likelihood');
  return { quality, label: uncertain.length ? 'Vessel activity needs more evidence' : 'No likely lift in the forecast', title: uncertain.length ? 'Lift uncertain' : 'No lift predicted', description: uncertain.length ? `${uncertain.length} possible ${uncertain.length === 1 ? 'candidate' : 'candidates'}; timing or vessel clearance is uncertain.` : 'No fresh approach currently supports a likely lift. Small craft may be untracked.', forecast: null, lastEstimate: uncertain.length ? status.bridge?.last_lift_estimate : null, alert: false };
}

export function versionAtLeast(version, minimum) {
  const parts = v => String(v ?? '').split('-')[0].split('.').map(Number);
  const a = parts(version), b = parts(minimum);
  if (!a.length || a.some(n => !Number.isInteger(n) || n < 0)) return false;
  for (let i = 0; i < b.length; i++) if ((a[i] ?? 0) !== b[i]) return (a[i] ?? 0) > b[i];
  return true;
}

// Backends that report capabilities are trusted; older ones are judged by model version.
export function supportsCommuterRisk(status) {
  const capabilities = status?.capabilities;
  if (Array.isArray(capabilities)) return capabilities.includes('commuter_risk');
  return versionAtLeast(status?.bridge?.model_version, '1.3.0');
}

export function versionSummary(status, webVersion, mode = 'live') {
  if (mode === 'demo') return { text: `${webVersion} · demo data`, mismatch: false };
  const backend = status?.backend_version;
  if (!status) return { text: webVersion, mismatch: false };
  if (!backend) return { text: `${webVersion} · backend 1.3.1 or earlier`, mismatch: true };
  return backend === webVersion ? { text: webVersion, mismatch: false } : { text: `web ${webVersion} · backend ${backend}`, mismatch: true };
}

export function arrivalAssessment(status, offset, connected, now = Date.now()) {
  if (supportsCommuterRisk(status)) return commuterAssessment(status, offset, connected, now);
  const quality = freshness(status, connected, now);
  if (quality === 'off_season') return { state: 'unknown', text: 'Collection is paused for the season. No live arrival assessment.' };
  if (quality !== 'receiving_ais') return { state: 'unknown', text: 'Fresh vessel data is needed to assess your arrival.' };
  const at = now + Math.max(0, Math.min(180, Number(offset) || 0)) * 60000;
  const overlaps = (status.bridge?.closure_windows ?? []).filter(w => Date.parse(w.opening_earliest) <= at && at <= Date.parse(w.road_reopens_latest));
  return overlaps.length ? { state: 'alert', text: `Possible lift overlap at ${time(at)}. Allow for a delay.`, count: overlaps.length } : { state: 'clear', text: `No predicted overlap at ${time(at)}. This does not confirm an open road.` };
}

export function eligibilityLabel(vessel) {
  const eligibility = vessel.lift_eligibility || {};
  if (eligibility.assumed) return [eligibility.cargo ? 'Lift required · cargo policy' : 'Lift likely · commercial', 'amber'];
  return ({ required: ['Lift required', 'amber'], likely: ['Likely lift', 'amber'], possible: ['Uncertain clearance', 'gray'], low_likelihood: ['Lift less likely', 'blue'], not_expected: ['Fits verified clearance', 'teal'] })[vessel.lift_eligibility?.category] ?? ['Height unknown', 'gray'];
}

export function movement(vessel, now = Date.now(), limit = FRESH_SECONDS) {
  if (ageSeconds(vessel.position?.at, now) > limit || vessel.approach?.state === 'stale') return { label: 'Stale position', direction: 'other' };
  const a = vessel.approach ?? {};
  if (a.state === 'approaching' && a.direction === 'inbound') return { label: 'Inbound', direction: 'inbound' };
  if (a.state === 'approaching' && a.direction === 'outbound') return { label: 'Outbound', direction: 'outbound' };
  const label = { stationary: 'Stationary', waiting_near_channel: 'Near canal', moving_away: 'Moving away', turning_away: 'Turning away', warming_up: 'Tracking', no_position: 'No position', unreliable_track: 'Unreliable track' }[a.state] ?? 'Under way';
  return { label, direction: 'other' };
}

export function parseSSEChunk(previous, chunk) {
  const pending = (previous + chunk).replace(/\r\n/g, '\n');
  if (pending.length > 8_000_000) throw new Error('Live update exceeded the size limit');
  const blocks = pending.split('\n\n');
  const remainder = blocks.pop();
  const snapshots = [];
  for (const block of blocks) {
    const lines = block.split('\n');
    const event = lines.find(x => x.startsWith('event:'))?.slice(6).trim();
    const data = lines.filter(x => x.startsWith('data:')).map(x => x.slice(5).trimStart()).join('\n');
    if (event === 'snapshot' && data) snapshots.push(JSON.parse(data));
  }
  return { remainder, snapshots };
}


export function timeRange(lo, hi) {
  if (!lo || !hi) return 'Not established';
  const a = new Date(lo), b = new Date(hi);
  const day = t => new Intl.DateTimeFormat('en-CA', {timeZone: TIMEZONE, month:'short', day:'numeric'}).format(t);
  const left = time(lo), right = time(hi), suffix = /\s*(a\.?m\.?|p\.?m\.?)$/i;
  const compact = left.match(suffix)?.[1] === right.match(suffix)?.[1] ? left.replace(suffix,'') : left;
  return day(a) === day(b) ? `${compact} – ${right}` : `${day(a)} ${left} – ${day(b)} ${right}`;
}
export function percent(value) { return Number.isFinite(value) ? value > .99 && value < 1 ? '>99%' : `${Math.round(value * 100)}%` : 'Unknown'; }
const quantile = (values, q) => { const v = [...values].sort((a,b)=>a-b); if (!v.length) return null; const i = (v.length-1)*q, n = Math.floor(i); return v[n] + (v[Math.min(n+1,v.length-1)]-v[n])*(i-n); };

export function commuterRisk(bridge, offset, now = Date.now(), quality = 'receiving_ais', uncertainty, crossing) {
  const c = bridge?.commuter_settings || {};
  uncertainty ??= c.arrival_uncertainty_minutes ?? 2;
  crossing ??= c.road_crossing_minutes ?? 1;
  offset = Math.max(0, Math.min(180, Number(offset) || 0));
  const at = now / 1000 + offset * 60;
  const lo = Math.max(now/1000, at - uncertainty * 60), last = at + uncertainty * 60;
  const arrivals = Array.from({length:9}, (_,i) => lo + (last-lo)*(i+.5)/9);
  const result = { arrival_at: new Date(at*1000).toISOString(), arrival_window_start: new Date(lo*1000).toISOString(), arrival_window_end: new Date((last+crossing*60)*1000).toISOString(), probability: null, probability_lower_bound: null, probability_upper_bound: null, state: 'unknown', probabilities_calibrated: false };
  if (quality !== 'receiving_ais') return result;
  const weights = [], expected = [], waits = [], queue = (c.road_queue_clearance_minutes ?? 4)*60;
  for (const p of bridge?.candidates || []) {
    if (!['forecast', 'possible_in_progress'].includes(p.status)) continue;
    // A healthy feed for another ship cannot make this ship's old forecast fresh.
    if (ageSeconds(p.evidence_at, now) > (c.position_fresh_seconds ?? FRESH_SECONDS)) continue;
    let hit = 0; const delays = [];
    for (const [start, , end] of p.scenarios || []) {
      for (const arrival of arrivals) {
        const overlap = start <= arrival + crossing*60 && end+queue >= arrival;
        hit += Number(overlap);
        delays.push(overlap ? Math.max(0, end+queue-arrival)/60 : 0);
      }
    }
    if (!delays.length) continue;
    weights.push((p.event_probability || 0)*hit/delays.length);
    expected.push((p.event_probability || 0)*delays.reduce((a,b)=>a+b,0)/delays.length);
    waits.push(...delays.filter(x=>x>0));
  }
  const lower = Math.max(0,...weights), upper = Math.min(1,weights.reduce((a,b)=>a+b,0));
  if (lower === 0 && offset > (c.no_candidate_reliable_horizon_minutes ?? 45)) return result;
  result.state = lower >= .65 ? 'likely' : upper >= .15 ? 'possible' : 'low';
  if (weights.length) Object.assign(result, {probability:lower, probability_lower_bound:lower, probability_upper_bound:upper});
  return Object.assign(result, {expected_delay_lower_minutes:Math.max(0,...expected), expected_delay_upper_minutes:expected.reduce((a,b)=>a+b,0), conditional_delay_p10_minutes:quantile(waits,.1), conditional_delay_p90_minutes:quantile(waits,.9)});
}

export function commuterAssessment(status, offset, connected, now = Date.now(), uncertainty) {
  const risk = commuterRisk(status?.bridge, offset, now, freshness(status, connected, now), uncertainty);
  let text = 'Fresh evidence is needed for this arrival window.';
  if (risk.state === 'unknown' && freshness(status, connected, now) === 'receiving_ais') text = 'Too far ahead to rule out a lift. Check again closer to departure.';
  else if (risk.state === 'low') text = 'Little or no predicted overlap from tracked vessels. Untracked openings remain possible.';
  else if (risk.state !== 'unknown') {
    const lo = percent(risk.probability_lower_bound), hi = percent(risk.probability_upper_bound);
    text = `Modelled interruption risk: ${lo === hi ? lo : `${lo}–${hi}`} for your arrival window. Engineering estimate, not a measured probability.`;
    if (risk.conditional_delay_p90_minutes > 0) text += ` If delayed, allow roughly ${Math.floor(risk.conditional_delay_p10_minutes)}–${Math.ceil(risk.conditional_delay_p90_minutes)} min.`;
  }
  return {...risk, state: ['likely','possible'].includes(risk.state) ? 'alert' : risk.state === 'low' ? 'clear' : 'unknown', text};
}

export function detourAssessment(risk, extraMinutes) {
  if (extraMinutes === '' || !Number.isFinite(Number(extraMinutes))) return '';
  if (risk.state === 'unknown' || risk.expected_delay_upper_minutes == null) return 'No reliable route comparison for this arrival window.';
  const extra = Math.max(0, Number(extraMinutes));
  if (risk.expected_delay_lower_minutes > extra) return 'Skyway may save time under the current model. Recheck road traffic before leaving.';
  if (risk.expected_delay_upper_minutes < extra) return 'Canal route has the lower modelled average travel time. A long bridge delay is still possible.';
  return 'Either route could be faster within the model’s uncertainty. Skyway avoids the lift risk.';
}
