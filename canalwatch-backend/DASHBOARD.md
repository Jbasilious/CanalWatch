# CanalWatch dashboard 1.3.0

Update the backend and SWAG frontend using `UPGRADE-1.3.0.md`. The source includes the helper for a container still marked “3rd Party” in Unraid. Keep the working proxy, certificate and network settings.

- **Bridge outlook:** estimated road-stop and reopening ranges. “Closure may be underway” is an inference, never confirmed gate state.
- **Predicted road closures:** overlapping vessel demand is grouped into one event. Member vessels show separate crossing and lift-requirement probabilities; these are uncalibrated engineering estimates.
- **At your arrival:** enter 0–180 minutes to the bridge and arrival uncertainty. The model includes road-crossing time and an assumed queue after reopening. Supply the Skyway's extra time from your navigation app for a model-based comparison; no live route traffic is fetched.
- **Harbour map:** AIS positions, headings, age, directions and recent tracks. Toggle **Forecast corridors** to see approximate seed routes and learned routes where enough completed transits exist. These are modelling aids, not navigation routes.
- **Vessel details:** route distance, timing range, separate probabilities, dimensions, type, verified height and HOPA identity linkage. Underwater draught is never used as height.
- **Port tabs:** HOPA expected arrivals, in-port vessels and departures, plus independent inferred AIS crossings. Port ETA is not bridge ETA. The early-watch row can appear before a timed bridge prediction exists.
- **How this forecast is built:** history and route-learning counts with model limitations.
- **Connection:** optional read token, held only in this tab. AISStream credentials stay on the backend.
- **Try demo:** synthetic browser-only records. Return to live to reconnect.

The page works as static files in SWAG and is also included at the backend root. No Node runtime or Google Maps API key is needed. Basemap tiles come from OpenStreetMap with attribution; vessel tables continue working when tiles are unavailable. The interface distinguishes stale AIS, connection loss, absent API key and seasonal collection pause. An empty forecast never confirms an open road.

See `VALIDATION.md` in the source for checks and remaining deployment/accuracy limitations.
