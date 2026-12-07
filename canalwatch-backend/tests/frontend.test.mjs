import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { ageSeconds, time, ageLabel, validPoint, vesselsFromMap, freshness, headline, arrivalAssessment, movement, escapeHTML, parseSSEChunk, liftCountdown, eligibilityLabel, portPassageLabel, commuterRisk, detourAssessment, timeRange, freshnessLimit, supportsCommuterRisk, versionAtLeast, versionSummary } from '../canalwatch/static/model.mjs';
import { demoSnapshot } from '../canalwatch/static/demo.mjs';

const now = Date.parse('2026-09-16T15:00:00Z');
const payload = () => demoSnapshot(now);

test('Toronto time accepts API timestamps and numeric arrival times', () => {
  assert.match(time(now), /11:00/);
  assert.equal(time(now), time(new Date(now).toISOString()));
  assert.equal(time(null), '—');
  assert.equal(time('invalid'), '—');
});
test('invalid positions and identifiers cannot become map markers', () => {
  assert.ok(validPoint([-79.8, 43.3]));
  assert.ok(!validPoint([43.3, 181]));
  const map = payload().map;
  map.features.push({ geometry: { type: 'Point', coordinates: [-79, 43] }, properties: { kind: 'vessel', mmsi: '<script>' } });
  assert.equal(vesselsFromMap(map).length, 4);
});
test('missing and future position times have conservative age handling', () => {
  assert.equal(ageSeconds(null, now), Infinity);
  assert.equal(ageSeconds('bad', now), Infinity);
  assert.equal(ageSeconds('2026-09-16T16:00:00Z', now), 0);
  assert.equal(ageLabel('2026-09-16T14:50:00Z', now), '10m ago');
});
test('fresh data presents next estimate with uncertainty range', () => {
  const result = headline(payload().status, true, now);
  assert.equal(result.label, 'Commercial lift likely');
  assert.ok(result.title.includes('–'));
  assert.equal(result.forecast.confidence, 'medium');
});
test('connection loss withholds previous confident lift prediction', () => {
  const result = headline(payload().status, false, now);
  assert.equal(result.title, 'Outlook unknown');
  assert.equal(result.forecast, null);
});
test('frozen snapshots cannot remain marked live', () => {
  assert.equal(freshness(payload().status, true, now + 36000), 'disconnected');
});
test('stale AIS with fresh server heartbeat is not live', () => {
  const data = payload(); data.status.data_quality.last_ais_position_at = new Date(now - 400000).toISOString();
  assert.equal(headline(data.status, true, now).quality, 'stale');
  assert.equal(headline(data.status, true, now).forecast, null);
});
test('winter pause is distinct from road availability', () => {
  const data = payload(); data.status.season.active = false;
  assert.equal(headline(data.status, true, now).title, 'Off-season');
  assert.equal(arrivalAssessment(data.status, 15, true, now).state, 'unknown');
});
test('no predicted lift never claims measured down state', () => {
  const data = payload(); data.status.bridge.next_event = null; data.status.bridge.next_lift = null; data.status.bridge.candidates = [];
  const result = headline(data.status, true, now);
  assert.equal(result.title, 'No lift predicted');
  assert.match(result.description, /untracked/);
});
test('current possible lift takes priority over upcoming estimate', () => {
  const data = payload(); data.status.bridge.current_event = { ...data.status.bridge.next_event, state: 'EXPECTED_ACTIVE' };
  assert.equal(headline(data.status, true, now).title, 'Closure may be underway');
});
test('arrival check distinguishes overlap and insufficient data', () => {
  const status = payload().status;
  assert.equal(arrivalAssessment(status, 15, true, now).state, 'alert');
  assert.match(arrivalAssessment(status, 15, true, now).text, /not a measured probability/);
  assert.match(time(arrivalAssessment(status,15,true,now).arrival_at), /11:15/);
  assert.equal(arrivalAssessment(status, 0, true, now).state, 'clear');
  assert.equal(arrivalAssessment(status, 15, false, now).state, 'unknown');
});
test('stale vessels lose inbound/outbound labels', () => {
  const vessel = vesselsFromMap(payload().map)[0];
  assert.equal(movement(vessel, now).direction, 'inbound');
  assert.equal(movement(vessel, now + 300000).direction, 'other');
});
test('external vessel/port strings are HTML-escaped', () => {
  assert.equal(escapeHTML('<img src=x onerror="x">'), '&lt;img src=x onerror=&quot;x&quot;&gt;');
});
test('stream parser supports chunks, heartbeats, CRLF and multiple events', () => {
  const first = parseSSEChunk('', ': keepalive\r\n\r\nid: 2\r\nevent: snapshot\r\ndata: {"status":');
  assert.equal(first.snapshots.length, 0);
  const second = parseSSEChunk(first.remainder, '{}}\r\n\r\nevent: snapshot\ndata: {"map":{}}\n\n');
  assert.equal(second.snapshots.length, 2);
  assert.deepEqual(second.snapshots[0], { status: {} });
});
test('oversized or malformed event frames are rejected', () => {
  assert.throws(() => parseSSEChunk('', 'x'.repeat(8_000_001)));
  assert.throws(() => parseSSEChunk('', 'event: snapshot\ndata: broken\n\n'));
});
test('demo fixtures remain explicitly synthetic and use reserved sample labels', () => {
  assert.ok(vesselsFromMap(payload().map).every(v => v.name.startsWith('Example ')));
  assert.ok(payload().ports.port_board.every(p => p.source === 'synthetic_demo'));
});
test('page has a main landmark and labelled local assets', () => {
  const html = readFileSync(new URL('../canalwatch/static/index.html', import.meta.url), 'utf8');
  assert.match(html, /<main id="main"/);
  assert.match(html, /role="tablist"/);
  assert.match(html, /aria-label="Find a vessel/);
  assert.ok(!html.includes('http://cdn'));
});

test('early estimates appear in the headline with a preliminary label', () => {
  const status = payload().status;
  delete status.bridge.next_event; // Backwards compatibility for older backends.
  status.bridge.next_lift.provisional = true;
  status.bridge.next_lift.timing_stage = 'preliminary';
  const result = headline(status, true, now);
  assert.match(result.label, /preliminary/);
  assert.ok(result.forecast);
});
test('countdown handles imminent and passed estimates without negative time', () => {
  assert.equal(liftCountdown(new Date(now + 16 * 60000).toISOString(), now), 'In about 16 min');
  assert.equal(liftCountdown(new Date(now + 15000).toISOString(), now), 'In less than a minute');
  assert.match(liftCountdown(new Date(now - 1000).toISOString(), now), /may already/);
  assert.equal(liftCountdown(null, now), '');
});
test('disconnected forecast retains a dated last estimate, never a live forecast', () => {
  const status = payload().status;
  const result = headline(status, false, now);
  assert.equal(result.forecast, null);
  assert.equal(result.lastEstimate.opening_estimate, status.bridge.next_lift.opening_estimate);
});
test('waiting vessel has an uncertain headline without inventing an opening time', () => {
  const status = payload().status;
  status.bridge.next_event = null; status.bridge.next_lift = null;
  status.bridge.waiting_lift = { mmsi: '999000001', name: 'Example waiting ship', evidence_at: new Date(now).toISOString() };
  const result = headline(status, true, now);
  assert.equal(result.waiting, true);
  assert.equal(result.title, 'Lift timing uncertain');
  assert.equal(result.forecast.opening_estimate, undefined);
});
test('commercial assumptions and HOPA links have explicit labels', () => {
  assert.match(eligibilityLabel({lift_eligibility:{assumed:true,cargo:true}})[0], /cargo policy/);
  assert.match(portPassageLabel({canal_status:'outbound_passage_pending'}), /Outbound/);
  assert.match(portPassageLabel({canal_status:'position_on_lake'}), /already on lake/);
});


test('unknown baseline is not rendered as zero closure probability', () => {
  const b = {candidates:[]};
  assert.equal(commuterRisk(b,15,now).probability,null);
  assert.equal(commuterRisk(b,120,now).state,'unknown');
});
test('arrival uncertainty and following road queue affect exposure', () => {
  const p = {status:'forecast',evidence_at:new Date(now).toISOString(),event_probability:.8,scenarios:[[now/1000+600,now/1000+1000,now/1000+1200]]};
  const b = {candidates:[p],commuter_settings:{road_queue_clearance_minutes:4}};
  assert.equal(commuterRisk(b,22,now,'receiving_ais',0).probability,.8);
  assert.equal(commuterRisk(b,25,now,'receiving_ais',0).probability,0);
  assert.ok(commuterRisk(b,25,now,'receiving_ais',5).probability>0);
  assert.equal(commuterRisk(b,15,now+200000).probability,null);
});
test('merged vessel risk is bounded without independent probability multiplication', () => {
  const a = commuterRisk(payload().status.bridge,45,now);
  assert.ok(a.probability_lower_bound <= a.probability_upper_bound);
  assert.ok(a.probability_upper_bound <= 1);
  assert.match(detourAssessment(a,5), /Skyway may save time/);
  assert.equal(detourAssessment(a,''),'');
});
test('a window crossing midnight includes dates', () => {
  assert.match(timeRange('2026-09-17T03:55:00Z','2026-09-17T04:05:00Z'), /Sep.*16.*Sep.*17/);
});

test('expired current opening cannot hide the next event despite fresh AIS', () => {
  const data = payload();
  data.status.bridge.current_event = { ...data.status.bridge.next_event, state: 'EXPECTED_ACTIVE', reopen_p90: new Date(now - 60000).toISOString() };
  const result = headline(data.status, true, now);
  assert.equal(result.forecast, data.status.bridge.next_event);
  assert.equal(result.current, false);
});

test('movement uses the backend freshness setting, not a fixed 180 s', () => {
  const vessel = vesselsFromMap(payload().map)[0];
  const later = Date.parse(vessel.position.at) + 300000;
  assert.equal(movement(vessel, later).direction, 'other');
  assert.equal(movement(vessel, later, freshnessLimit({ data_quality: { position_fresh_seconds: 420 } })).direction, 'inbound');
  assert.equal(freshnessLimit({ data_quality: { position_fresh_seconds: 5 } }), 180);
  assert.equal(freshnessLimit(null), 180);
});
test('commuter risk follows capabilities, then a minimum model version', () => {
  assert.ok(supportsCommuterRisk({ capabilities: ['commuter_risk'], bridge: { model_version: '9.0.0' } }));
  assert.ok(!supportsCommuterRisk({ capabilities: [], bridge: { model_version: '1.3.0' } }));
  assert.ok(supportsCommuterRisk({ bridge: { model_version: '1.3.0' } }));
  assert.ok(supportsCommuterRisk({ bridge: { model_version: '1.4.0' } }));
  assert.ok(!supportsCommuterRisk({ bridge: { model_version: '1.2.9' } }));
  assert.ok(!supportsCommuterRisk({ bridge: {} }));
  assert.ok(versionAtLeast('1.10.0', '1.3.0'));
  assert.ok(versionAtLeast('2.0', '1.3.0'));
  assert.ok(!versionAtLeast('garbage', '1.3.0'));
});
test('footer version shows the backend release and flags a mismatch', () => {
  assert.deepEqual(versionSummary({ backend_version: '1.3.1' }, '1.3.1'), { text: '1.3.1', mismatch: false });
  assert.equal(versionSummary({ backend_version: '1.3.2' }, '1.3.1').text, 'web 1.3.1 · backend 1.3.2');
  assert.ok(versionSummary({ backend_version: '1.3.2' }, '1.3.1').mismatch);
  assert.match(versionSummary({}, '1.3.1').text, /backend 1\.3\.1 or earlier/);
  assert.equal(versionSummary(null, '1.3.1').text, '1.3.1');
  assert.match(versionSummary({ backend_version: '1.3.1' }, '1.3.1', 'demo').text, /demo/);
});
