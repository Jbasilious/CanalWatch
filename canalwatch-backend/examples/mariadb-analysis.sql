-- Optional analysis schema. Connect to YOUR database on 192.168.11.10:3306.
-- This file does not create users, change permissions or contain credentials.
-- Select an existing dedicated analysis database before running it.
-- Load the TSV files produced by: python -m canalwatch.analysis export --output /data/exports
-- Times remain UTC ISO-8601 strings so timezone conversion is explicit in analysis.
CREATE TABLE IF NOT EXISTS ais_observations (
 source_id VARCHAR(36) NOT NULL, observation_id BIGINT NOT NULL,
 mmsi VARCHAR(9) NOT NULL, observed_at VARCHAR(32) NOT NULL, received_at VARCHAR(32) NOT NULL,
 accepted BOOLEAN NOT NULL, disposition VARCHAR(64) NOT NULL, payload JSON NOT NULL,
 PRIMARY KEY(source_id, observation_id), INDEX vessel_time(mmsi, observed_at)
);
CREATE TABLE IF NOT EXISTS prediction_revisions (
 source_id VARCHAR(36) NOT NULL, revision_id BIGINT NOT NULL, prediction_id VARCHAR(128) NOT NULL,
 recorded_at VARCHAR(32) NOT NULL, payload JSON NOT NULL,
 PRIMARY KEY(source_id, revision_id), INDEX forecast_time(prediction_id, recorded_at)
);
CREATE TABLE IF NOT EXISTS ais_passages (
 source_id VARCHAR(36) NOT NULL, event_id BIGINT NOT NULL, observed_at VARCHAR(32) NOT NULL,
 payload JSON NOT NULL, PRIMARY KEY(source_id, event_id)
);
CREATE TABLE IF NOT EXISTS hopa_snapshots (
 source_id VARCHAR(36) NOT NULL, snapshot_id BIGINT NOT NULL, recorded_at VARCHAR(32) NOT NULL,
 payload JSON NOT NULL, PRIMARY KEY(source_id, snapshot_id)
);

-- Run the client from the exports folder with --local-infile=1 if that is enabled on your server.
-- REPLACE makes repeated exports/imports idempotent for this backend's source_id.
LOAD DATA LOCAL INFILE 'ais_observations.tsv' REPLACE INTO TABLE ais_observations
 FIELDS TERMINATED BY '\t' ESCAPED BY '\\' LINES TERMINATED BY '\n' IGNORE 1 LINES;
LOAD DATA LOCAL INFILE 'prediction_revisions.tsv' REPLACE INTO TABLE prediction_revisions
 FIELDS TERMINATED BY '\t' ESCAPED BY '\\' LINES TERMINATED BY '\n' IGNORE 1 LINES;
LOAD DATA LOCAL INFILE 'ais_passages.tsv' REPLACE INTO TABLE ais_passages
 FIELDS TERMINATED BY '\t' ESCAPED BY '\\' LINES TERMINATED BY '\n' IGNORE 1 LINES;
LOAD DATA LOCAL INFILE 'hopa_snapshots.tsv' REPLACE INTO TABLE hopa_snapshots
 FIELDS TERMINATED BY '\t' ESCAPED BY '\\' LINES TERMINATED BY '\n' IGNORE 1 LINES;
