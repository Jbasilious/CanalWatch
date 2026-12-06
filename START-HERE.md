# CanalWatch 1.3.1 — opening rollover and reopening fix

This update fixes stale passage times being shown for a new opening and the overly long commercial reopening estimates. It includes the prebuilt linux/amd64 Docker image, complete source, and SWAG webpage files. Your server has not been changed remotely.

## Install on Unraid

1. Extract this ZIP to a share on Unraid. Open the Unraid terminal and change into the extracted `canalwatch-1.3.1` directory.
2. Load the image:

   ```bash
   docker load -i canalwatch-1.3.1-linux-amd64.tar.gz
   ```

3. Back up the current appdata while the container is stopped. The following creates a new timestamped backup and then restarts the old container. Check that the copy succeeds before continuing:

   ```bash
   docker stop --time 30 canalwatch
   cw_backup_dir="/mnt/user/appdata/canalwatch-backup-$(date +%Y%m%d-%H%M%S)"
   mkdir -p "$cw_backup_dir"
   cp -a /mnt/user/appdata/canalwatch/. "$cw_backup_dir/" && docker start canalwatch
   ```

4. In **Docker → canalwatch → Edit**, change **Repository** to `canalwatch:1.3.1`, then Apply. Keep the current environment variables, ports, mounts, and network. This is a locally loaded image; do not force a registry update. If the container still has no Edit option, use the existing GUI migration instructions included in `canalwatch-backend/UPGRADE-1.3.0.md`, substituting `canalwatch:1.3.1` for the image tag.
5. Update the SWAG webpage files from this same extracted directory:

   ```bash
   cw_swag_config=/mnt/user/appdata/swag
   mkdir -p "$cw_swag_config/www/canalwatch"
   cp -a canalwatch-swag-1.3.1/www/canalwatch/. "$cw_swag_config/www/canalwatch/"
   ```

   Use the actual host directory mapped to SWAG `/config` if yours differs. Keep the working proxy configuration and certificate. No NGINX reload is needed for this static-file update.
6. Hard-refresh CanalWatch. The footer should show **1.3.1**. Both the Docker image and the SWAG files must be updated.

## What changed

- Observed AIS passages replace the old crossing estimate, preserving the AIS observation bracket when available.
- Reopening is anchored to the passage, and repeated positions from a departed ship cannot slide the reopening time forward.
- Commercial reopening uses full hull length plus a clearance margin, at the configured near-bridge transit speed, followed by a lowering/gate-release allowance. The previous 30–60 minute total-duration assumption no longer controls commercial reopening.
- Separate passages more than `event_merge_gap_minutes` apart (default 3 minutes, measured across the group) remain separate even if broad closure windows overlap.
- If separate predicted closures overlap in time, the most recent passage event is selected for the current card. All displayed times come from that event.
- The frontend rejects an expired current event even if its AIS evidence timestamp is fresh, allowing the next event to appear.
- Old timing-revision predictions are excluded from restored live forecasts after upgrading. Historical observations and predictions remain stored.

## Timing assumptions

New settings default automatically; do not overwrite the existing settings file:

| Setting | Default | Meaning |
| --- | --- | --- |
| `bridge_release_min` / `bridge_release_max` | 2 / 5 minutes | Lowering and gate-release allowance after vessel clearance |
| `vessel_clearance_margin_m` | 50 metres | Margin added to full vessel length |

The near-bridge speed comes from the first `speed_profile` band (default 3 knots). Missing length uses 225 m for large/cargo vessels and 50 m otherwise. These are configurable engineering assumptions, not calibrated measurements. For a 180 m vessel at 3 knots, the resulting reopening allowance is approximately 4.5–7.5 minutes after passage, before AIS arrival uncertainty. Recreational timing is unchanged.

Legacy `commercial_duration_minutes`, `commercial_duration_min`, and `commercial_duration_max` remain accepted for configuration compatibility but no longer determine commercial reopening. The road queue allowance remains separate from reopening.

AIS does not confirm bridge or gate position. A vessel stopping beneath or beyond the bridge, an operator holding for another vessel, or untracked craft can invalidate the predicted reopening. The update does not claim measured current road status.

## Verification and limitations

The Python suite passed (130 tests before the final two added regression cases); all six opening-rollover regression tests passed, including those final two. All 27 frontend tests passed. Checks cover a departed ship followed by a new opening, fixed observed reopening times, separate passage grouping, nearby simultaneous vessels, AIS time brackets, old prediction restoration, and frontend expiry. Python lint passed.

The image reuses digest-verified base and unchanged dependency layers from the supplied 1.3.0 image. Application code was tested using those packaged dependencies. Docker loading and live Unraid startup were not executed here. No live AIS recording from the reported incident was available, so the regression uses a synthetic reproduction.

The source keeps the `1.3.0` API model schema identifier for compatibility and marks the corrected timing logic with `timing_revision: 2`; the application release is 1.3.1.
