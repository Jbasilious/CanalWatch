# CanalWatch

Burlington Canal Lift Bridge road-closure prediction dashboard: AIS + HOPA port data, a heuristic
lift/closure model, and a static dashboard served through SWAG. Predictions are uncalibrated
engineering estimates, not measured bridge state.

This repository starts from the **1.3.1 release** exactly as shipped (deployed on TOWER and
verified against the release checksums on 2026-12-06).

| Path | Contents |
| --- | --- |
| `canalwatch-backend/` | Python backend, dashboard static files, tests, Docker/Unraid/SWAG helpers |
| `canalwatch-swag-1.3.1/` | SWAG static-site bundle as shipped with 1.3.1 |
| `START-HERE.md` | 1.3.1 install/upgrade guide |
| `opening-timing.patch` | 1.3.0 → 1.3.1 timing fix diff |
| `SHA256SUMS.txt` | 1.3.1 release checksums (image archive not stored in git) |
| `docs/handoff/` | Project handoff notes |
| `docs/reference/` | Earlier design, setup and upgrade documents (`CanalWatch-prediction.md` predates the current model) |

## Development

```bash
cd canalwatch-backend
python -m venv .venv
.venv/bin/pip install -r requirements-dev.in
.venv/bin/pytest -q
node --test tests/frontend.test.mjs
```

To measure a model change against recorded history, see *Replay and back-testing* in
`canalwatch-backend/README.md` (`python -m canalwatch.replay`).

Never commit `.env`, live `settings.json`, appdata databases, archives or Docker image tarballs.
